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


def test_format_events_handles_diamond_label_and_z_order():
    events = [
        MeetingEvent(
            seq=1,
            type="ELEMENT_CREATE",
            who=5,
            el=50,
            payload={
                "type": "DIAMOND",
                "version": 0,
                "data": {"x": 100, "y": 200, "z": 0, "fill": "blue"},
            },
            at=datetime(2026, 12, 20, 9, 10, tzinfo=timezone.utc),
        ),
        MeetingEvent(
            seq=2,
            type="ELEMENT_UPDATE",
            who=8,
            el=50,
            payload={
                "data": {"z": 3},
                "version": 1,
                "before": {"type": "DIAMOND", "version": 0, "data": {"x": 100, "y": 200, "z": 0}},
            },
            at=datetime(2026, 12, 20, 9, 11, tzinfo=timezone.utc),
        ),
        MeetingEvent(
            seq=3,
            type="ELEMENT_DELETE",
            who=5,
            el=50,
            payload={
                "before": {"type": "DIAMOND", "version": 1, "data": {"x": 100, "y": 200, "z": 3}},
            },
            at=datetime(2026, 12, 20, 9, 12, tzinfo=timezone.utc),
        ),
    ]

    text = format_events_for_llm(events, members={5: "성민", 8: "현준"})
    lines = text.splitlines()

    assert lines[0] == "[#1 09:10 성민] 마름모 생성(el=50): x=100, y=200 / 배경=blue / z=0"
    assert lines[1] == "[#2 09:11 현준] 마름모 수정(el=50): z=3"
    assert lines[2] == "[#3 09:12 성민] 마름모 삭제(el=50)"


def test_format_events_summarizes_arrow_links_without_relative_coords():
    events = [
        MeetingEvent(
            seq=1,
            type="ELEMENT_CREATE",
            who=5,
            el=60,
            payload={
                "type": "ARROW",
                "version": 0,
                "data": {
                    "x": 10,
                    "y": 20,
                    "z": 1,
                    "points": [[0, 0], [80, 40]],
                    "startLink": {"elementId": 1, "x": 1, "y": 0.5},
                    "endLink": {"elementId": 2, "x": 0, "y": 0.5},
                },
            },
        ),
        MeetingEvent(
            seq=2,
            type="ELEMENT_CREATE",
            who=5,
            el=61,
            payload={
                "type": "ARROW",
                "version": 0,
                "data": {
                    "x": 30,
                    "y": 40,
                    "points": [[0, 0], [50, 0]],
                    "startLink": {"elementId": 1, "x": 1, "y": 0.5},
                    "endLink": None,
                },
            },
        ),
    ]

    text = format_events_for_llm(events, members={5: "성민"})
    lines = text.splitlines()

    assert lines[0] == "[#1 성민] 화살표 생성(el=60): x=10, y=20 / 좌표 2개 / 시작 연결=el 1 / 끝 연결=el 2 / z=1"
    assert "0.5" not in lines[0]
    assert "elementId" not in lines[0]

    assert lines[1] == "[#2 성민] 화살표 생성(el=61): x=30, y=40 / 좌표 2개 / 시작 연결=el 1"
    assert "연결 해제" not in lines[1]


def test_format_events_marks_null_links_as_disconnected_on_element_update():
    events = [
        MeetingEvent(
            seq=1,
            type="ELEMENT_UPDATE",
            who=5,
            el=60,
            payload={
                "data": {"startLink": None},
                "version": 1,
                "before": {
                    "type": "ARROW",
                    "version": 0,
                    "data": {
                        "startLink": {"elementId": 1, "x": 1, "y": 0.5},
                        "endLink": {"elementId": 2, "x": 0, "y": 0.5},
                    },
                },
            },
        ),
        MeetingEvent(
            seq=2,
            type="ELEMENT_UPDATE",
            who=8,
            el=60,
            payload={
                "data": {
                    "startLink": {"elementId": 3, "x": 0.5, "y": 1},
                    "endLink": None,
                    "points": [[0, 0], [100, 60]],
                },
                "version": 2,
                "before": {
                    "type": "ARROW",
                    "version": 1,
                    "data": {
                        "startLink": None,
                        "endLink": {"elementId": 2, "x": 0, "y": 0.5},
                    },
                },
            },
        ),
    ]

    text = format_events_for_llm(events, members={5: "성민", 8: "현준"})
    lines = text.splitlines()

    assert lines[0] == "[#1 성민] 화살표 수정(el=60): 시작 연결=연결 해제"
    assert lines[1] == "[#2 현준] 화살표 수정(el=60): 좌표 2개 / 시작 연결=el 3 / 끝 연결=연결 해제"
    assert "0.5" not in lines[1]
