import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.llm.base import LLMResponse
from main import create_app


@pytest.fixture
def client():
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(internal_api_token="test-token")
    with TestClient(app) as test_client:
        yield test_client


def test_proofreads_only_the_supplied_draft(client, monkeypatch):
    original = "회의를 시작 할게요.\n안건을 읽어 주세요."
    corrected = "회의를 시작할게요.\n안건을 읽어 주세요."

    class Provider:
        name = "test"

        async def generate(self, request):
            assert json.loads(request.user_prompt) == {"text": original}
            assert "correctedText" in request.response_schema["required"]
            return LLMResponse(text="", parsed={"correctedText": corrected})

    monkeypatch.setattr("app.proofreading.create_llm_provider", lambda _: Provider())
    response = client.post(
        "/internal/ai/proofread", json={"text": original}, headers={"X-Internal-Token": "test-token"}
    )

    assert response.status_code == 200
    assert response.json() == {"correctedText": corrected}


@pytest.mark.parametrize(("token", "draft", "status", "code"), [
    ("wrong", "안녕하세요", 401, "UNAUTHORIZED"),
    ("test-token", " \n ", 400, "INVALID_REQUEST"),
    ("test-token", "안녕하세요", 503, "AI_UNAVAILABLE"),
])
def test_rejects_bad_requests_or_unconfigured_correction(client, token, draft, status, code):
    response = client.post("/internal/ai/proofread", json={"text": draft}, headers={"X-Internal-Token": token})

    assert response.status_code == status
    assert response.json()["code"] == code


def test_rejects_model_result_that_drops_a_line_break(client, monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(text="", parsed={"correctedText": "첫 줄 둘째 줄"})

    monkeypatch.setattr("app.proofreading.create_llm_provider", lambda _: Provider())
    response = client.post(
        "/internal/ai/proofread",
        json={"text": "첫 줄\n둘째 줄"},
        headers={"X-Internal-Token": "test-token"},
    )

    assert response.status_code == 503
    assert response.json()["code"] == "AI_UNAVAILABLE"
