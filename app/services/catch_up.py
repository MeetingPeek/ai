"""캐치업 요약(F-020) 도메인 서비스.

1. `compress_events_for_catch_up`으로 시각적 노이즈를 제거하고 연속 편집을 의미 단위로 압축합니다.
2. 새 이벤트가 없거나 순수 배치 노이즈만 있을 때는 LLM을 호출하지 않고 즉시 종료합니다.
3. 압축된 타임라인이 짧으면 1회 호출, 길면 시간 구간별 병렬 요약(Map) 후 통합(Reduce)하는
   2단 계층 요약으로 앞부분 누락 없이 핵심을 정리합니다.
4. 모든 요약 항목의 근거 `seq`는 `validate_sources`로 검증해 환각 근거를 제거하고,
   근거가 하나도 남지 않은 항목은 결과에서 제외합니다(NFR-06).
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from app.compression import CompressedEntry, CompressedTimeline, compress_events_for_catch_up
from app.llm.base import LLMProvider, LLMRequest
from app.schemas import (
    CatchUpCategory,
    CatchUpItem,
    CatchUpRequest,
    CatchUpSourceRef,
    MeetingEvent,
    SourceRef,
)
from app.sse import SseEvent

DEFAULT_SINGLE_CALL_MAX_LINES = 180
DEFAULT_SINGLE_CALL_MAX_CHARS = 10_000
LARGE_CONTEXT_SINGLE_CALL_MAX_LINES = 280
LARGE_CONTEXT_SINGLE_CALL_MAX_CHARS = 16_000
CHUNK_TARGET_LINES = 100
CHUNK_MAX_CHARS = 7_500
CHUNK_OVERLAP_LINES = 8
MAX_CHUNKS = 5
MAX_MAP_CONCURRENCY = 4

# SSAFY GMS 기준 컨텍스트 128K~1M 이상이 확인된 모델 접두사
_LARGE_CONTEXT_MODEL_PREFIXES = (
    "gpt-4o",
    "gpt-4.1",
    "gpt-5",
    "gpt-6",
    "gemini-",
    "claude-",
)

_VALID_CATEGORIES: set[str] = {"DECISION", "CHANGE", "DISCUSSION", "OPEN"}

_ELEMENT_LABELS: dict[str, str] = {
    "MEMO": "메모",
    "NOTE": "메모",
    "TEXT": "텍스트",
    "RECT": "사각형",
    "ELLIPSE": "원",
    "DIAMOND": "마름모",
    "ARROW": "화살표",
    "STROKE": "펜",
}

CATCH_UP_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["DECISION", "CHANGE", "DISCUSSION", "OPEN"],
                    },
                    "summary": {"type": "string"},
                    "sourceSeqs": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
                "required": ["category", "summary", "sourceSeqs"],
            },
        },
    },
    "required": ["headline", "items"],
}


async def stream_catch_up(
    request: CatchUpRequest,
    provider: LLMProvider,
    *,
    model_name: str = "",
) -> AsyncIterator[SseEvent]:
    """요청 이벤트를 압축·요약·검증해 표준 SSE 이벤트 스트림으로 방출합니다."""
    if not request.events:
        yield SseEvent(
            "done",
            {
                "untilSeq": 0,
                "totalEvents": 0,
                "compressedLines": 0,
                "droppedNoiseEvents": 0,
                "mergedEvents": 0,
                "strategy": "empty",
                "empty": True,
                "message": "새로운 내용이 없습니다.",
            },
        )
        return

    by_seq = {event.seq: event for event in request.events}
    until_seq = max(by_seq)
    compressed = compress_events_for_catch_up(
        request.events,
        members=request.members,
        canvas_snapshot=request.canvasSnapshot,
    )

    if compressed.compressed_lines == 0:
        yield SseEvent(
            "done",
            {
                "untilSeq": until_seq,
                "totalEvents": compressed.total_events,
                "compressedLines": 0,
                "droppedNoiseEvents": compressed.dropped_noise_events,
                "mergedEvents": compressed.merged_events,
                "budgetCompactedEvents": compressed.budget_compacted_events,
                "strategy": "noise_only",
                "empty": True,
                "message": "화면 배치 조정 외에 요약할 주요 논의나 내용 변경이 없습니다.",
            },
        )
        return

    resolved_model = model_name.strip() or str(getattr(provider, "_model", "") or "").strip()
    if _should_use_hierarchical(compressed, resolved_model):
        headline, items = await _summarize_hierarchical(request, compressed, by_seq, provider)
        strategy = "hierarchical"
    else:
        headline, items = await _summarize_single(request, compressed, by_seq, provider)
        strategy = "single"

    if items and headline:
        yield SseEvent("headline", {"headline": headline})

    for item in items:
        yield SseEvent("item", item.model_dump())

    done_payload: dict[str, Any] = {
        "untilSeq": until_seq,
        "headline": headline if items else None,
        "totalEvents": compressed.total_events,
        "compressedLines": compressed.compressed_lines,
        "droppedNoiseEvents": compressed.dropped_noise_events,
        "mergedEvents": compressed.merged_events,
        "budgetCompactedEvents": compressed.budget_compacted_events,
        "strategy": strategy,
        "empty": len(items) == 0,
    }
    if not items:
        done_payload["message"] = "근거가 확인된 주요 변경 사항이 없습니다."
    yield SseEvent("done", done_payload)


def _single_call_limits(model_name: str) -> tuple[int, int]:
    """모델 컨텍스트 여유에 따라 단일 호출 상한(줄 수, 글자 수)을 결정합니다."""
    normalized = model_name.strip().lower()
    if normalized.startswith(_LARGE_CONTEXT_MODEL_PREFIXES):
        return LARGE_CONTEXT_SINGLE_CALL_MAX_LINES, LARGE_CONTEXT_SINGLE_CALL_MAX_CHARS
    return DEFAULT_SINGLE_CALL_MAX_LINES, DEFAULT_SINGLE_CALL_MAX_CHARS


def _should_use_hierarchical(compressed: CompressedTimeline, model_name: str = "") -> bool:
    max_lines, max_chars = _single_call_limits(model_name)
    return compressed.compressed_lines > max_lines or len(compressed.text) > max_chars


async def _summarize_single(
    request: CatchUpRequest,
    compressed: CompressedTimeline,
    by_seq: Mapping[int, MeetingEvent],
    provider: LLMProvider,
) -> tuple[str | None, list[CatchUpItem]]:
    system_prompt = _build_single_system_prompt(request.maxItems)
    user_prompt = _build_timeline_user_prompt(request.meetingTitle, compressed.text)
    response = await provider.generate(
        LLMRequest(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=CATCH_UP_RESPONSE_SCHEMA,
            temperature=0.2,
        )
    )
    headline, raw_items = _extract_raw_payload(response.parsed, response.text)
    return headline, _verify_and_enrich_items(raw_items, by_seq, request.members, request.maxItems)


async def _summarize_hierarchical(
    request: CatchUpRequest,
    compressed: CompressedTimeline,
    by_seq: Mapping[int, MeetingEvent],
    provider: LLMProvider,
) -> tuple[str | None, list[CatchUpItem]]:
    chunks = _split_entries_into_chunks(compressed.entries)
    per_chunk_max = max(3, min(5, request.maxItems))
    semaphore = asyncio.Semaphore(MAX_MAP_CONCURRENCY)

    async def run_chunk(idx: int, chunk: list[CompressedEntry]) -> tuple[str | None, list[dict[str, Any]]]:
        async with semaphore:
            return await _summarize_chunk(
                meeting_title=request.meetingTitle,
                chunk_index=idx + 1,
                total_chunks=len(chunks),
                chunk_entries=chunk,
                max_items=per_chunk_max,
                provider=provider,
            )

    # Map 단계: 시간 구간별 동시성 제한 병렬 요약
    chunk_results = await asyncio.gather(
        *(run_chunk(idx, chunk) for idx, chunk in enumerate(chunks))
    )

    verified_map_items: list[CatchUpItem] = []
    fallback_headline: str | None = None
    for chunk_headline, raw_chunk_items in chunk_results:
        if chunk_headline:
            fallback_headline = chunk_headline
        verified_map_items.extend(
            _verify_and_enrich_items(raw_chunk_items, by_seq, request.members, per_chunk_max)
        )

    if not verified_map_items:
        return None, []

    if len(verified_map_items) <= request.maxItems and len(chunks) == 1:
        return fallback_headline, verified_map_items[: request.maxItems]

    # Reduce 단계: 구간 요약을 합쳐 중복 제거 및 최신 결론 우선 정리
    reduce_lines = []
    for idx, item in enumerate(verified_map_items, start=1):
        seq_list = ", ".join(f"#{src.seq}" for src in item.sources)
        reduce_lines.append(f"{idx}. [{item.category}] {item.summary} (근거: {seq_list})")

    reduce_prompt = _build_reduce_system_prompt(request.maxItems)
    title_header = f"회의 제목: {request.meetingTitle.strip()}\n" if request.meetingTitle.strip() else ""
    reduce_user_prompt = (
        f"{title_header}시간순 구간별 중간 요약 목록:\n"
        + "\n".join(reduce_lines)
    )
    reduce_response = await provider.generate(
        LLMRequest(
            system_prompt=reduce_prompt,
            user_prompt=reduce_user_prompt,
            response_schema=CATCH_UP_RESPONSE_SCHEMA,
            temperature=0.2,
        )
    )
    reduced_headline, reduced_raw = _extract_raw_payload(reduce_response.parsed, reduce_response.text)
    reduced_verified = _verify_and_enrich_items(
        reduced_raw, by_seq, request.members, request.maxItems
    )

    # Reduce가 비정상적으로 비면 검증된 Map 결과로 안전하게 폴백
    if not reduced_verified:
        return fallback_headline, _dedupe_and_sort_items(verified_map_items, request.maxItems)
    return reduced_headline or fallback_headline, reduced_verified


async def _summarize_chunk(
    *,
    meeting_title: str,
    chunk_index: int,
    total_chunks: int,
    chunk_entries: Sequence[CompressedEntry],
    max_items: int,
    provider: LLMProvider,
) -> tuple[str | None, list[dict[str, Any]]]:
    chunk_text = "\n".join(entry.text for entry in chunk_entries)
    system_prompt = _build_single_system_prompt(max_items)
    header = f"[전체 {total_chunks}개 구간 중 {chunk_index}번째 구간]\n"
    user_prompt = header + _build_timeline_user_prompt(meeting_title, chunk_text)
    response = await provider.generate(
        LLMRequest(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=CATCH_UP_RESPONSE_SCHEMA,
            temperature=0.2,
        )
    )
    return _extract_raw_payload(response.parsed, response.text)


def _split_entries_into_chunks(entries: Sequence[CompressedEntry]) -> list[list[CompressedEntry]]:
    """줄 수와 글자 수 예산을 모두 고려해 시간순 균등 청크(최대 MAX_CHUNKS개)로 분할합니다."""
    total = len(entries)
    if total == 0:
        return []

    total_chars = sum(len(entry.text) + 1 for entry in entries)
    by_lines = math.ceil(total / CHUNK_TARGET_LINES)
    by_chars = math.ceil(total_chars / CHUNK_MAX_CHARS)
    chunk_count = min(MAX_CHUNKS, max(2, by_lines, by_chars))
    target_chars = max(1, math.ceil(total_chars / chunk_count))

    chunks: list[list[CompressedEntry]] = []
    current: list[CompressedEntry] = []
    current_chars = 0

    for idx, entry in enumerate(entries):
        remaining_entries = total - idx
        remaining_chunks = chunk_count - len(chunks)
        entry_len = len(entry.text) + 1

        if (
            current
            and remaining_chunks > 1
            and (current_chars + entry_len > target_chars or len(current) >= CHUNK_TARGET_LINES)
            and remaining_entries >= remaining_chunks - 1
        ):
            chunks.append(current)
            current = []
            current_chars = 0

        current.append(entry)
        current_chars += entry_len

    if current:
        chunks.append(current)

    # 경계선 문맥 유지: 앞 청크 마지막 몇 줄을 다음 청크 시작에 겹쳐 질문과 동의가 갈라지지 않게 함
    if len(chunks) <= 1 or CHUNK_OVERLAP_LINES <= 0:
        return chunks

    overlapped: list[list[CompressedEntry]] = [chunks[0]]
    for idx in range(1, len(chunks)):
        prev_tail = chunks[idx - 1][-CHUNK_OVERLAP_LINES:]
        overlapped.append(prev_tail + chunks[idx])
    return overlapped


def _build_single_system_prompt(max_items: int) -> str:
    return (
        "당신은 협업 보드와 채팅 기록을 분석해 회의에 늦게 합류한 팀원에게 핵심만 브리핑하는 "
        "MeetingPeek AI 캐치업 도우미입니다.\n\n"
        "반드시 아래 규칙을 지키세요:\n"
        "1. 시각적 노이즈(도형 이동, 순서 z 변경, 크기 조절, 단순 펜 낙서, 의미 없는 잡담)는 요약 항목으로 만들지 마세요.\n"
        "2. 같은 주제에 대한 채팅 논의와 보드 변경은 중복 없이 핵심만 정리하되, 핵심 메모가 삭제되거나 기존 보드 내용·화살표 흐름이 크게 바뀐 사실은 별도의 CHANGE 항목으로 짚으세요.\n"
        "3. 입력에 확정된 결정(DECISION), 폐기·삭제된 메모나 바뀐 보드 흐름(CHANGE), 아직 결론이 나지 않은 미해결 쟁점(OPEN)이 있다면 빠뜨리지 말고 균형 있게 정리하세요.\n"
        "4. category는 아래 4개 중 하나만 사용하세요:\n"
        "   - DECISION: 팀원 동의나 보드 반영으로 확정된 결정\n"
        "   - CHANGE: 메모 삭제(폐기된 아이디어), 기존 메모의 방향 수정, 주요 화살표 연결 변경 등 보드의 유의미한 변화 (해당 보드 변화가 없으면 생략)\n"
        "   - DISCUSSION: 주요 논의 내용이나 공유된 의견\n"
        "   - OPEN: 아직 결론이 나지 않았거나 추후 확인이 필요한 미해결 쟁점\n"
        "5. 단순 제안만 있고 동의나 확정 근거가 없으면 DECISION 대신 DISCUSSION 또는 OPEN으로 분류하세요.\n"
        "6. 모든 항목의 sourceSeqs에는 입력 타임라인의 `[#숫자 ...]`에 실제로 존재하는 숫자 seq만 1~3개 인용하세요. "
        "없는 번호를 지어내지 마세요.\n"
        f"7. 각 summary는 반드시 '~했어요', '~하기로 했어요', '~남겼어요' 같은 자연스러운 한국어 해요체 1~2문장으로 작성하고, '~했어' 같은 반말이나 '~함' 같은 개조식은 쓰지 마세요. 전체 항목은 최대 {max_items}개 이내로 정리하세요.\n"
        "8. headline에는 이번 변경 전체의 핵심 흐름이나 결론을 반드시 해요체('~했어요') 한 문장(45자 내외)으로 적으세요."
    )


def _build_reduce_system_prompt(max_items: int) -> str:
    return (
        "당신은 긴 회의의 구간별 중간 요약을 하나로 통합하는 MeetingPeek AI 캐치업 도우미입니다.\n\n"
        "반드시 아래 규칙을 지키세요:\n"
        "1. 여러 구간에 걸쳐 중복되는 주제는 하나로 합치세요.\n"
        "2. 앞 구간에서 제안되거나 초안이었던 내용이 뒤 구간에서 수정·확정·폐기되었다면 최종 결과 중심으로 정리하세요.\n"
        "3. category는 DECISION, CHANGE, DISCUSSION, OPEN 중 하나만 사용하세요. "
        "삭제된 핵심 메모나 주요 보드 구조 변경처럼 뚜렷한 보드 변화가 있으면 CHANGE를 유지하세요.\n"
        "4. sourceSeqs에는 반드시 입력된 중간 요약의 `(근거: #숫자 ...)`에 실제로 등장한 숫자만 1~3개 인용하세요.\n"
        f"5. 중요도 순으로 중복 없이 최대 {max_items}개 이내로 정리하고, 반드시 '~했어요' 형태의 한국어 해요체만 사용하세요(반말과 개조식 금지).\n"
        "6. headline에는 전체 핵심 결론을 반드시 해요체('~했어요') 한 문장(45자 내외)으로 적으세요."
    )


def _build_timeline_user_prompt(meeting_title: str, timeline_text: str) -> str:
    header = f"회의 제목: {meeting_title.strip()}\n" if meeting_title.strip() else ""
    return f"{header}회의 이벤트 타임라인:\n{timeline_text}"


def _extract_raw_payload(
    parsed: dict[str, Any] | None, raw_text: str
) -> tuple[str | None, list[dict[str, Any]]]:
    data = parsed
    if data is None and raw_text.strip():
        try:
            loaded = json.loads(raw_text)
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            data = None

    if not isinstance(data, dict):
        return None, []

    raw_headline = data.get("headline")
    headline = raw_headline.strip() if isinstance(raw_headline, str) and raw_headline.strip() else None

    raw_items = data.get("items")
    if isinstance(raw_items, list):
        return headline, [item for item in raw_items if isinstance(item, dict)]

    # 단일 summary 형식 폴백
    if isinstance(data.get("summary"), str):
        return headline, [data]

    return headline, []


def _verify_and_enrich_items(
    raw_items: Sequence[Mapping[str, Any]],
    by_seq: Mapping[int, MeetingEvent],
    members: Mapping[int, str],
    max_items: int,
) -> list[CatchUpItem]:
    verified_items: list[CatchUpItem] = []

    for raw in raw_items:
        summary = str(raw.get("summary", "")).strip()
        if not summary:
            continue

        candidate_refs = _extract_source_refs(raw)
        valid_refs = _validate_sources_fast(candidate_refs, by_seq)
        if not valid_refs:
            # 근거가 하나도 검증되지 않은 항목은 환각 방지를 위해 제외(NFR-06)
            continue

        enriched = [_enrich_source(ref, by_seq[ref.seq], members) for ref in valid_refs[:3]]
        category = _normalize_category(raw.get("category"))
        verified_items.append(
            CatchUpItem(category=category, summary=summary, sources=enriched)
        )

    return _dedupe_and_sort_items(verified_items, max_items)


def _validate_sources_fast(
    sources: Sequence[SourceRef],
    by_seq: Mapping[int, MeetingEvent],
) -> list[SourceRef]:
    """대량 이벤트(수천~1만 건)에서도 O(1) 조회로 `validate_sources`와 동일한 검증을 수행합니다."""
    verified: list[SourceRef] = []
    seen: set[int] = set()
    for source in sources:
        event = by_seq.get(source.seq)
        if event is None or source.seq in seen:
            continue
        seen.add(source.seq)
        message_id: int | None = None
        if event.type == "CHAT":
            raw_id = event.payload.get("messageId")
            if isinstance(raw_id, int):
                message_id = raw_id
        verified.append(SourceRef(seq=source.seq, messageId=message_id))
    return verified


def _dedupe_and_sort_items(items: Sequence[CatchUpItem], max_items: int) -> list[CatchUpItem]:
    deduped: list[CatchUpItem] = []
    seen_summaries: set[str] = set()
    for item in items:
        key = item.summary.strip()
        if key in seen_summaries:
            continue
        seen_summaries.add(key)
        deduped.append(item)

    deduped.sort(key=lambda item: min(src.seq for src in item.sources))
    return deduped[:max_items]


def _extract_source_refs(raw: Mapping[str, Any]) -> list[SourceRef]:
    refs: list[SourceRef] = []

    raw_seqs = raw.get("sourceSeqs")
    if isinstance(raw_seqs, list):
        for value in raw_seqs:
            seq = _coerce_seq(value)
            if seq is not None:
                refs.append(SourceRef(seq=seq))

    raw_sources = raw.get("sources")
    if isinstance(raw_sources, list):
        for item in raw_sources:
            if isinstance(item, Mapping):
                seq = _coerce_seq(item.get("seq"))
                if seq is not None:
                    refs.append(SourceRef(seq=seq))
            else:
                seq = _coerce_seq(item)
                if seq is not None:
                    refs.append(SourceRef(seq=seq))

    return refs


def _coerce_seq(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 1:
        return value
    if isinstance(value, str):
        cleaned = value.strip().lstrip("#")
        if cleaned.isdigit():
            parsed = int(cleaned)
            return parsed if parsed >= 1 else None
    return None


def _normalize_category(raw: Any) -> CatchUpCategory:
    if isinstance(raw, str):
        upper = raw.strip().upper()
        if upper in _VALID_CATEGORIES:
            return upper  # type: ignore[return-value]
    return "DISCUSSION"


def _enrich_source(
    ref: SourceRef, event: MeetingEvent, members: Mapping[int, str]
) -> CatchUpSourceRef:
    kind = "CHAT" if event.type == "CHAT" else "CANVAS"
    time_str = event.at.strftime("%H:%M") if event.at is not None else None
    label = _source_label(event)
    actor = members.get(event.who) if event.who is not None else None
    return CatchUpSourceRef(
        seq=ref.seq,
        messageId=ref.messageId,
        kind=kind,
        time=time_str,
        label=label,
        actor=actor,
    )


def _source_label(event: MeetingEvent) -> str:
    if event.type == "CHAT":
        return "대화"
    payload = event.payload
    if event.type == "ELEMENT_CREATE":
        el_type = str(payload.get("type", "")).upper()
        if el_type == "ARROW":
            return "화살표 연결"
        return f"{_ELEMENT_LABELS.get(el_type, '보드')} 추가"
    if event.type == "ELEMENT_UPDATE":
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        el_type = str(before.get("type", "")).upper()
        if el_type == "ARROW":
            return "화살표 변경"
        return f"{_ELEMENT_LABELS.get(el_type, '보드')} 수정"
    if event.type == "ELEMENT_DELETE":
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        el_type = str(before.get("type", "")).upper()
        return f"{_ELEMENT_LABELS.get(el_type, '보드')} 삭제"
    return "보드 변경"
