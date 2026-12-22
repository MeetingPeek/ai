from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.llm.base import LLMResponse
from app.routers import workspace_peek
from main import create_app


def test_workspace_peek_uses_real_card_metadata_and_filters_sources(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            assert "이전 회의" in request.user_prompt
            return LLMResponse(text="", parsed={
                "answer": "이전 회의에서 배포 일정을 정했습니다.",
                "cards": [
                    {"meetingId": 999, "sourceSeqs": [1]},
                    {"meetingId": 10, "sourceSeqs": [999]},
                    {"meetingId": 11, "sourceSeqs": [1, 999, 1]},
                ],
            })

    monkeypatch.setattr(workspace_peek, "create_llm_provider", lambda _: Provider())
    app = create_app()
    app.dependency_overrides[get_settings] = Settings
    response = TestClient(app).post("/internal/ai/workspace-peek", json={
        "question": "이전 회의에서 무엇을 정했어?",
        "meetings": [
            {"meetingId": 10, "meetingTitle": "기획", "createdAt": "2026-12-21T10:00:00+09:00"},
            {"meetingId": 11, "meetingTitle": "배포 준비", "createdAt": "2026-12-22T10:00:00+09:00",
             "members": {"1": "현준"},
             "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"content": "배포는 금요일입니다."}}]},
        ],
    })
    assert response.status_code == 200
    card, = response.json()["cards"]
    assert card["meetingId"] == 11
    assert card["title"] == "배포 준비"
    assert card["participants"] == ["현준"]
    source, = card["sources"]
    assert source["seq"] == 1
    assert "배포는 금요일입니다." in source["label"]


def test_workspace_peek_requires_internal_token_and_skips_no_meetings(monkeypatch):
    def unexpected(settings):
        raise AssertionError("No available meetings")

    monkeypatch.setattr(workspace_peek, "create_llm_provider", unexpected)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(internal_api_token="internal")
    client = TestClient(app)
    path = "/internal/ai/workspace-peek"
    body = {"question": "지난 회의에 누가 참여했어?", "meetings": []}
    assert client.post(path, json=body).status_code == 401
    response = client.post(path, json=body, headers={"X-Internal-Token": "internal"})
    assert response.json() == {"answer": workspace_peek.NO_RESULTS, "cards": []}


def test_card_without_event_uses_only_a_metadata_reply(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(text="", parsed={
                "answer": "근거 없이 결정 내용을 단정한 답변",
                "cards": [{"meetingId": 11, "sourceSeqs": []}],
            })

    monkeypatch.setattr(workspace_peek, "create_llm_provider", lambda _: Provider())
    app = create_app()
    app.dependency_overrides[get_settings] = Settings
    body = TestClient(app).post("/internal/ai/workspace-peek", json={
        "question": "회의 참여자는 누구야?",
        "meetings": [{"meetingId": 11, "meetingTitle": "배포 준비", "createdAt": "2026-12-22T10:00:00+09:00",
                      "members": {"1": "현준"}}],
    }).json()
    assert body["answer"] == "관련 회의를 찾았어요. 카드에서 회의 제목과 기록 참여자를 확인할 수 있어요."
    assert body["cards"][0]["participants"] == ["현준"]
