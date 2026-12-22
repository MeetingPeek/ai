from datetime import datetime, timezone

from app.compression import compress_events_for_catch_up
from app.schemas import CanvasSnapshotElement, MeetingEvent


def _ts(minute: int) -> datetime:
    return datetime(2026, 12, 22, 10, minute % 60, tzinfo=timezone.utc)


def test_drops_visual_noise_like_z_order_move_resize_and_font_changes():
    events = [
        MeetingEvent(
            seq=1,
            type="ELEMENT_CREATE",
            who=1,
            el=10,
            payload={"type": "MEMO", "version": 0, "data": {"x": 10, "y": 20, "z": 0, "text": "로그인 방식"}},
            at=_ts(1),
        ),
        MeetingEvent(
            seq=2,
            type="ELEMENT_UPDATE",
            who=1,
            el=10,
            payload={
                "data": {"z": 5},
                "version": 1,
                "before": {"type": "MEMO", "version": 0, "data": {"x": 10, "y": 20, "z": 0, "text": "로그인 방식"}},
            },
            at=_ts(2),
        ),
        MeetingEvent(
            seq=3,
            type="ELEMENT_UPDATE",
            who=2,
            el=10,
            payload={
                "data": {"x": 200, "y": 150, "width": 300, "height": 180, "fontSize": 24, "textAlign": "center"},
                "version": 2,
                "before": {"type": "MEMO", "version": 1, "data": {"x": 10, "y": 20, "z": 5, "text": "로그인 방식"}},
            },
            at=_ts(3),
        ),
    ]

    result = compress_events_for_catch_up(events, members={1: "성민", 2: "현준"})

    assert result.total_events == 3
    assert result.dropped_noise_events == 2
    assert result.compressed_lines == 1
    assert result.lines == ['[#1 10:01 성민] 메모 추가(el=10): "로그인 방식"']


def test_eliminates_ephemeral_empty_shapes_and_promotes_empty_memo_create():
    events = [
        # 빈 사각형 만들었다가 바로 삭제 -> 완전 제거
        MeetingEvent(
            seq=1,
            type="ELEMENT_CREATE",
            who=1,
            el=50,
            payload={"type": "RECT", "version": 0, "data": {"x": 0, "y": 0}},
            at=_ts(1),
        ),
        MeetingEvent(
            seq=2,
            type="ELEMENT_DELETE",
            who=1,
            el=50,
            payload={"before": {"type": "RECT", "version": 0, "data": {"x": 0, "y": 0}}},
            at=_ts(2),
        ),
        # 빈 메모 생성 후 텍스트 입력 + 연달아 다듬기 -> 단일 추가 이벤트로 압축
        MeetingEvent(
            seq=3,
            type="ELEMENT_CREATE",
            who=1,
            el=51,
            payload={"type": "MEMO", "version": 0, "data": {"x": 10, "y": 10, "text": ""}},
            at=_ts(3),
        ),
        MeetingEvent(
            seq=4,
            type="ELEMENT_UPDATE",
            who=1,
            el=51,
            payload={
                "data": {"text": "구글 로그인"},
                "version": 1,
                "before": {"type": "MEMO", "version": 0, "data": {"text": ""}},
            },
            at=_ts(4),
        ),
        MeetingEvent(
            seq=5,
            type="ELEMENT_UPDATE",
            who=1,
            el=51,
            payload={
                "data": {"text": "구글 로그인 + 아이디/비번"},
                "version": 2,
                "before": {"type": "MEMO", "version": 1, "data": {"text": "구글 로그인"}},
            },
            at=_ts(5),
        ),
        # 텍스트가 있던 메모를 삭제 -> 버린 아이디어이므로 유지!
        MeetingEvent(
            seq=6,
            type="ELEMENT_CREATE",
            who=2,
            el=52,
            payload={"type": "MEMO", "version": 0, "data": {"text": "카카오 로그인 추가"}},
            at=_ts(6),
        ),
        MeetingEvent(
            seq=7,
            type="ELEMENT_DELETE",
            who=2,
            el=52,
            payload={"before": {"type": "MEMO", "version": 0, "data": {"text": "카카오 로그인 추가"}}},
            at=_ts(7),
        ),
    ]

    result = compress_events_for_catch_up(events, members={1: "성민", 2: "현준"})

    assert result.dropped_noise_events == 2
    assert result.merged_events == 2
    assert result.lines == [
        '[#5 10:05 성민] 메모 추가(el=51): "구글 로그인 + 아이디/비번"',
        '[#6 10:06 현준] 메모 추가(el=52): "카카오 로그인 추가"',
        '[#7 10:07 현준] 메모 삭제(el=52): "카카오 로그인 추가"',
    ]


