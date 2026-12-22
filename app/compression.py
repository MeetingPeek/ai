"""캐치업 요약을 위한 의미 중심 이벤트 전처리 및 압축 엔진.

원시 회의 이벤트(`CHAT`, `ELEMENT_CREATE`, `ELEMENT_UPDATE`, `ELEMENT_DELETE`)에서
시각적 노이즈(순서 z 변경, 좌표 이동, 크기 조절, 서식 조정, 빈 도형 생성 후 즉시 삭제)를 제거하고,
연속 편집과 펜 획을 의미 단위로 병합해 LLM이 핵심 논의와 보드 변경만 정확히 파악하도록 만듭니다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.schemas import CanvasSnapshotElement, MeetingEvent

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

_TEXT_ELEMENT_TYPES = {"MEMO", "NOTE", "TEXT"}
_SHAPE_ELEMENT_TYPES = {"RECT", "ELLIPSE", "DIAMOND"}

# 시각적 배치·서식만 바꾸는 키: 이 키들만 바뀐 수정은 요약 노이즈로 간주합니다.
_VISUAL_NOISE_KEYS = {
    "x",
    "y",
    "width",
    "height",
    "z",
    "fontSize",
    "textAlign",
    "textColor",
    "points",
}

# 반복 웃음/자음만 연속 도배될 때만 축약하기 위한 패턴 ("네", "ㅇㅇ", "좋아요" 등 동의 표현은 보존)
_LAUGH_ONLY_RE = re.compile(r"^[ㅋㅎㅠㅜ!?.~\s]+$")
_MAX_TEXT_LEN = 180
_MAX_LABEL_LEN = 28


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
    event_subtype: str = ""  # "CREATE" | "TEXT_UPDATE" | "FILL_UPDATE" | "LINK_UPDATE" | "DELETE" | "STROKE_BURST" | "SHAPE_BURST" | "CHAT" | "OTHER"
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CompressedTimeline:
    """압축 결과와 통계(토큰 절감 검증 및 빈 노이즈 판별용)."""

    entries: list[CompressedEntry]
    total_events: int
    dropped_noise_events: int
    merged_events: int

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

        # 승격된 빈 생성은 2개 이벤트가 하나로 합쳐진 것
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

    # 3단계: 연속 버스트 병합 (같은 요소 연속 텍스트/색 수정, 연속 펜 획, 연속 빈 도형 배치, 연속 웃음 도배)
    coalesced, extra_merged = _coalesce_entries(raw_entries, member_names, element_types, element_texts)
    merged_count += extra_merged

    return CompressedTimeline(
        entries=coalesced,
        total_events=len(ordered),
        dropped_noise_events=dropped_noise,
        merged_events=merged_count,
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
                meta={"count": 1},
            )

        if el_type == "ARROW":
            link_desc = _describe_arrow_links(data, element_texts)
            if not link_desc:
                # 연결 대상이 없는 단순 화살표 선은 도형 배치로 취급
                return CompressedEntry(
                    seq=event.seq,
                    end_seq=event.seq,
                    kind="CANVAS",
                    who=event.who,
                    at=event.at,
                    text=f"{prefix} 화살표 추가{el_tag}",
                    el=el,
                    event_subtype="SHAPE_BURST",
                    meta={"shapes": {"화살표": 1}},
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
                # 끝까지 빈 메모/텍스트로 남은 생성은 요약 노이즈
                return None
            fill = data.get("fill")
            fill_part = f" (색상={fill})" if isinstance(fill, str) and fill and fill not in {"yellow", "white", "none"} else ""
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
                meta={"shapes": {label: 1}},
            )

        # 알 수 없는 신규 요소 타입은 핵심 텍스트/속성 보존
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

        # 텍스트 변경 판별 (실제 strip 기준 변화가 있을 때만 의미 있음)
        has_text_change = False
        old_text = _extract_text(before_data)
        new_text = _extract_text(data) if "text" in data else old_text
        if "text" in data and new_text != old_text:
            has_text_change = True

        # 화살표 연결 변경 판별
        link_changes = _describe_arrow_link_changes(data, before_data, element_texts)

        # 배경색 변경 판별 (텍스트가 있는 요소나 명시적 강조 색 변경만 유지)
        has_fill_change = False
        old_fill = before_data.get("fill") if isinstance(before_data.get("fill"), str) else ""
        new_fill = data.get("fill") if isinstance(data.get("fill"), str) else ""
        target_label_text = new_text or old_text or (element_texts.get(el, "") if el is not None else "")
        if "fill" in data and new_fill and new_fill != old_fill and (target_label_text or el_type in _TEXT_ELEMENT_TYPES):
            has_fill_change = True

        # 알려지지 않은 신규 의미 키 판별 (시각 노이즈 키와 이미 처리한 키 제외)
        unknown_keys = {
            k: v
            for k, v in data.items()
            if k not in _VISUAL_NOISE_KEYS and k not in {"text", "fill", "startLink", "endLink"} and v is not None
        }

        if not (has_text_change or link_changes or has_fill_change or unknown_keys):
            # z 순서, x/y 이동, 크기, 글자 크기, 정렬, 좌표 미세조정 등 순수 시각 노이즈 -> 제거!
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

        subject = f'{label}("{_short_label(target_label_text)}", el={el})' if (not has_text_change and target_label_text and el is not None) else f"{label}{el_tag}"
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

        # 텍스트 없는 도형 삭제는 단순 정리 작업으로 간주해 제거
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

    # 향후 신규 이벤트 타입은 그대로 보존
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


def _coalesce_entries(
    entries: Sequence[CompressedEntry],
    members: Mapping[int, str],
    element_types: Mapping[int, str],
    element_texts: Mapping[int, str],
) -> tuple[list[CompressedEntry], int]:
    """연속된 동일 성격의 이벤트를 하나의 간결한 의미 단위로 병합합니다."""
    del element_types, element_texts
    result: list[CompressedEntry] = []
    merged = 0

    for cur in entries:
        if not result:
            result.append(cur)
            continue

        prev = result[-1]

        # 1) 같은 작성자의 연속 펜 표시 버스트 병합
        if prev.event_subtype == "STROKE_BURST" and cur.event_subtype == "STROKE_BURST" and prev.who == cur.who:
            total = int(prev.meta.get("count", 1)) + int(cur.meta.get("count", 1))
            actor = _format_actor(cur.who, members)
            result[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CANVAS",
                who=cur.who,
                at=cur.at,
                text=f"{_prefix(cur.seq, cur.at, actor)} 보드에 펜 표시 {total}회",
                merged_count=prev.merged_count + cur.merged_count,
                el=cur.el,
                event_subtype="STROKE_BURST",
                meta={"count": total},
            )
            merged += 1
            continue

        # 2) 같은 작성자의 연속 빈 도형 배치 병합
        if prev.event_subtype == "SHAPE_BURST" and cur.event_subtype == "SHAPE_BURST" and prev.who == cur.who:
            shapes = dict(prev.meta.get("shapes", {}))
            for name, cnt in cur.meta.get("shapes", {}).items():
                shapes[name] = shapes.get(name, 0) + cnt
            summary = ", ".join(f"{name} {cnt}개" for name, cnt in shapes.items())
            actor = _format_actor(cur.who, members)
            result[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CANVAS",
                who=cur.who,
                at=cur.at,
                text=f"{_prefix(cur.seq, cur.at, actor)} 보드 도형 배치: {summary}",
                merged_count=prev.merged_count + cur.merged_count,
                el=cur.el,
                event_subtype="SHAPE_BURST",
                meta={"shapes": shapes},
            )
            merged += 1
            continue

        # 3) 같은 요소 생성 직후 같은 작성자의 연속 텍스트 다듬기 -> CREATE에 최종 문구 반영
        if (
            prev.event_subtype == "CREATE"
            and cur.event_subtype == "TEXT_UPDATE"
            and prev.el is not None
            and prev.el == cur.el
            and prev.who == cur.who
        ):
            final_text = str(cur.meta.get("after_text", ""))
            label = str(prev.meta.get("label") or cur.meta.get("label") or "메모")
            actor = _format_actor(cur.who, members)
            result[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CANVAS",
                who=cur.who,
                at=cur.at,
                text=f'{_prefix(cur.seq, cur.at, actor)} {label} 추가(el={cur.el}): "{_truncate(final_text)}"',
                merged_count=prev.merged_count + cur.merged_count,
                el=cur.el,
                event_subtype="CREATE",
                meta={"text": final_text, "label": label},
            )
            merged += 1
            continue

        # 4) 같은 요소에 대한 같은 작성자의 연속 텍스트 수정 -> 최초 before -> 최종 after 1줄로 병합
        if (
            prev.event_subtype == "TEXT_UPDATE"
            and cur.event_subtype == "TEXT_UPDATE"
            and prev.el is not None
            and prev.el == cur.el
            and prev.who == cur.who
        ):
            initial_before = str(prev.meta.get("before_text", ""))
            final_after = str(cur.meta.get("after_text", ""))
            label = str(cur.meta.get("label") or prev.meta.get("label") or "메모")
            actor = _format_actor(cur.who, members)
            if initial_before == final_after:
                # 고쳤다가 원래 문구로 되돌린 경우: 순변화 없음 -> 이전 항목까지 제거
                result.pop()
                merged += 2
                continue
            diff_text = (
                f'"{_truncate(initial_before)}" -> "{_truncate(final_after)}"'
                if initial_before
                else f'"{_truncate(final_after)}" 입력'
            )
            result[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CANVAS",
                who=cur.who,
                at=cur.at,
                text=f"{_prefix(cur.seq, cur.at, actor)} {label}(el={cur.el}) 수정: {diff_text}",
                merged_count=prev.merged_count + cur.merged_count,
                el=cur.el,
                event_subtype="TEXT_UPDATE",
                meta={"before_text": initial_before, "after_text": final_after, "label": label},
            )
            merged += 1
            continue

        # 5) 같은 요소의 연속 배경색 시험 변경 (예: yellow -> blue -> green) -> 최초 -> 최종 1줄로 병합
        if (
            prev.event_subtype == "FILL_UPDATE"
            and cur.event_subtype == "FILL_UPDATE"
            and prev.el is not None
            and prev.el == cur.el
            and prev.who == cur.who
        ):
            initial_fill = str(prev.meta.get("before_fill", ""))
            final_fill = str(cur.meta.get("after_fill", ""))
            label = str(cur.meta.get("label") or prev.meta.get("label") or "메모")
            target_text = str(cur.meta.get("target_text") or prev.meta.get("target_text") or "")
            if initial_fill == final_fill:
                result.pop()
                merged += 2
                continue
            actor = _format_actor(cur.who, members)
            subject = f'{label}("{_short_label(target_text)}", el={cur.el})' if target_text else f"{label}(el={cur.el})"
            fill_change = f"{initial_fill} -> {final_fill}" if initial_fill else final_fill
            result[-1] = CompressedEntry(
                seq=cur.seq,
                end_seq=cur.end_seq,
                kind="CANVAS",
                who=cur.who,
                at=cur.at,
                text=f"{_prefix(cur.seq, cur.at, actor)} {subject} 수정: 색상 변경({fill_change})",
                merged_count=prev.merged_count + cur.merged_count,
                el=cur.el,
                event_subtype="FILL_UPDATE",
                meta={
                    "before_fill": initial_fill,
                    "after_fill": final_fill,
                    "label": label,
                    "target_text": target_text,
                },
            )
            merged += 1
            continue

        # 6) 같은 작성자의 연속 웃음/기호 도배만 1줄로 축약 ("네", "ㅇㅇ", "좋아요" 등은 보존)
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
    return ""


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
