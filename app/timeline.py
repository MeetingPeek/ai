"""회의 이벤트 배열 전처리(LLM 입력 포맷)와 근거(seq) 환각 검증 유틸리티.

어떤 AI 기능(캐치업, Q&A, 보드 제안, 향후 RAG)을 붙이더라도 공통으로 필요한 두 가지를 담당합니다:
1. `format_events_for_llm`: 원시 JSON 이벤트를 LLM이 이해하기 쉽고 토큰을 아끼는 타임라인으로 변환.
   - 특히 `STROKE`의 긴 좌표 배열(`points`)은 개수와 기준 좌표만 남겨 토큰 폭증을 막습니다.
2. `validate_sources`: LLM이 반환한 근거 `seq`가 실제 입력 이벤트에 존재하는지 검증하고,
   `CHAT` 이벤트의 `messageId`를 원본 기준으로 보정해 환각 근거 링크를 차단합니다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.schemas import MeetingEvent, SourceRef

_ELEMENT_LABELS = {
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

_LINK_LABELS = (
    ("startLink", "시작 연결"),
    ("endLink", "끝 연결"),
)

# 좌표 배열처럼 길이가 길어 토큰을 많이 차지하는 JSONB 키는 개수만 요약합니다.
_COMPRESSED_LIST_KEYS = {"points"}
_MAX_STRING_PREVIEW = 120
_MAX_INLINE_LIST_ITEMS = 5


def latest_seq(events: Sequence[MeetingEvent]) -> int:
    """이벤트 목록의 마지막 순번을 반환합니다. 비어 있으면 0입니다."""
    if not events:
        return 0
    return max(event.seq for event in events)


def format_events_for_llm(
    events: Sequence[MeetingEvent],
    members: Mapping[int, str] | None = None,
) -> str:
    """회의 이벤트를 시간/순번 순의 간결한 텍스트 타임라인으로 변환합니다.

    [바꿀 수 있는 부분]
    - 프롬프트 스타일이나 요약 대상 속성을 바꾸고 싶으면 `_format_data`만 수정하면 됩니다.
    """
    member_names = members or {}
    lines: list[str] = []
    for event in sorted(events, key=lambda item: item.seq):
        who = _format_actor(event.who, member_names)
        time_part = f" {event.at.strftime('%H:%M')}" if event.at is not None else ""
        detail = _describe_event(event)
        lines.append(f"[#{event.seq}{time_part} {who}] {detail}")
    return "\n".join(lines)


def validate_sources(
    sources: Sequence[SourceRef],
    events: Sequence[MeetingEvent],
) -> list[SourceRef]:
    """LLM이 인용한 근거 중 실제 입력 이벤트에 존재하는 `seq`만 남기고 중복을 제거합니다.

    - 입력에 없는 `seq`(환각)는 제거합니다.
    - `CHAT` 이벤트라면 원본 payload의 `messageId`로 정규화합니다.
    - 캔버스 이벤트라면 `messageId`를 `None`으로 맞춥니다.
    """
    by_seq = {event.seq: event for event in events}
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


def _format_actor(who: int | None, members: Mapping[int, str]) -> str:
    if who is None:
        return "알 수 없음"
    return members.get(who, f"사용자#{who}")


def _describe_event(event: MeetingEvent) -> str:
    payload = event.payload

    if event.type == "CHAT":
        msg_id = payload.get("messageId")
        content = str(payload.get("content", "")).strip()
        msg_tag = f"(msg={msg_id})" if isinstance(msg_id, int) else ""
        return f'채팅{msg_tag}: "{content}"'

    el_tag = f"(el={event.el})" if event.el is not None else ""

    if event.type == "ELEMENT_CREATE":
        label = _element_label(payload.get("type"))
        summary = _format_data(payload.get("data"))
        return f"{label} 생성{el_tag}: {summary}" if summary else f"{label} 생성{el_tag}"

    if event.type == "ELEMENT_UPDATE":
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        label = _element_label(before.get("type"))
        changes = _format_data(payload.get("data"), include_null_links=True)
        return f"{label} 수정{el_tag}: {changes}" if changes else f"{label} 수정{el_tag}"

    if event.type == "ELEMENT_DELETE":
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        label = _element_label(before.get("type"))
        prev_text = _extract_text(before.get("data"))
        return f'{label} 삭제{el_tag}: "{prev_text}"' if prev_text else f"{label} 삭제{el_tag}"

    # 향후 새 이벤트 타입이 추가되어도 payload의 핵심 필드를 자동으로 요약해 통과시킵니다.
    fallback = _format_data(payload)
    return f"{event.type}{el_tag}: {fallback}" if fallback else f"{event.type}{el_tag}"


def _element_label(raw_type: Any) -> str:
    if not isinstance(raw_type, str):
        return "요소"
    return _ELEMENT_LABELS.get(raw_type.upper(), raw_type.upper())


def _extract_text(data: Any) -> str:
    if isinstance(data, dict) and isinstance(data.get("text"), str):
        return data["text"].strip()
    return table_text(data.get("cells")) if isinstance(data, Mapping) else ""


def table_text(cells: Any) -> str:
    if not isinstance(cells, list):
        return ""
    lines = []
    for index, row in enumerate(cells, 1):
        if not isinstance(row, list):
            continue
        values = [cell.strip().replace("\n", " ") if isinstance(cell, str) else "" for cell in row]
        if any(values):
            lines.append(f"{index}행: {' | '.join(values)}")
    return " / ".join(lines)


def _format_data(data: Any, *, include_null_links: bool = False) -> str:
    """JSONB data 딕셔너리를 LLM 입력용 요약 문자열로 변환합니다.

    알려진 핵심 속성(`text`, `x`/`y`, `fill`, `startLink`/`endLink`)은 읽기 쉽게 정리하고,
    `points` 같은 대용량 좌표 배열은 개수로 압축합니다.
    앞으로 JSONB에 어떤 신규 필드가 추가되더라도 누락 없이 자동으로 포함합니다.
    """
    if not isinstance(data, dict) or not data:
        return ""

    parts: list[str] = []
    handled: set[str] = set()

    text = data.get("text")
    if isinstance(text, str) and text.strip():
        parts.append(f'"{_truncate(text.strip())}"')
        handled.add("text")

    if isinstance(data.get("cells"), list):
        cells = table_text(data["cells"])
        parts.append(f'표 셀: "{_truncate(cells)}"' if cells else "빈 표")
        handled.add("cells")

    if "x" in data or "y" in data:
        coords = []
        if "x" in data and data["x"] is not None:
            coords.append(f"x={data['x']}")
            handled.add("x")
        if "y" in data and data["y"] is not None:
            coords.append(f"y={data['y']}")
            handled.add("y")
        if coords:
            parts.append(", ".join(coords))

    if isinstance(data.get("fill"), str) and data["fill"]:
        parts.append(f"배경={data['fill']}")
        handled.add("fill")

    for key in _COMPRESSED_LIST_KEYS:
        if key in data and isinstance(data[key], list):
            label = "좌표" if key == "points" else key
            parts.append(f"{label} {len(data[key])}개")
            handled.add(key)

    for key, label in _LINK_LABELS:
        if key not in data:
            continue
        link = data[key]
        if link is None:
            if include_null_links:
                parts.append(f"{label}=연결 해제")
            handled.add(key)
        elif isinstance(link, dict):
            formatted_link = _format_link(link)
            if formatted_link:
                parts.append(f"{label}={formatted_link}")
                handled.add(key)

    # 알려지지 않은 신규 JSONB 필드도 모두 자동으로 포함 (None은 생략)
    for key, value in data.items():
        if key in handled or value is None:
            continue
        formatted = _format_value(value)
        if formatted:
            parts.append(f"{key}={formatted}")

    return " / ".join(parts)


def _format_link(link: Mapping[str, Any]) -> str:
    element_id = link.get("elementId")
    if isinstance(element_id, int) and not isinstance(element_id, bool):
        return f"el {element_id}"
    if isinstance(element_id, str) and element_id.strip():
        return f"el {element_id.strip()}"
    return ""


def _format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return f'"{_truncate(stripped)}"' if stripped else ""
    if isinstance(value, list):
        if len(value) > _MAX_INLINE_LIST_ITEMS:
            return f"항목 {len(value)}개"
        items = [_format_value(item) for item in value]
        return "[" + ", ".join(item for item in items if item) + "]"
    if isinstance(value, dict):
        nested = _format_data(value)
        return f"{{{nested}}}" if nested else ""
    return _truncate(str(value))


def _truncate(text: str) -> str:
    if len(text) <= _MAX_STRING_PREVIEW:
        return text
    return text[:_MAX_STRING_PREVIEW] + "…"
