from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.llm.base import LLMResponse
from app.routers import peek_route as route_router
from main import create_app


def _make_client(monkeypatch, provider=None, *, token: str = "", timeout: float = 15.0) -> TestClient:
    if provider is not None:
        monkeypatch.setattr(route_router, "create_llm_provider", lambda _: provider)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(
        internal_api_token=token,
        ai_timeout_seconds=timeout,
    )
    return TestClient(app)


def test_peek_route_enforces_token_and_rejects_blank_text(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            raise AssertionError("잘못된 요청에서는 모델을 호출하지 않는다")

    client = _make_client(monkeypatch, provider=Provider(), token="secret")
    assert client.post("/internal/ai/peek-route", json={"text": "테스트"}).status_code == 401
    res = client.post(
        "/internal/ai/peek-route",
        json={"text": "   "},
        headers={"X-Internal-Token": "secret"},
    )
    assert res.status_code == 400
    assert res.json()["code"] == "INVALID_REQUEST"


def test_peek_route_classifies_board_plan_and_falls_back_to_ask_on_unknown(monkeypatch):
    class Provider:
        name = "test"

        def __init__(self, target):
            self._target = target

        async def generate(self, request):
            return LLMResponse(text="", parsed={"target": self._target})

    client = _make_client(monkeypatch, provider=Provider("board-plan"))
    res = client.post(
        "/internal/ai/peek-route",
        json={
            "text": "30초 회의록 내용을 캔버스에다가 이해 잘 되게 보여줄 수 있어?",
            "hasDrafts": False,
            "hasRecentCommit": False,
            "view": "ask",
        },
    )
    assert res.status_code == 200
    assert res.json() == {"target": "board-plan"}

    fallback_client = _make_client(monkeypatch, provider=Provider("invalid-target"))
    res2 = fallback_client.post("/internal/ai/peek-route", json={"text": "아무 말"})
    assert res2.status_code == 200
    assert res2.json() == {"target": "ask"}


def test_peek_route_timeout_returns_504(monkeypatch):
    class SlowProvider:
        name = "test"

        async def generate(self, request):
            await asyncio.sleep(1.0)
            return LLMResponse(text="", parsed={})

    client = _make_client(monkeypatch, provider=SlowProvider(), timeout=0.02)
    res = client.post("/internal/ai/peek-route", json={"text": "캔버스에 깔아줄래?"})
    assert res.status_code == 504
    assert res.json()["code"] == "AI_TIMEOUT"
