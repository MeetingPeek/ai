from datetime import datetime, timezone

from app.schemas import MeetingEvent, SourceRef
from app.timeline import format_events_for_llm, latest_seq, validate_sources


def _sample_events() -> list[MeetingEvent]:
    return [
        MeetingEvent(
            seq=3,
            type="ELEMENT_UPDATE",
            who=5,
            el=31,
            payload={
                "data": {"x": 50},
                "version": 1,
                "before": {"type": "MEMO", "version": 0, "data": {"x": 10, "text": "가입 화면"}},
            },
            at=datetime(2026, 12, 20, 9, 2, tzinfo=timezone.utc),
        ),
        MeetingEvent(
            seq=1,
            type="ELEMENT_CREATE",
            who=5,
            el=31,
            payload={"type": "NOTE", "version": 0, "data": {"x": 10, "text": "가입 화면"}},
            at=datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc),
        ),
        MeetingEvent(
            seq=2,
            type="CHAT",
            who=8,
            el=None,
            payload={"messageId": 101, "content": "오른쪽으로 옮길까요?"},
            at=datetime(2026, 12, 20, 9, 1, tzinfo=timezone.utc),
        ),
        MeetingEvent(
            seq=4,
            type="ELEMENT_CREATE",
            who=5,
            el=32,
            payload={
                "type": "STROKE",
                "version": 0,
                "data": {"x": 10, "y": 5, "points": [[i, i * 2] for i in range(40)]},
            },
            at=datetime(2026, 12, 20, 9, 3, tzinfo=timezone.utc),
        ),
        MeetingEvent(
            seq=5,
            type="ELEMENT_DELETE",
            who=5,
            el=31,
            payload={"before": {"type": "MEMO", "version": 1, "data": {"x": 50, "text": "가입 화면"}}},
            at=datetime(2026, 12, 20, 9, 4, tzinfo=timezone.utc),
        ),
    ]


def test_format_events_sorts_by_seq_and_compresses_stroke_points():
    events = _sample_events()
    text = format_events_for_llm(events, members={5: "성민", 8: "현준"})
    lines = text.splitlines()

    assert len(lines) == 5
    assert lines[0] == '[#1 09:00 성민] 메모 생성(el=31): "가입 화면" / x=10'
    assert lines[1] == '[#2 09:01 현준] 채팅(msg=101): "오른쪽으로 옮길까요?"'
    assert lines[2] == "[#3 09:02 성민] 메모 수정(el=31): x=50"
    assert lines[3] == "[#4 09:03 성민] 펜 생성(el=32): x=10, y=5 / 좌표 40개"
    assert lines[4] == '[#5 09:04 성민] 메모 삭제(el=31): "가입 화면"'
    assert "[39, 78]" not in text


def test_validate_sources_removes_hallucinations_and_normalizes_message_ids():
    events = _sample_events()
    raw_sources = [
        SourceRef(seq=2, messageId=9999),  # 잘못된 messageId -> 원본 101로 보정
        SourceRef(seq=999, messageId=1),   # 존재하지 않는 seq -> 제거
        SourceRef(seq=2, messageId=101),   # 중복 seq -> 제거
        SourceRef(seq=3, messageId=777),   # 캔버스 이벤트 -> messageId는 None
    ]

    verified = validate_sources(raw_sources, events)

    assert verified == [
        SourceRef(seq=2, messageId=101),
        SourceRef(seq=3, messageId=None),
    ]


def test_latest_seq_handles_empty_and_non_empty():
    assert latest_seq([]) == 0
    assert latest_seq(_sample_events()) == 5


def test_format_events_preserves_future_jsonb_fields_and_unknown_event_types():
    events = [
        MeetingEvent(
            seq=1,
            type="ELEMENT_CREATE",
            who=5,
            el=40,
            payload={
                "type": "IMAGE",
                "version": 0,
                "data": {
                    "x": 10,
                    "y": 20,
                    "title": "와이어프레임",
                    "url": "https://example.com/wire.png",
                    "tags": ["가입", "모바일"],
                    "hugeList": list(range(20)),
                },
            },
        ),
        MeetingEvent(
            seq=2,
            type="ELEMENT_RESTORE",
            who=8,
            el=31,
            payload={"reason": "실수로 삭제함", "restoredVersion": 2},
        ),
    ]

    text = format_events_for_llm(events, members={5: "성민", 8: "현준"})
    lines = text.splitlines()

    assert 'IMAGE 생성(el=40): x=10, y=20 / title="와이어프레임"' in lines[0]
    assert 'url="https://example.com/wire.png"' in lines[0]
    assert 'tags=["가입", "모바일"]' in lines[0]
    assert "hugeList=항목 20개" in lines[0]
    assert 'ELEMENT_RESTORE(el=31): reason="실수로 삭제함" / restoredVersion=2' in lines[1]