def test_resolves_arrow_links_using_event_and_snapshot_labels():
    snapshot = [
        CanvasSnapshotElement(elementId=7, type="MEMO", data={"text": "로그인 화면"}),
    ]
    events = [
        MeetingEvent(
            seq=10,
            type="ELEMENT_CREATE",
            who=1,
            el=12,
            payload={"type": "MEMO", "version": 0, "data": {"text": "친구 목록"}},
            at=_ts(10),
        ),
        MeetingEvent(
            seq=11,
            type="ELEMENT_CREATE",
            who=1,
            el=13,
            payload={
                "type": "ARROW",
                "version": 0,
                "data": {
                    "points": [[0, 0], [80, 20]],
                    "startLink": {"elementId": 7, "x": 1, "y": 0.5},
                    "endLink": {"elementId": 12, "x": 0, "y": 0.5},
                },
            },
            at=_ts(11),
        ),
        MeetingEvent(
            seq=12,
            type="ELEMENT_UPDATE",
            who=2,
            el=13,
            payload={
                "data": {"endLink": None},
                "version": 1,
                "before": {
                    "type": "ARROW",
                    "version": 0,
                    "data": {
                        "startLink": {"elementId": 7, "x": 1, "y": 0.5},
                        "endLink": {"elementId": 12, "x": 0, "y": 0.5},
                    },
                },
            },
            at=_ts(12),
        ),
    ]

    result = compress_events_for_catch_up(events, members={1: "성민", 2: "현준"}, canvas_snapshot=snapshot)

    assert result.lines == [
        '[#10 10:10 성민] 메모 추가(el=12): "친구 목록"',
        '[#11 10:11 성민] 화살표 연결(el=13): "로그인 화면"(el=7) -> "친구 목록"(el=12)',
        '[#12 10:12 현준] 화살표(el=13) 연결 변경: 끝 연결 해제("친구 목록"(el=12))',
    ]


def test_coalesces_stroke_bursts_text_diffs_color_trials_and_preserves_agreement_chat():
    events = [
        MeetingEvent(seq=1, type="CHAT", who=1, payload={"messageId": 1, "content": "이걸로 확정할까요?"}, at=_ts(1)),
        MeetingEvent(seq=2, type="CHAT", who=2, payload={"messageId": 2, "content": "네"}, at=_ts(2)),
        MeetingEvent(seq=3, type="CHAT", who=2, payload={"messageId": 3, "content": "ㅋㅋㅋ"}, at=_ts(2)),
        MeetingEvent(seq=4, type="CHAT", who=2, payload={"messageId": 4, "content": "ㅋㅋㅋㅋ"}, at=_ts(2)),
        # 연속 펜 4획 -> 1줄
        *[
            MeetingEvent(
                seq=5 + i,
                type="ELEMENT_CREATE",
                who=1,
                el=100 + i,
                payload={"type": "STROKE", "version": 0, "data": {"points": [[0, 0], [10, 10]]}},
                at=_ts(3),
            )
            for i in range(4)
        ],
        # 연속 텍스트 수정 (초안 -> 중간 -> 최종) -> 초안 -> 최종 1줄
        MeetingEvent(
            seq=9,
            type="ELEMENT_UPDATE",
            who=1,
            el=20,
            payload={
                "data": {"text": "중간안"},
                "version": 1,
                "before": {"type": "MEMO", "version": 0, "data": {"text": "초안", "fill": "yellow"}},
            },
            at=_ts(4),
        ),
        MeetingEvent(
            seq=10,
            type="ELEMENT_UPDATE",
            who=1,
            el=20,
            payload={
                "data": {"text": "최종안"},
                "version": 2,
                "before": {"type": "MEMO", "version": 1, "data": {"text": "중간안", "fill": "yellow"}},
            },
            at=_ts(5),
        ),
        # 연속 색 변경 시험 (yellow -> blue -> green) -> yellow -> green 1줄
        MeetingEvent(
            seq=11,
            type="ELEMENT_UPDATE",
            who=1,
            el=20,
            payload={
                "data": {"fill": "blue"},
                "version": 3,
                "before": {"type": "MEMO", "version": 2, "data": {"text": "최종안", "fill": "yellow"}},
            },
            at=_ts(6),
        ),
        MeetingEvent(
            seq=12,
            type="ELEMENT_UPDATE",
            who=1,
            el=20,
            payload={
                "data": {"fill": "green"},
                "version": 4,
                "before": {"type": "MEMO", "version": 3, "data": {"text": "최종안", "fill": "blue"}},
            },
            at=_ts(7),
        ),
    ]

    result = compress_events_for_catch_up(events, members={1: "성민", 2: "현준"})

    assert result.lines == [
        '[#1 10:01 성민] 채팅: "이걸로 확정할까요?"',
        '[#2 10:02 현준] 채팅: "네"',
        '[#3 10:02 현준] 채팅: "ㅋㅋㅋ"',
        "[#8 10:03 성민] 보드에 펜 표시 4회",
        '[#10 10:05 성민] 메모(el=20) 수정: "초안" -> "최종안"',
        '[#12 10:07 성민] 메모("최종안", el=20) 수정: 색상 변경(yellow -> green)',
    ]


