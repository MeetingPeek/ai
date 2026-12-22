from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.llm.base import LLMResponse
from app.routers import meeting_summary as summary
from main import create_app


def test_empty_summary_skips_model_and_requires_internal_token(monkeypatch):
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(internal_api_token="internal")

    def unexpected_provider(settings):
        raise AssertionError("회의 기록이 없으면 AI를 호출하지 않는다")

    monkeypatch.setattr(summary, "create_llm_provider", unexpected_provider)
    client = TestClient(app)
    path = "/internal/ai/meeting-summary"
    assert client.post(path, json={}).status_code == 401
    result = client.post(path, json={}, headers={"X-Internal-Token": "internal"}).json()
    assert result == {
        "untilSeq": 0, "participants": [], "conclusion": None, "decisions": [], "issues": [], "tasks": [],
    }


def test_summary_drops_missing_sources_and_leaves_unconfirmed_owners_blank(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            assert "화요일" in request.user_prompt
            return LLMResponse(text="", parsed={
                "conclusion": {"summary": "화요일에 검토합니다.", "sourceSeqs": [1, 999, 1]},
                "decisions": [{"summary": "검토가 끝났습니다.", "sourceSeqs": [999]}],
                "issues": [{"summary": "배포 일정은 미정입니다.", "sourceSeqs": [2]}],
                "tasks": [
                    {"summary": "배포 체크리스트 초안", "sourceSeqs": [1], "assigneeId": 1},
                    {"summary": "배포 일정 검토", "sourceSeqs": [2], "assigneeId": 2},
                ],
            })

    monkeypatch.setattr(summary, "create_llm_provider", lambda _: Provider())
    app = create_app()
    app.dependency_overrides[get_settings] = Settings
    result = TestClient(app).post("/internal/ai/meeting-summary", json={
        "members": {"1": "가영", "2": "예진", "3": "미참여"},
        "events": [
            {"seq": 1, "type": "CHAT", "who": 1,
             "payload": {"messageId": 7, "content": "화요일까지 제가 배포 체크리스트 초안을 쓸게요."}},
            {"seq": 2, "type": "CHAT", "who": 2,
             "payload": {"messageId": 8, "content": "배포 일정은 아직 논의가 필요합니다."}},
        ],
    })
    assert result.status_code == 200
    body = result.json()
    assert body["untilSeq"] == 2
    assert body["participants"] == [{"userId": 1, "name": "가영"}, {"userId": 2, "name": "예진"}]
    assert body["conclusion"]["sources"] == [{"seq": 1, "messageId": 7}]
    assert body["decisions"] == []
    assert body["issues"][0]["sources"] == [{"seq": 2, "messageId": 8}]
    assert body["tasks"][0]["assignee"] == {"userId": 1, "name": "가영"}
    assert body["tasks"][1]["assignee"] is None
