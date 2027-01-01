from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.llm.base import LLMResponse
from app.routers import meeting_ask as ask_router
from app.services.meeting_ask import (
    ELEMENT_NOT_FOUND_MESSAGE,
    EMPTY_MESSAGE,
    HISTORY_ONLY_MESSAGE,
    NOT_FOUND_MESSAGE,
    MeetingAskRequest,
    build_ask_evidence,
    build_element_context_evidence,
)
from main import create_app


def _make_client(monkeypatch, provider=None, *, token: str = "") -> TestClient:
    if provider is not None:
        monkeypatch.setattr(ask_router, "create_llm_provider", lambda _: provider)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(internal_api_token=token)
    return TestClient(app)


def test_empty_events_skips_model_and_enforces_internal_token(monkeypatch):
    def unexpected(_):
        raise AssertionError("빈 회의에서는 AI 모델을 호출하지 않는다")

    client = _make_client(monkeypatch, provider=None, token="secret")
    monkeypatch.setattr(ask_router, "create_llm_provider", unexpected)

    assert client.post("/internal/ai/ask", json={"question": "로그인은?"}).status_code == 401
    res = client.post(
        "/internal/ai/ask",
        json={"question": "로그인은?", "events": []},
        headers={"X-Internal-Token": "secret"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "EMPTY"
    assert body["answer"] == EMPTY_MESSAGE
    assert body["untilSeq"] == 0
    assert body["sources"] == []


def test_blank_question_without_element_id_returns_400(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            raise AssertionError("잘못된 요청에서 모델을 호출하지 않는다")

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post("/internal/ai/ask", json={"question": "   ", "events": []})
    assert res.status_code == 400
    assert res.json()["code"] == "INVALID_REQUEST"


def test_general_question_returns_grounded_answer_and_drops_hallucinated_seq(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            assert "카카오 로그인은 왜 빠졌어?" in request.user_prompt
            return LLMResponse(
                text="",
                parsed={
                    "found": True,
                    "answer": "일정이 빠듯해서 이번에는 구글 로그인만 쓰기로 했어요.",
                    "sourceSeqs": [4, 999, 5, 4],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "meetingId": 1,
            "meetingTitle": "첫 진입 플로우 설계",
            "question": "카카오 로그인은 왜 빠졌어?",
            "members": {"1": "박지호", "2": "이서윤"},
            "events": [
                {
                    "seq": 4,
                    "type": "CHAT",
                    "who": 1,
                    "payload": {"messageId": 101, "content": "일정이 빠듯해서 카카오 로그인은 이번에 빼죠."},
                    "at": "2026-12-23T05:21:00Z",
                },
                {
                    "seq": 5,
                    "type": "ELEMENT_DELETE",
                    "who": 2,
                    "el": 11,
                    "payload": {"before": {"type": "MEMO", "data": {"text": "카카오 로그인"}}},
                    "at": "2026-12-23T05:22:00Z",
                },
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ANSWERED"
    assert body["untilSeq"] == 5
    assert "구글 로그인" in body["answer"]
    assert [src["seq"] for src in body["sources"]] == [4, 5]
    assert body["sources"][0]["messageId"] == 101
    assert body["sources"][0]["kind"] == "CHAT"
    assert body["sources"][0]["actor"] == "박지호"
    assert "박지호:" in body["sources"][0]["label"]
    assert body["sources"][1]["messageId"] is None
    assert body["sources"][1]["kind"] == "CANVAS"
    assert "메모 삭제" in body["sources"][1]["label"]


def test_ungrounded_question_returns_not_found(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={"found": True, "answer": "김치찌개로 정했어요.", "sourceSeqs": [777]},
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "question": "점심 메뉴는 뭐로 정했어?",
            "members": {"1": "박지호"},
            "events": [
                {"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 10, "content": "구글 로그인만 넣어요."}}
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "NOT_FOUND"
    assert body["answer"] == NOT_FOUND_MESSAGE
    assert body["sources"] == []


def test_element_why_with_chat_reason_returns_answered(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            assert '"targetElementId": 31' in request.user_prompt
            return LLMResponse(
                text="",
                parsed={
                    "reasonFound": True,
                    "answer": "친구가 없는 사용자도 첫 화면에서 바로 추가할 수 있게 하려고 만들었어요.",
                    "reasonSeqs": [2],
                    "historySeqs": [1, 3],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "elementId": 31,
            "members": {"1": "이서윤", "2": "최민준"},
            "events": [
                {"seq": 1, "type": "ELEMENT_CREATE", "who": 1, "el": 31, "payload": {"type": "MEMO", "data": {"text": "친구 추가"}}},
                {"seq": 2, "type": "CHAT", "who": 2, "payload": {"messageId": 50, "content": "친구가 없는 사람도 첫 화면에서 바로 추가할 수 있게 메모 하나 두죠."}},
                {"seq": 3, "type": "ELEMENT_UPDATE", "who": 1, "el": 31, "payload": {"before": {"type": "MEMO", "data": {"text": "친구 추가"}}, "data": {"text": "첫 화면 친구 추가 버튼"}}},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ANSWERED"
    assert [src["seq"] for src in body["sources"]] == [1, 2, 3]
    assert body["sources"][1]["messageId"] == 50


def test_element_why_follows_restored_source_until_restore_point(monkeypatch):
    prompts = []

    class Provider:
        name = "test"

        async def generate(self, request):
            prompts.append(json.loads(request.user_prompt))
            return LLMResponse(
                text="",
                parsed={
                    "reasonFound": True,
                    "answer": "방문 고객이 기다리지 않게 하려고 만들었어요.",
                    "reasonSeqs": [2],
                    "historySeqs": [1, 5],
                },
            )

    memo = {"type": "MEMO", "data": {"text": "픽업 알림"}}
    events = [
        {"seq": 1, "type": "ELEMENT_CREATE", "who": 1, "el": 31, "payload": memo},
        {"seq": 2, "type": "CHAT", "who": 2, "payload": {"messageId": 50, "content": "방문 고객이 기다리지 않게 하죠."}},
        {"seq": 3, "type": "ELEMENT_CREATE", "who": 1, "el": 40, "payload": {"type": "ARROW", "data": {"startLink": {"elementId": 31, "x": 1, "y": 0.5}}}},
        {"seq": 4, "type": "ELEMENT_UPDATE", "who": 1, "el": 31, "payload": {"before": memo, "data": {"fill": "blue"}}},
        {"seq": 5, "type": "ELEMENT_CREATE", "who": 1, "el": 32, "payload": {**memo, "restoredFrom": {"elementId": 31, "seq": 4}}},
        {"seq": 6, "type": "ELEMENT_UPDATE", "who": 1, "el": 31, "payload": {"before": memo, "data": {"text": "원본만 바뀜"}}},
        {"seq": 7, "type": "ELEMENT_CREATE", "who": 1, "el": 33, "payload": {**memo, "restoredFrom": {"elementId": 32, "seq": 5}}},
    ]
    client = _make_client(monkeypatch, provider=Provider())
    res = client.post("/internal/ai/ask", json={"elementId": 33, "members": {"1": "이서윤", "2": "최민준"}, "events": events})

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ANSWERED"
    assert [src["seq"] for src in body["sources"]] == [1, 2, 5]
    assert "메모 복원" in body["sources"][2]["label"]
    # 여러 번 되살려도 처음까지 잇고, 가져온 뒤 원본에 생긴 변경은 넣지 않는다.
    assert [row["seq"] for row in prompts[0]["targetElementHistory"]] == [1, 4, 5, 7]
    assert 3 in {row["seq"] for row in prompts[0]["contextEvidence"]}

    # 원본에게 물으면 원본의 이력만 쓴다.
    client.post("/internal/ai/ask", json={"elementId": 31, "events": events})
    assert [row["seq"] for row in prompts[1]["targetElementHistory"]] == [1, 4, 6]


def test_element_why_ignores_malformed_restore_source(monkeypatch):
    client = _make_client(monkeypatch)
    for source in ("31", {"elementId": "31", "seq": 1}, {"elementId": 31}, {"elementId": 32, "seq": 2}, {"elementId": 31, "seq": 9}):
        res = client.post(
            "/internal/ai/ask",
            json={
                "elementId": 32,
                "events": [
                    {"seq": 1, "type": "ELEMENT_CREATE", "who": 1, "el": 31, "payload": {"type": "MEMO", "data": {}}},
                    {"seq": 2, "type": "ELEMENT_CREATE", "who": 1, "el": 32, "payload": {"type": "MEMO", "data": {}, "restoredFrom": source}},
                ],
            },
        )
        assert res.status_code == 200
        assert [src["seq"] for src in res.json()["sources"]] == [2]


def test_element_why_without_chat_reason_falls_back_to_history_only(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            # 모델이 채팅 근거 없이 reasonFound=True를 억지로 주장해도 HISTORY_ONLY로 폴백해야 한다.
            return LLMResponse(
                text="",
                parsed={
                    "reasonFound": True,
                    "answer": "디자인 통일을 위해 옮겼을 거예요.",
                    "reasonSeqs": [1],
                    "historySeqs": [1, 2],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "elementId": 42,
            "members": {"1": "이서윤"},
            "events": [
                {"seq": 1, "type": "ELEMENT_CREATE", "who": 1, "el": 42, "payload": {"type": "RECT", "data": {"x": 10, "y": 20}}},
                {"seq": 2, "type": "ELEMENT_UPDATE", "who": 1, "el": 42, "payload": {"before": {"type": "RECT", "data": {"x": 10, "y": 20}}, "data": {"x": 150, "y": 80}}},
                {"seq": 3, "type": "CHAT", "who": 1, "payload": {"messageId": 70, "content": "잠깐 쉬었다 하죠."}},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "HISTORY_ONLY"
    assert body["answer"] == HISTORY_ONLY_MESSAGE
    # 압축기가 드롭하는 빈 도형 생성과 위치 이동도 대상 요소 이력에는 살아 있어야 한다.
    assert [src["seq"] for src in body["sources"]] == [1, 2]
    assert "이동" in body["sources"][1]["label"]


def test_element_why_skips_llm_when_no_chat_exists(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            raise AssertionError("채팅이 전혀 없으면 이유를 추측하려고 LLM을 호출하지 않는다")

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "elementId": 7,
            "members": {"1": "이서윤"},
            "events": [
                {"seq": 1, "type": "ELEMENT_CREATE", "who": 1, "el": 7, "payload": {"type": "MEMO", "data": {"text": "초안"}}},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "HISTORY_ONLY"
    assert [src["seq"] for src in body["sources"]] == [1]


def test_element_why_unknown_element_skips_llm(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            raise AssertionError("없는 요소 ID에서는 LLM을 호출하지 않는다")

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "elementId": 999,
            "events": [
                {"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "안녕하세요"}},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "NOT_FOUND"
    assert body["answer"] == ELEMENT_NOT_FOUND_MESSAGE
    assert body["sources"] == []


def test_timeout_returns_504(monkeypatch):
    class SlowProvider:
        name = "test"

        async def generate(self, request):
            await asyncio.sleep(1.0)
            return LLMResponse(text="", parsed={})

    monkeypatch.setattr(ask_router, "create_llm_provider", lambda _: SlowProvider())
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(ai_timeout_seconds=0.02)
    client = TestClient(app)

    res = client.post(
        "/internal/ai/ask",
        json={
            "question": "뭐가 정해졌어?",
            "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "확정했어요."}}],
        },
    )
    assert res.status_code == 504
    assert res.json()["code"] == "AI_TIMEOUT"


def test_long_meeting_preserves_early_keyword_match_and_element_context():
    events = [
        {"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "초반 논의: 오로라 정책은 금요일 배포 전까지 동결합니다."}},
        {"seq": 2, "type": "ELEMENT_CREATE", "who": 1, "el": 55, "payload": {"type": "MEMO", "data": {"text": "오로라 정책 동결"}}},
    ]
    for seq in range(3, 420):
        events.append(
            {
                "seq": seq,
                "type": "CHAT",
                "who": 2,
                "payload": {"messageId": seq, "content": f"일반 잡담 메시지 {seq} " + ("테스트 " * 18)},
            }
        )

    req = MeetingAskRequest.model_validate({"question": "오로라 정책은 어떻게 됐어?", "members": {"1": "서윤", "2": "지호"}, "events": events})
    ordered = sorted(req.events, key=lambda e: e.seq)
    by_seq = {e.seq: e for e in ordered}

    ask_evidence, ask_limited = build_ask_evidence(req, req.question, ordered, by_seq)
    assert ask_limited
    ask_seqs = {row["seq"] for row in ask_evidence}
    assert 1 in ask_seqs
    assert 2 in ask_seqs

    element_events = [e for e in ordered if e.el == 55]
    why_evidence, why_limited = build_element_context_evidence(
        request=req,
        element_id=55,
        element_events=element_events,
        snapshot_item=None,
        ordered=ordered,
        by_seq=by_seq,
    )
    assert why_limited
    why_seqs = {row["seq"] for row in why_evidence}
    assert 1 in why_seqs
    assert 2 in why_seqs


@pytest.mark.parametrize(("question", "expected_seqs"), [
    ("공유 링크 만료 시간은?", {1, 2, 51}),
    ("환승 경로에는 텍스트 표시가 왜 필요해?", {3}),
])
def test_long_meeting_keeps_specific_matches_and_nearby_reason(question, expected_seqs):
    messages = {
        1: "공유 링크 만료 시간은 12시간으로 시작하죠.",
        2: "야간 근무자가 퇴근하기 전에 접근할 수 있게요.",
        3: "색만 보고는 갈아타는 길을 알기 어려워서 글자를 붙였어요.",
        51: "공유 링크 만료 시간은 외부 검토 일정에 맞춰 48시간으로 변경해요.",
    }
    filler = "화면 점검에서는 링크를 열고 표시 위치를 봤어요. " + "화면 캡처를 팀에 남겼어요. " * 8
    request = MeetingAskRequest.model_validate({
        "question": question,
        "events": [
            {"seq": seq, "type": "CHAT", "payload": {
                "messageId": seq,
                "content": messages.get(seq, f"{seq}번째 {filler}"),
            }}
            for seq in range(1, 321)
        ],
    })
    rows, limited = build_ask_evidence(request, question, request.events, {e.seq: e for e in request.events})
    seqs = [row["seq"] for row in rows]

    assert limited
    assert expected_seqs.issubset(seqs)
    assert seqs == sorted(seqs)


def test_deleted_ideas_query_verifies_deleted_items_and_blocks_non_delete_hallucination(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "found": True,
                    "answer": "일정 때문에 카카오 로그인 메모를 지웠어요.",
                    "sourceSeqs": [1, 2],
                    "deletedItems": [
                        {"seq": 2, "reason": "일정이 빠듯해서 이번 발표에서는 빼기로 했어요."},
                        {"seq": 1, "reason": "채팅 순번은 삭제 이벤트가 아니므로 걸러져야 한다"},
                        {"seq": 3, "reason": "펜 획 삭제는 복구 대상이 아니므로 걸러져야 한다"},
                        {"seq": 999, "reason": "없는 순번"},
                    ],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "question": "로그인 관련해서 버린 거 찾아줘",
            "members": {"1": "박지호", "2": "이서윤"},
            "events": [
                {"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 10, "content": "일정이 빠듯해서 카카오 로그인은 이번에 빼죠."}},
                {"seq": 2, "type": "ELEMENT_DELETE", "who": 2, "el": 44, "payload": {"before": {"type": "MEMO", "data": {"text": "카카오 로그인"}}}},
                {"seq": 3, "type": "ELEMENT_DELETE", "who": 2, "el": 45, "payload": {"before": {"type": "STROKE", "data": {"points": [[0, 0], [10, 10]]}}}},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ANSWERED"
    assert body["deletedItems"] == [
        {"seq": 2, "elementId": 44, "reason": "일정이 빠듯해서 이번 발표에서는 빼기로 했어요."}
    ]


def test_deleted_ideas_strips_reason_when_meeting_has_no_chat(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "found": True,
                    "answer": "카카오 로그인 메모가 삭제됐어요.",
                    "sourceSeqs": [1],
                    "deletedItems": [{"seq": 1, "reason": "추측으로 만든 이유"}],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/ask",
        json={
            "question": "카카오 관련 지운 메모 찾아줘",
            "members": {"2": "이서윤"},
            "events": [
                {"seq": 1, "type": "ELEMENT_DELETE", "who": 2, "el": 44, "payload": {"before": {"type": "MEMO", "data": {"text": "카카오 로그인"}}}},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ANSWERED"
    assert body["deletedItems"] == [{"seq": 1, "elementId": 44, "reason": ""}]

