import asyncio

import httpx
import pytest
from fastapi import Depends, FastAPI

from app.config import Settings, get_settings
from app.errors import AppError, register_error_handlers
from app.llm import LLMRequest, create_llm_provider
from app.security import require_internal_token


def _protected_app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/internal", dependencies=[Depends(require_internal_token)])
    def internal():
        return {"ok": True}

    return app


def test_internal_token_allows_when_unset(monkeypatch):
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    get_settings.cache_clear()
    app = _protected_app()

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/internal")

    res = asyncio.run(run())
    assert res.status_code == 200
    assert res.json() == {"ok": True}


def test_internal_token_enforces_header_when_configured(monkeypatch):
    monkeypatch.setenv("INTERNAL_API_TOKEN", "secret-token")
    get_settings.cache_clear()
    app = _protected_app()

    async def run(headers: dict[str, str]):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/internal", headers=headers)

    denied = asyncio.run(run({}))
    assert denied.status_code == 401
    assert denied.json()["code"] == "UNAUTHORIZED"

    wrong = asyncio.run(run({"X-Internal-Token": "wrong"}))
    assert wrong.status_code == 401

    allowed = asyncio.run(run({"X-Internal-Token": "secret-token"}))
    assert allowed.status_code == 200
    get_settings.cache_clear()


def test_stub_provider_works_without_api_key_and_unknown_provider_fails_cleanly():
    stub = create_llm_provider(Settings(ai_provider="stub", ai_model="stub-v1"))
    assert stub.name == "stub"

    result = asyncio.run(
        stub.generate(LLMRequest(system_prompt="요약", user_prompt="[#1] 메모 생성\n[#2] 채팅"))
    )
    assert result.model == "stub-v1"
    assert result.parsed is not None
    assert "[stub] [#1] 메모 생성" == result.parsed["summary"]

    with pytest.raises(AppError) as exc_info:
        create_llm_provider(Settings(ai_provider="unknown"))
    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "AI_UNAVAILABLE"


def test_ai_base_url_env_and_provider_resolution(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("AI_BASE_URL", "https://gms.ssafy.io/gmsapi/")
    get_settings.cache_clear()

    settings = get_settings()
    assert settings.ai_base_url == "https://gms.ssafy.io/gmsapi/"
    assert (
        settings.resolved_base_url()
        == "https://gms.ssafy.io/gmsapi/generativelanguage.googleapis.com"
    )

    assert (
        Settings(ai_provider="openai", ai_base_url="https://gms.ssafy.io/gmsapi").resolved_base_url()
        == "https://gms.ssafy.io/gmsapi/api.openai.com/v1"
    )
    assert (
        Settings(
            ai_provider="anthropic", ai_base_url="https://gms.ssafy.io/gmsapi"
        ).resolved_base_url()
        == "https://gms.ssafy.io/gmsapi/api.anthropic.com"
    )
    assert (
        Settings(
            ai_provider="openai",
            ai_base_url="https://gms.ssafy.io/gmsapi/api.openai.com/v1/",
        ).resolved_base_url()
        == "https://gms.ssafy.io/gmsapi/api.openai.com/v1"
    )
    assert (
        Settings(ai_provider="openai", ai_base_url="").resolved_base_url()
        == "https://api.openai.com/v1"
    )
    assert Settings(ai_provider="stub", ai_base_url="https://gms.ssafy.io/gmsapi").resolved_base_url() == ""
    get_settings.cache_clear()