def test_coalesces_interleaved_strokes_and_non_adjacent_canvas_edits():
    events = [
        # 두 사용자가 교차로 펜 획을 그려도 1줄로 병합
        MeetingEvent(seq=1, type="ELEMENT_CREATE", who=1, el=1, payload={"type": "STROKE", "data": {"points": [[0, 0]]}}, at=_ts(1)),
        MeetingEvent(seq=2, type="ELEMENT_CREATE", who=2, el=2, payload={"type": "STROKE", "data": {"points": [[1, 1]]}}, at=_ts(1)),
        MeetingEvent(seq=3, type="ELEMENT_CREATE", who=1, el=3, payload={"type": "STROKE", "data": {"points": [[2, 2]]}}, at=_ts(1)),
        # 채팅 없이 메모 A와 메모 B를 번갈아 수정해도 각 요소별 순변화 1줄씩만 남김
        MeetingEvent(
            seq=4,
            type="ELEMENT_UPDATE",
            who=1,
            el=10,
            payload={"data": {"text": "A-1"}, "before": {"type": "MEMO", "data": {"text": "A-0"}}},
            at=_ts(2),
        ),
        MeetingEvent(
            seq=5,
            type="ELEMENT_UPDATE",
            who=2,
            el=20,
            payload={"data": {"text": "B-1"}, "before": {"type": "MEMO", "data": {"text": "B-0"}}},
            at=_ts(2),
        ),
        MeetingEvent(
            seq=6,
            type="ELEMENT_UPDATE",
            who=1,
            el=10,
            payload={"data": {"text": "A-최종"}, "before": {"type": "MEMO", "data": {"text": "A-1"}}},
            at=_ts(3),
        ),
        MeetingEvent(
            seq=7,
            type="ELEMENT_UPDATE",
            who=2,
            el=20,
            payload={"data": {"text": "B-최종"}, "before": {"type": "MEMO", "data": {"text": "B-1"}}},
            at=_ts(3),
        ),
    ]

    result = compress_events_for_catch_up(events, members={1: "성민", 2: "현준"})

    assert result.lines == [
        "[#3 10:01 성민 외 1명] 보드에 펜 표시 3회",
        '[#6 10:03 성민] 메모(el=10) 수정: "A-0" -> "A-최종"',
        '[#7 10:03 현준] 메모(el=20) 수정: "B-0" -> "B-최종"',
    ]


def test_high_volume_events_stay_within_budget_and_preserve_key_decisions():
    events: list[MeetingEvent] = []
    seq = 1
    # 초반 핵심 결정
    events.append(
        MeetingEvent(
            seq=seq,
            type="ELEMENT_CREATE",
            who=1,
            el=900,
            payload={"type": "MEMO", "data": {"text": "초반 핵심 결론: 구글 로그인 확정"}},
            at=_ts(1),
        )
    )
    seq += 1

    # 대량 3,000건(시각 노이즈 + 단문 잡담 + 펜 획 혼합)
    for i in range(1000):
        events.append(
            MeetingEvent(
                seq=seq,
                type="ELEMENT_UPDATE",
                who=1,
                el=500,
                payload={"data": {"x": i, "y": i, "z": i}, "before": {"type": "RECT", "data": {"x": i - 1}}},
                at=_ts(5),
            )
        )
        seq += 1
        events.append(
            MeetingEvent(
                seq=seq,
                type="CHAT",
                who=2,
                payload={"messageId": seq, "content": f"짧은 잡담 {i}"},
                at=_ts(10),
            )
        )
        seq += 1
        events.append(
            MeetingEvent(
                seq=seq,
                type="ELEMENT_CREATE",
                who=1,
                el=1000 + i,
                payload={"type": "STROKE", "data": {"points": [[0, 0], [5, 5]]}},
                at=_ts(12),
            )
        )
        seq += 1

    # 후반 핵심 결론
    events.append(
        MeetingEvent(
            seq=seq,
            type="CHAT",
            who=1,
            payload={"messageId": seq, "content": "후반 최종 확정: 12월 23일 시연 영상 제출"},
            at=_ts(50),
        )
    )

    result = compress_events_for_catch_up(events, members={1: "성민", 2: "현준"})

    assert result.total_events == 3002
    assert result.compressed_lines <= 450
    assert len(result.text) <= 32_000
    assert "초반 핵심 결론: 구글 로그인 확정" in result.text
    assert "후반 최종 확정: 12월 23일 시연 영상 제출" in result.text


def test_table_cells_are_retained_as_board_content():
    before = {"type": "TABLE", "version": 0, "data": {"cells": [["안건", "담당"], ["배포", "현준"]]}}
    events = [
        MeetingEvent(seq=1, type="ELEMENT_CREATE", who=1, el=7, payload=before),
        MeetingEvent(seq=2, type="ELEMENT_UPDATE", who=1, el=7,
                     payload={"before": before, "data": {"cells": [["안건", "담당"], ["배포", "성민"]]}}),
        MeetingEvent(seq=3, type="ELEMENT_UPDATE", who=1, el=7,
                     payload={"before": before, "data": {"columnWidths": [120, 240], "rowHeights": [44, 60]}}),
    ]
    timeline = compress_events_for_catch_up(events)
    assert "안건 | 담당" in timeline.text
    assert "배포 | 성민" in timeline.text
    assert "표" in timeline.text
    assert not any(line.startswith("[#3 ") for line in timeline.lines)
