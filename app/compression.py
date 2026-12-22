"""캐치업 요약을 위한 의미 중심 이벤트 전처리 및 대량 압축 엔진.

원시 회의 이벤트(`CHAT`, `ELEMENT_CREATE`, `ELEMENT_UPDATE`, `ELEMENT_DELETE`)에서
시각적 노이즈(순서 z 변경, 좌표 이동, 크기 조절, 서식 조정, 빈 도형 생성 후 즉시 삭제)를 제거하고,
연속·교차 편집과 펜 획을 의미 단위로 병합합니다.
또한 수천~1만 건 이상의 대량 이벤트가 들어와도 응답 시간(9초 목표)과 토큰 예산 안에서
회의 초반부터 후반까지의 핵심 논의가 누락되지 않도록 적응형 2단계 압축을 수행합니다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.schemas import CanvasSnapshotElement, MeetingEvent
from app.timeline import table_text

_ELEMENT_LABELS: dict[str, str] = {
    "MEMO": "메모",
    "NOTE": "메모",
    "TEXT": "텍스트",
    "TABLE": "표",
    "RECT": "사각형",
    "ELLIPSE": "원",
    "DIAMOND": "마름모",
    "ARROW": "화살표",
    "STROKE": "펜",
}

_TEXT_ELEMENT_TYPES = {"MEMO", "NOTE", "TEXT", "TABLE"}
_TEXT_FIELDS = {"text", "cells"}
_SHAPE_ELEMENT_TYPES = {"RECT", "ELLIPSE", "DIAMOND"}

# 시각적 배치·서식만 바꾸는 키: 이 키들만 바뀐 수정은 요약 노이즈로 간주합니다.
_VISUAL_NOISE_KEYS = {
    "x",
    "y",
    "width",
    "height",
    "columnWidths",
    "rowHeights",
    "z",
    "fontSize",
    "textAlign",
    "textColor",
    "points",
}

# 반복 웃음/자음만 연속 도배될 때만 축약하기 위한 패턴 ("네", "ㅇㅇ", "좋아요" 등 동의 표현은 보존)
_LAUGH_ONLY_RE = re.compile(r"^[ㅋㅎㅠㅜ!?.~\s]+$")
_HIGH_SIGNAL_CHAT_RE = re.compile(
    r"(확정|결정|하기로|정했|정하|할까|어떨까|이슈|보류|삭제|지우|취소|버리|마감|할\s*일|담당|수정|변경|추가|제외|안건|결론|합의|동의|반대|문제|우려|\?)"
)

_MAX_TEXT_LEN = 180
_MAX_LABEL_LEN = 28

# 대량 이벤트 적응형 2단계 압축 기준 및 총 예산
HIGH_VOLUME_LINE_THRESHOLD = 250
HIGH_VOLUME_CHAR_THRESHOLD = 14_000
MAX_TOTAL_BUDGET_LINES = 450
MAX_TOTAL_BUDGET_CHARS = 32_000
PROTECTED_RECENT_LINES = 120
_SHORT_CHAT_TURN_MAX_LEN = 40
_SHORT_CHAT_TURN_MAX_MERGE = 4


@dataclass(frozen=True)
class CompressedEntry:
    """압축 후 LLM에 전달되는 단일 의미 단위."""

    seq: int
    end_seq: int
    kind: str  # "CHAT" | "CANVAS"
    who: int | None
    at: datetime | None
    text: str
    merged_count: int = 1
    el: int | None = None
    event_subtype: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CompressedTimeline:
    """압축 결과와 통계(토큰 절감 검증 및 빈 노이즈 판별용)."""

    entries: list[CompressedEntry]
    total_events: int
    dropped_noise_events: int
    merged_events: int
    budget_compacted_events: int = 0

    @property
    def lines(self) -> list[str]:
        return [entry.text for entry in self.entries]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def compressed_lines(self) -> int:
        return len(self.entries)


def compress_events_for_catch_up(
    events: Sequence[MeetingEvent],
    members: Mapping[int, str] | None = None,
    canvas_snapshot: Sequence[CanvasSnapshotElement] | None = None,
) -> CompressedTimeline:
    """회의 이벤트 목록에서 시각적 노이즈를 제거하고 의미 단위로 압축합니다."""
    if not events:
        return CompressedTimeline(entries=[], total_events=0, dropped_noise_events=0, merged_events=0)

    ordered = sorted(events, key=lambda item: item.seq)
    member_names = members or {}

    # 1단계: 스냅샷 + 이벤트 전체에서 요소별 타입/최신 텍스트 및 생명주기 파악
    element_types, element_texts = _build_element_index(ordered, canvas_snapshot or ())
    ephemeral_elements = _find_ephemeral_elements(ordered)
    empty_create_targets = _find_empty_create_text_promotions(ordered, ephemeral_elements)

    # 2단계: 노이즈 제거 및 의미 있는 단일 엔트리 생성
    raw_entries: list[CompressedEntry] = []
    dropped_noise = 0
    merged_count = 0

    for event in ordered:
        el = event.el
        if el is not None and el in ephemeral_elements:
            dropped_noise += 1
            continue

        # 빈 메모 생성 직후 첫 텍스트 입력이 바로 이어지면, 빈 생성은 첫 텍스트 입력으로 승격
        if event.type == "ELEMENT_CREATE" and el is not None and el in empty_create_targets:
            merged_count += 1
            continue

        entry = _event_to_entry(
            event=event,
            members=member_names,
            element_types=element_types,
            element_texts=element_texts,
            promoted_create=(el is not None and empty_create_targets.get(el) == event.seq),
        )
        if entry is None:
            dropped_noise += 1
            continue

        if el is not None and empty_create_targets.get(el) == event.seq:
            entry = CompressedEntry(
                seq=entry.seq,
                end_seq=entry.end_seq,
                kind=entry.kind,
                who=entry.who,
                at=entry.at,
                text=entry.text,
                merged_count=2,
                el=entry.el,
                event_subtype=entry.event_subtype,
                meta=entry.meta,
            )
        raw_entries.append(entry)

    # 3단계: 채팅 사이 캔버스 구간 내 비인접 동일 요소 수정 병합 (예: 메모 A -> 메모 B -> 메모 A)
    segment_merged, seg_extra = _coalesce_canvas_segments(raw_entries, member_names)
    merged_count += seg_extra

    # 4단계: 연속 버스트 병합 (교차 펜 획, 교차 빈 도형, 연속 텍스트/색 수정, 연속 웃음 도배)
    coalesced, extra_merged = _coalesce_entries(segment_merged, member_names)
    merged_count += extra_merged

    # 5단계: 대량 이벤트 적응형 2단계 압축 (250줄 또는 14,000자 초과 시 자동 적용)
    final_entries, budget_merged, budget_dropped = _compact_high_volume(coalesced, member_names)
    merged_count += budget_merged

    return CompressedTimeline(
        entries=final_entries,
        total_events=len(ordered),
        dropped_noise_events=dropped_noise,
        merged_events=merged_count,
        budget_compacted_events=budget_dropped,
    )


def _build_element_index(
    ordered: Sequence[MeetingEvent],
    snapshot: Sequence[CanvasSnapshotElement],
) -> tuple[dict[int, str], dict[int, str]]:
    """화살표 연결 대상을 숫자가 아닌 실제 텍스트로 해석하기 위해 요소별 타입과 텍스트를 수집합니다."""
    types: dict[int, str] = {}
    texts: dict[int, str] = {}

    for item in snapshot:
        el_type = _normalize_type(item.type)
        if el_type:
            types[item.elementId] = el_type
        text = _extract_text(item.data)
        if text:
            texts[item.elementId] = text

    for event in ordered:
        el = event.el
        if el is None:
            continue
        payload = event.payload
        if event.type == "ELEMENT_CREATE":
            el_type = _normalize_type(payload.get("type"))
            if el_type:
                types[el] = el_type
            text = _extract_text(payload.get("data"))
            if text:
                texts[el] = text
        elif event.type == "ELEMENT_UPDATE":
            before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
            el_type = _normalize_type(before.get("type"))
            if el_type:
                types[el] = el_type
            before_text = _extract_text(before.get("data"))
            if before_text and el not in texts:
                texts[el] = before_text
            after_text = _extract_text(payload.get("data"))
            if after_text:
                texts[el] = after_text
        elif event.type == "ELEMENT_DELETE":
            before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
            el_type = _normalize_type(before.get("type"))
            if el_type:
                types[el] = el_type
            before_text = _extract_text(before.get("data"))
            if before_text and el not in texts:
                texts[el] = before_text

    return types, texts


def _find_ephemeral_elements(ordered: Sequence[MeetingEvent]) -> set[int]:
    """같은 구간에서 생성됐다가 유의미한 텍스트나 화살표 연결 없이 삭제된 일시적 요소 ID를 찾습니다."""
    created: set[int] = set()
    deleted: set[int] = set()
    had_meaning: set[int] = set()

    for event in ordered:
        el = event.el
        if el is None:
            continue
        payload = event.payload
        if event.type == "ELEMENT_CREATE":
            created.add(el)
            data = payload.get("data")
            if _extract_text(data) or _has_any_link(data):
                had_meaning.add(el)
        elif event.type == "ELEMENT_UPDATE":
            data = payload.get("data")
            before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
            if _extract_text(data) or _extract_text(before.get("data")) or _has_any_link(data):
                had_meaning.add(el)
        elif event.type == "ELEMENT_DELETE":
            deleted.add(el)
            before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
            if _extract_text(before.get("data")) or _has_any_link(before.get("data")):
                had_meaning.add(el)

    return (created & deleted) - had_meaning


def _find_empty_create_text_promotions(
    ordered: Sequence[MeetingEvent],
    ephemeral_elements: set[int],
) -> dict[int, int]:
    """텍스트가 비어 있던 MEMO/TEXT 생성을 최초 텍스트 입력 UPDATE 순번으로 승격합니다."""
    empty_created: set[int] = set()
    promotions: dict[int, int] = {}

    for event in ordered:
        el = event.el
        if el is None or el in ephemeral_elements:
            continue
        payload = event.payload
        if event.type == "ELEMENT_CREATE":
            el_type = _normalize_type(payload.get("type"))
            if el_type in _TEXT_ELEMENT_TYPES and not _extract_text(payload.get("data")):
                empty_created.add(el)
        elif event.type == "ELEMENT_UPDATE" and el in empty_created and el not in promotions:
            new_text = _extract_text(payload.get("data"))
            if new_text:
                promotions[el] = event.seq

    return promotions


def _event_to_entry(
    *,
    event: MeetingEvent,
    members: Mapping[int, str],
    element_types: Mapping[int, str],
    element_texts: Mapping[int, str],
    promoted_create: bool,
) -> CompressedEntry | None:
    actor = _format_actor(event.who, members)
    prefix = _prefix(event.seq, event.at, actor)
    payload = event.payload

    if event.type == "CHAT":
        content = str(payload.get("content", "")).strip()
        if not content:
            return None
        return CompressedEntry(
            seq=event.seq,
            end_seq=event.seq,
            kind="CHAT",
            who=event.who,
            at=event.at,
            text=f'{prefix} 채팅: "{_truncate(content)}"',
            event_subtype="CHAT",
            meta={"content": content},
        )

    el = event.el
    el_tag = f"(el={el})" if el is not None else ""

    if event.type == "ELEMENT_CREATE":
        el_type = _normalize_type(payload.get("type"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        label = _element_label(el_type)

        if el_type == "STROKE":
            return CompressedEntry(
                seq=event.seq,
                end_seq=event.seq,
                kind="CANVAS",
                who=event.who,
                at=event.at,
                text=f"{prefix} 보드에 펜 표시 1회",
                el=el,
                event_subtype="STROKE_BURST",
                meta={"count": 1, "actors": [event.who]},
            )

        if el_type == "ARROW":
            link_desc = _describe_arrow_links(data, element_texts)
            if not link_desc:
                return CompressedEntry(
                    seq=event.seq,
                    end_seq=event.seq,
                    kind="CANVAS",
                    who=event.who,
                    at=event.at,
                    text=f"{prefix} 화살표 추가{el_tag}",
                    el=el,
                    event_subtype="SHAPE_BURST",
                    meta={"shapes": {"화살표": 1}, "actors": [event.who]},
                )
            return CompressedEntry(
                seq=event.seq,
                end_seq=event.seq,
                kind="CANVAS",
                who=event.who,
                at=event.at,
                text=f"{prefix} 화살표 연결{el_tag}: {link_desc}",
                el=el,
                event_subtype="CREATE",
            )

        text = _extract_text(data)
        if el_type in _TEXT_ELEMENT_TYPES:
            if not text:
                return None
            fill = data.get("fill")
            fill_part = (
                f" (색상={fill})"
                if isinstance(fill, str) and fill and fill not in {"yellow", "white", "none"}
                else ""
            )
            return CompressedEntry(
                seq=event.seq,
                end_seq=event.seq,
                kind="CANVAS",
                who=event.who,
                at=event.at,
                text=f'{prefix} {label} 추가{el_tag}: "{_truncate(text)}"{fill_part}',
                el=el,
                event_subtype="CREATE",
                meta={"text": text, "label": label},
            )

        if el_type in _SHAPE_ELEMENT_TYPES:
            if text:
                return CompressedEntry(
                    seq=event.seq,
                    end_seq=event.seq,
                    kind="CANVAS",
                    who=event.who,
                    at=event.at,
                    text=f'{prefix} {label} 추가{el_tag}: "{_truncate(text)}"',
                    el=el,
                    event_subtype="CREATE",
                    meta={"text": text, "label": label},
                )
            return CompressedEntry(
                seq=event.seq,
                end_seq=event.seq,
                kind="CANVAS",
                who=event.who,
                at=event.at,
                text=f"{prefix} 보드 도형 배치: {label} 1개",
                el=el,
                event_subtype="SHAPE_BURST",
                meta={"shapes": {label: 1}, "actors": [event.who]},
            )

        extra = _summarize_meaningful_fields(data)
        detail = f": {extra}" if extra else ""
        return CompressedEntry(
            seq=event.seq,
            end_seq=event.seq,
            kind="CANVAS",
            who=event.who,
            at=event.at,
            text=f"{prefix} {label} 추가{el_tag}{detail}",
            el=el,
            event_subtype="CREATE",
        )

    if event.type == "ELEMENT_UPDATE":
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        before_data = before.get("data") if isinstance(before.get("data"), dict) else {}
        el_type = _normalize_type(before.get("type")) or (element_types.get(el, "") if el is not None else "")
        label = _element_label(el_type)

        old_text = _extract_text(before_data)
        new_text = _extract_text(data) if _TEXT_FIELDS.intersection(data) else old_text
        has_text_change = new_text != old_text

        link_changes = _describe_arrow_link_changes(data, before_data, element_texts)

        has_fill_change = False
        old_fill = before_data.get("fill") if isinstance(before_data.get("fill"), str) else ""
        new_fill = data.get("fill") if isinstance(data.get("fill"), str) else ""
        target_label_text = new_text or old_text or (element_texts.get(el, "") if el is not None else "")
        if "fill" in data and new_fill and new_fill != old_fill and (target_label_text or el_type in _TEXT_ELEMENT_TYPES):
            has_fill_change = True

        unknown_keys = {
            k: v
            for k, v in data.items()
            if k not in _VISUAL_NOISE_KEYS
            and k not in _TEXT_FIELDS
            and k not in {"fill", "startLink", "endLink"}
            and v is not None
        }

        if not (has_text_change or link_changes or has_fill_change or unknown_keys):
            return None

        if promoted_create and has_text_change and not link_changes and not unknown_keys:
            return CompressedEntry(
                seq=event.seq,
                end_seq=event.seq,
                kind="CANVAS",
                who=event.who,
                at=event.at,
                text=f'{prefix} {label} 추가{el_tag}: "{_truncate(new_text)}"',
                el=el,
                event_subtype="CREATE",
                meta={"text": new_text, "label": label},
            )

        parts: list[str] = []
        subtype = "OTHER"
        meta: dict[str, Any] = {"label": label}

        if has_text_change:
            subtype = "TEXT_UPDATE"
            meta["before_text"] = old_text
            meta["after_text"] = new_text
            if old_text:
                parts.append(f'"{_truncate(old_text)}" -> "{_truncate(new_text)}"')
            else:
                parts.append(f'"{_truncate(new_text)}" 입력')

        if link_changes:
            if subtype == "OTHER":
                subtype = "LINK_UPDATE"
            parts.append(link_changes)

        if has_fill_change:
            if subtype == "OTHER":
                subtype = "FILL_UPDATE"
                meta["before_fill"] = old_fill
                meta["after_fill"] = new_fill
                meta["target_text"] = target_label_text
            fill_change = f"{old_fill} -> {new_fill}" if old_fill else new_fill
            parts.append(f"색상 변경({fill_change})")

        if unknown_keys:
            parts.append(_summarize_meaningful_fields(unknown_keys))

        subject = (
            f'{label}("{_short_label(target_label_text)}", el={el})'
            if (not has_text_change and target_label_text and el is not None)
            else f"{label}{el_tag}"
        )
        verb = "연결 변경" if subtype == "LINK_UPDATE" else "수정"
        return CompressedEntry(
            seq=event.seq,
            end_seq=event.seq,
            kind="CANVAS",
            who=event.who,
            at=event.at,
            text=f"{prefix} {subject} {verb}: {' / '.join(parts)}",
            el=el,
            event_subtype=subtype,
            meta=meta,
        )

    if event.type == "ELEMENT_DELETE":
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        before_data = before.get("data") if isinstance(before.get("data"), dict) else {}
        el_type = _normalize_type(before.get("type")) or (element_types.get(el, "") if el is not None else "")
        label = _element_label(el_type)
        prev_text = _extract_text(before_data)

        if el_type == "STROKE":
            return None

        if el_type == "ARROW":
            link_desc = _describe_arrow_links(before_data, element_texts)
            if not link_desc:
                return None
            return CompressedEntry(
                seq=event.seq,
                end_seq=event.seq,
                kind="CANVAS",
                who=event.who,
                at=event.at,
                text=f"{prefix} 화살표 연결 삭제{el_tag}: {link_desc}",
                el=el,
                event_subtype="DELETE",
            )

        if prev_text:
            return CompressedEntry(
                seq=event.seq,
                end_seq=event.seq,
                kind="CANVAS",
                who=event.who,
                at=event.at,
                text=f'{prefix} {label} 삭제{el_tag}: "{_truncate(prev_text)}"',
                el=el,
                event_subtype="DELETE",
            )

        if el_type in _SHAPE_ELEMENT_TYPES or el_type in _TEXT_ELEMENT_TYPES:
            return None

        return CompressedEntry(
            seq=event.seq,
            end_seq=event.seq,
            kind="CANVAS",
            who=event.who,
            at=event.at,
            text=f"{prefix} {label} 삭제{el_tag}",
            el=el,
            event_subtype="DELETE",
        )

    extra = _summarize_meaningful_fields(payload)
    detail = f": {extra}" if extra else ""
    return CompressedEntry(
        seq=event.seq,
        end_seq=event.seq,
        kind="CANVAS",
        who=event.who,
        at=event.at,
        text=f"{prefix} {event.type}{el_tag}{detail}",
        el=el,
        event_subtype="OTHER",
    )


def _coalesce_canvas_segments(
    entries: Sequence[CompressedEntry],
    members: Mapping[int, str],
) -> tuple[list[CompressedEntry], int]:
    """채팅 사이의 캔버스 전용 구간에서 서로 다른 요소 편집이 번갈아 일어나도 같은 요소의 중복 수정을 합칩니다."""
    result: list[CompressedEntry] = []
    merged = 0
    segment: list[CompressedEntry] = []

    def flush_segment() -> None:
        nonlocal merged
        if not segment:
            return
        compacted, seg_merged = _compact_single_canvas_segment(segment, members)
        result.extend(compacted)
        merged += seg_merged
        segment.clear()

    for entry in entries:
        if entry.kind == "CHAT":
            flush_segment()
            result.append(entry)
        else:
            segment.append(entry)
    flush_segment()
    return result, merged


def _compact_single_canvas_segment(
    segment: Sequence[CompressedEntry],
    members: Mapping[int, str],
) -> tuple[list[CompressedEntry], int]:
    """단일 캔버스 구간에서 같은 요소(el)에 대한 반복 텍스트/색상 변경을 최종 순변화로 통합합니다."""
    if len(segment) <= 1:
        return list(segment), 0

    output: list[CompressedEntry | None] = []
    # (el, subtype_group) -> output index
    active_text_slot: dict[int, int] = {}
    active_fill_slot: dict[int, int] = {}
    merged = 0

    for cur in segment:
        el = cur.el
        if el is not None and cur.event_subtype in {"CREATE", "TEXT_UPDATE"} and "label" in cur.meta:
            prev_idx = active_text_slot.get(el)
            if prev_idx is not None and output[prev_idx] is not None:
                prev = output[prev_idx]
                assert prev is not None
                if prev.event_subtype == "CREATE" and cur.event_subtype == "TEXT_UPDATE":
                    final_text = str(cur.meta.get("after_text", ""))
                    label = str(prev.meta.get("label") or cur.meta.get("label") or "메모")
                    actor = _format_actor(cur.who, members)
                    output[prev_idx] = None
                    output.append(
                        CompressedEntry(
                            seq=cur.seq,
                            end_seq=cur.end_seq,
                            kind="CANVAS",
                            who=cur.who,
                            at=cur.at,
                            text=f'{_prefix(cur.seq, cur.at, actor)} {label} 추가(el={el}): "{_truncate(final_text)}"',
                            merged_count=prev.merged_count + cur.merged_count,
                            el=el,
                            event_subtype="CREATE",
                            meta={"text": final_text, "label": label},
                        )
                    )
                    active_text_slot[el] = len(output) - 1
                    merged += 1
                    continue
                if prev.event_subtype == "TEXT_UPDATE" and cur.event_subtype == "TEXT_UPDATE":
                    initial_before = str(prev.meta.get("before_text", ""))
                    final_after = str(cur.meta.get("after_text", ""))
                    label = str(cur.meta.get("label") or prev.meta.get("label") or "메모")
                    output[prev_idx] = None
                    if initial_before == final_after:
                        active_text_slot.pop(el, None)
                        merged += 2
                        continue
                    actor = _format_actor(cur.who, members)
                    diff_text = (
                        f'"{_truncate(initial_before)}" -> "{_truncate(final_after)}"'
                        if initial_before
                        else f'"{_truncate(final_after)}" 입력'
                    )
                    output.append(
                        CompressedEntry(
                            seq=cur.seq,
                            end_seq=cur.end_seq,
                            kind="CANVAS",
                            who=cur.who,
                            at=cur.at,
                            text=f"{_prefix(cur.seq, cur.at, actor)} {label}(el={el}) 수정: {diff_text}",
                            merged_count=prev.merged_count + cur.merged_count,
                            el=el,
                            event_subtype="TEXT_UPDATE",
                            meta={"before_text": initial_before, "after_text": final_after, "label": label},
                        )
                    )
                    active_text_slot[el] = len(output) - 1
                    merged += 1
                    continue
            output.append(cur)
            active_text_slot[el] = len(output) - 1
            continue

        if el is not None and cur.event_subtype == "FILL_UPDATE":
            prev_idx = active_fill_slot.get(el)
            if prev_idx is not None and output[prev_idx] is not None:
                prev = output[prev_idx]
                assert prev is not None
                initial_fill = str(prev.meta.get("before_fill", ""))
                final_fill = str(cur.meta.get("after_fill", ""))
                label = str(cur.meta.get("label") or prev.meta.get("label") or "메모")
                target_text = str(cur.meta.get("target_text") or prev.meta.get("target_text") or "")
                output[prev_idx] = None
                if initial_fill == final_fill:
                    active_fill_slot.pop(el, None)
                    merged += 2
                    continue
                actor = _format_actor(cur.who, members)
                subject = (
                    f'{label}("{_short_label(target_text)}", el={el})'
                    if target_text
                    else f"{label}(el={el})"
                )
                fill_change = f"{initial_fill} -> {final_fill}" if initial_fill else final_fill
                output.append(
                    CompressedEntry(
                        seq=cur.seq,
                        end_seq=cur.end_seq,
                        kind="CANVAS",
                        who=cur.who,
                        at=cur.at,
                        text=f"{_prefix(cur.seq, cur.at, actor)} {subject} 수정: 색상 변경({fill_change})",
                        merged_count=prev.merged_count + cur.merged_count,
                        el=el,
                        event_subtype="FILL_UPDATE",
                        meta={
                            "before_fill": initial_fill,
                            "after_fill": final_fill,
                            "label": label,
                            "target_text": target_text,
                        },
                    )
                )
                active_fill_slot[el] = len(output) - 1
                merged += 1
                continue
            output.append(cur)
            active_fill_slot[el] = len(output) - 1
            continue

        # DELETE나 다른 유형이 오면 해당 요소의 이전 텍스트/색 슬롯은 종료
        if el is not None and cur.event_subtype == "DELETE":
            active_text_slot.pop(el, None)
            active_fill_slot.pop(el, None)
        output.append(cur)

    return [item for item in output if item is not None], merged


def _coalesce_entries(
    entries: Sequence[CompressedEntry],
    members: Mapping[int, str],
) -> tuple[list[CompressedEntry], int]:
    """연속된 동일 성격의 이벤트(다중 사용자 교차 펜/도형 버스트 포함)를 하나의 의미 단위로 병합합니다."""
    result: list[CompressedEntry] = []
    merged = 0

    for cur in entries:
        if not result:
            result.append(cur)
            continue

        prev = result[-1]

        # 1) 연속 펜 표시 버스트 병합 (여러 사용자가 동시에 번갈아 그려도 하나로 병합)
        if prev.event_subtype == "STROKE_BURST" and cur.event_subtype == "STROKE_BURST":
            total = int(prev.meta.get("count", 1)) + int(cur.meta.get("count", 1))
            actors = _merge_actor_ids(prev.meta.get("actors"), cur.meta.get("actors"), prev.who, cur.who)
            actor_label = _format_actors(actors, members)
            result[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CANVAS",
                who=cur.who,
                at=cur.at,
                text=f"{_prefix(cur.seq, cur.at, actor_label)} 보드에 펜 표시 {total}회",
                merged_count=prev.merged_count + cur.merged_count,
                el=cur.el,
                event_subtype="STROKE_BURST",
                meta={"count": total, "actors": actors},
            )
            merged += 1
            continue

        # 2) 연속 빈 도형 배치 병합 (여러 사용자 교차 배치 포함)
        if prev.event_subtype == "SHAPE_BURST" and cur.event_subtype == "SHAPE_BURST":
            shapes = dict(prev.meta.get("shapes", {}))
            for name, cnt in cur.meta.get("shapes", {}).items():
                shapes[name] = shapes.get(name, 0) + cnt
            actors = _merge_actor_ids(prev.meta.get("actors"), cur.meta.get("actors"), prev.who, cur.who)
            actor_label = _format_actors(actors, members)
            summary = ", ".join(f"{name} {cnt}개" for name, cnt in shapes.items())
            result[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CANVAS",
                who=cur.who,
                at=cur.at,
                text=f"{_prefix(cur.seq, cur.at, actor_label)} 보드 도형 배치: {summary}",
                merged_count=prev.merged_count + cur.merged_count,
                el=cur.el,
                event_subtype="SHAPE_BURST",
                meta={"shapes": shapes, "actors": actors},
            )
            merged += 1
            continue

        # 3) 같은 작성자의 연속 웃음/기호 도배만 1줄로 축약 ("네", "ㅇㅇ", "좋아요" 등은 보존)
        if (
            prev.event_subtype == "CHAT"
            and cur.event_subtype == "CHAT"
            and prev.who == cur.who
            and _LAUGH_ONLY_RE.match(str(prev.meta.get("content", "")))
            and _LAUGH_ONLY_RE.match(str(cur.meta.get("content", "")))
        ):
            merged += 1
            continue

        result.append(cur)

    return result, merged


def _compact_high_volume(
    entries: Sequence[CompressedEntry],
    members: Mapping[int, str],
) -> tuple[list[CompressedEntry], int, int]:
    """초대량 이벤트 입력에서도 응답 시간과 토큰 예산 안에서 전체 회의 흐름을 보존하기 위한 2단계 압축."""
    total_chars = sum(len(entry.text) + 1 for entry in entries)
    if len(entries) <= HIGH_VOLUME_LINE_THRESHOLD and total_chars <= HIGH_VOLUME_CHAR_THRESHOLD:
        return list(entries), 0, 0

    merged = 0
    dropped = 0

    # 2-A) 대량 입력에서는 저신호 펜/빈 도형 버스트와 단순 웃음 채팅을 먼저 정리
    filtered: list[CompressedEntry] = []
    for entry in entries:
        if entry.event_subtype in {"STROKE_BURST", "SHAPE_BURST"}:
            dropped += entry.merged_count
            continue
        if entry.event_subtype == "CHAT" and _LAUGH_ONLY_RE.match(str(entry.meta.get("content", ""))):
            dropped += entry.merged_count
            continue
        filtered.append(entry)

    # 2-B) 같은 화자의 연속 단문 채팅(<=40자)을 최대 4건씩 한 턴으로 병합 (발화 맥락 보존 + 줄 수 대폭 절감)
    turn_merged: list[CompressedEntry] = []
    for cur in filtered:
        if turn_merged and _can_merge_short_chat_turn(turn_merged[-1], cur):
            prev = turn_merged[-1]
            turn_count = int(prev.meta.get("turn_count", 1)) + 1
            prev_content = str(prev.meta.get("content", ""))
            cur_content = str(cur.meta.get("content", ""))
            combined = f"{prev_content} / {cur_content}"
            actor = _format_actor(cur.who, members)
            turn_merged[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CHAT",
                who=cur.who,
                at=cur.at,
                text=f'{_prefix(cur.seq, cur.at, actor)} 채팅: "{_truncate(combined)}"',
                merged_count=prev.merged_count + cur.merged_count,
                event_subtype="CHAT",
                meta={"content": combined, "turn_count": turn_count},
            )
            merged += 1
        else:
            turn_merged.append(cur)

    # 2-C) 그래도 총 예산(450줄 / 32,000자)을 넘으면 최신 구간은 그대로 보존하고,
    # 앞쪽 장기 이력은 보드 변경·결정/질문 신호 채팅을 우선 선별해 전 구간 균등 보존
    total_chars = sum(len(entry.text) + 1 for entry in turn_merged)
    if len(turn_merged) <= MAX_TOTAL_BUDGET_LINES and total_chars <= MAX_TOTAL_BUDGET_CHARS:
        return turn_merged, merged, dropped

    tail_size = min(PROTECTED_RECENT_LINES, len(turn_merged))
    head = turn_merged[:-tail_size] if tail_size < len(turn_merged) else []
    tail = turn_merged[-tail_size:] if tail_size > 0 else []

    tail_chars = sum(len(entry.text) + 1 for entry in tail)
    head_line_budget = max(0, MAX_TOTAL_BUDGET_LINES - len(tail))
    head_char_budget = max(0, MAX_TOTAL_BUDGET_CHARS - tail_chars)

    selected_head, head_dropped = _select_high_signal_head(head, head_line_budget, head_char_budget)
    dropped += head_dropped
    return selected_head + tail, merged, dropped


def _can_merge_short_chat_turn(prev: CompressedEntry, cur: CompressedEntry) -> bool:
    if prev.event_subtype != "CHAT" or cur.event_subtype != "CHAT":
        return False
    if prev.who != cur.who:
        return False
    if int(prev.meta.get("turn_count", 1)) >= _SHORT_CHAT_TURN_MAX_MERGE:
        return False
    prev_content = str(prev.meta.get("content", ""))
    cur_content = str(cur.meta.get("content", ""))
    if len(cur_content) > _SHORT_CHAT_TURN_MAX_LEN:
        return False
    if len(prev_content) + len(cur_content) + 3 > _MAX_TEXT_LEN:
        return False
    if prev.at is not None and cur.at is not None:
        if abs((cur.at - prev.at).total_seconds()) > 120:
            return False
    return True


def _select_high_signal_head(
    head: Sequence[CompressedEntry],
    line_budget: int,
    char_budget: int,
) -> tuple[list[CompressedEntry], int]:
    """장기 회의 앞 구간에서 중요도 순(보드 핵심 변경 > 결정/질문 채팅 > 일반 채팅)으로 예산 내 선별합니다."""
    if not head or line_budget <= 0 or char_budget <= 0:
        return [], sum(entry.merged_count for entry in head)

    scored: list[tuple[int, int, CompressedEntry]] = []
    for idx, entry in enumerate(head):
        scored.append((_signal_priority(entry), idx, entry))

    # 우선순위 높은 항목 먼저 고르되, 같은 우선순위 내에서는 전 구간 균등 분포를 위해 인덱스 기준 처리
    by_priority: dict[int, list[tuple[int, CompressedEntry]]] = {}
    for priority, idx, entry in scored:
        by_priority.setdefault(priority, []).append((idx, entry))

    chosen_indices: set[int] = set()
    used_lines = 0
    used_chars = 0

    for priority in sorted(by_priority.keys(), reverse=True):
        group = by_priority[priority]
        if used_lines >= line_budget or used_chars >= char_budget:
            break

        remaining_lines = line_budget - used_lines
        if len(group) > remaining_lines:
            # 같은 중요도 그룹이 남은 줄 수보다 많으면 시간축에서 균등 샘플링해 초반·중반 모두 보존
            step = len(group) / remaining_lines
            candidates = [group[int(i * step)] for i in range(remaining_lines)]
        else:
            candidates = group

        for idx, entry in candidates:
            entry_chars = len(entry.text) + 1
            if used_lines + 1 > line_budget or used_chars + entry_chars > char_budget:
                continue
            chosen_indices.add(idx)
            used_lines += 1
            used_chars += entry_chars

    selected = [entry for idx, entry in enumerate(head) if idx in chosen_indices]
    dropped = sum(entry.merged_count for idx, entry in enumerate(head) if idx not in chosen_indices)
    return selected, dropped


def _signal_priority(entry: CompressedEntry) -> int:
    if entry.kind == "CANVAS":
        if entry.event_subtype in {"CREATE", "TEXT_UPDATE", "DELETE", "LINK_UPDATE"}:
            return 4
        return 2
    content = str(entry.meta.get("content", ""))
    if _HIGH_SIGNAL_CHAT_RE.search(content):
        return 3
    if len(content) >= 20:
        return 2
    return 1


def _merge_actor_ids(
    prev_actors: Any,
    cur_actors: Any,
    prev_who: int | None,
    cur_who: int | None,
) -> list[int | None]:
    seen: list[int | None] = []
    sources: list[Any] = []
    if isinstance(prev_actors, list):
        sources.extend(prev_actors)
    else:
        sources.append(prev_who)
    if isinstance(cur_actors, list):
        sources.extend(cur_actors)
    else:
        sources.append(cur_who)
    for actor in sources:
        if actor not in seen:
            seen.append(actor)
    return seen


def _format_actors(actors: Sequence[int | None], members: Mapping[int, str]) -> str:
    unique = [a for a in actors if a is not None]
    if not unique:
        return "알 수 없음"
    first = _format_actor(unique[0], members)
    if len(unique) == 1:
        return first
    return f"{first} 외 {len(unique) - 1}명"


def _describe_arrow_links(data: Mapping[str, Any], element_texts: Mapping[int, str]) -> str:
    start = _format_link_target(data.get("startLink"), element_texts)
    end = _format_link_target(data.get("endLink"), element_texts)
    if start and end:
        return f"{start} -> {end}"
    if start:
        return f"시작={start}"
    if end:
        return f"끝={end}"
    return ""


def _describe_arrow_link_changes(
    data: Mapping[str, Any],
    before_data: Mapping[str, Any],
    element_texts: Mapping[int, str],
) -> str:
    parts: list[str] = []
    for key, label in (("startLink", "시작"), ("endLink", "끝")):
        if key not in data:
            continue
        new_link = data[key]
        old_link = before_data.get(key)
        if new_link == old_link:
            continue
        if new_link is None:
            old_target = _format_link_target(old_link, element_texts)
            parts.append(f"{label} 연결 해제({old_target})" if old_target else f"{label} 연결 해제")
        else:
            new_target = _format_link_target(new_link, element_texts)
            if new_target:
                parts.append(f"{label} -> {new_target}")
    return " / ".join(parts)


def _format_link_target(link: Any, element_texts: Mapping[int, str]) -> str:
    if not isinstance(link, Mapping):
        return ""
    raw_id = link.get("elementId")
    if isinstance(raw_id, int) and not isinstance(raw_id, bool):
        text = element_texts.get(raw_id)
        return f'"{_short_label(text)}"(el={raw_id})' if text else f"el={raw_id}"
    if isinstance(raw_id, str) and raw_id.strip():
        return f"el={raw_id.strip()}"
    return ""


def _has_any_link(data: Any) -> bool:
    if not isinstance(data, Mapping):
        return False
    return isinstance(data.get("startLink"), Mapping) or isinstance(data.get("endLink"), Mapping)


def _normalize_type(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    upper = raw.strip().upper()
    return "MEMO" if upper == "NOTE" else upper


def _element_label(el_type: str) -> str:
    return _ELEMENT_LABELS.get(el_type, el_type or "요소")


def _extract_text(data: Any) -> str:
    if isinstance(data, Mapping) and isinstance(data.get("text"), str):
        return data["text"].strip()
    return table_text(data.get("cells")) if isinstance(data, Mapping) else ""


def _format_actor(who: int | None, members: Mapping[int, str]) -> str:
    if who is None:
        return "알 수 없음"
    return members.get(who, f"사용자#{who}")


def _prefix(seq: int, at: datetime | None, actor: str) -> str:
    time_part = f" {at.strftime('%H:%M')}" if at is not None else ""
    return f"[#{seq}{time_part} {actor}]"


def _summarize_meaningful_fields(data: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key, value in data.items():
        if key in _VISUAL_NOISE_KEYS or value is None:
            continue
        if isinstance(value, str):
            stripped = value.strip()
            if stripped:
                parts.append(f'{key}="{_truncate(stripped)}"')
        elif isinstance(value, (bool, int, float)):
            parts.append(f"{key}={value}")
        elif isinstance(value, list):
            parts.append(f"{key}=항목 {len(value)}개")
        elif isinstance(value, dict):
            nested = _summarize_meaningful_fields(value)
            if nested:
                parts.append(f"{key}={{{nested}}}")
    return " / ".join(parts)


def _truncate(text: str) -> str:
    if len(text) <= _MAX_TEXT_LEN:
        return text
    return text[:_MAX_TEXT_LEN] + "…"


def _short_label(text: str) -> str:
    if len(text) <= _MAX_LABEL_LEN:
        return text
    return text[:_MAX_LABEL_LEN] + "…"
