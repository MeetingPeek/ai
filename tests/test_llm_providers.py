import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.errors import AppError
from app.llm import (
    AnthropicProvider,
    GeminiProvider,
    LLMRequest,
    OpenAIProvider,
    create_llm_provider,
)


def test_create_llm_provider_supports_all_gms_families_and_requires_api_key():
    for provider_name, expected_cls in [
        ("openai", OpenAIProvider),
        ("gemini", GeminiProvider),
        ("anthropic", AnthropicProvider),
    ]:
        with pytest.raises(AppError) as exc_info:
            create_llm_provider(Settings(ai_provider=provider_name, ai_api_key=""))
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "AI_UNAVAILABLE"

        instance = create_llm_provider(
            Settings(
                ai_provider=provider_name,
                ai_model="test-model",
                ai_api_key="dummy-key",
                ai_base_url="https://gms.ssafy.io/gmsapi",
            )
        )
        assert isinstance(instance, expected_cls)
        assert instance.name == provider_name


@pytest.mark.parametrize("model", ["gpt-5-mini", "gpt-6-luna"])
def test_openai_provider_sends_gms_request_and_parses_json(model):
    captured: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["auth"] = req.headers.get("authorization")
        captured["body"] = json.loads(req.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": model,
                "choices": [
                    {"message": {"content": '{"summary": "회의 결론", "sources": []}'}}
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            },
        )

    provider = OpenAIProvider(
        model=model,
        api_key="test-gms-key",
        base_url="https://gms.ssafy.io/gmsapi/api.openai.com/v1",
        transport=httpx.MockTransport(handler),
    )
    res = asyncio.run(
        provider.generate(
            LLMRequest(
                system_prompt="요약해줘",
                user_prompt="[#1] 채팅",
                response_schema={"type": "object", "properties": {"summary": {"type": "string"}}},
                temperature=0.2,
            )
        )
    )

    assert captured["url"] == "https://gms.ssafy.io/gmsapi/api.openai.com/v1/chat/completions"
    assert captured["auth"] == "Bearer test-gms-key"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["model"] == model
    assert "temperature" not in body
    assert body["response_format"] == {"type": "json_object"}
    assert res.parsed == {"summary": "회의 결론", "sources": []}
    assert res.usage == {"input_tokens": 12, "output_tokens": 8, "total_tokens": 20}


def test_gemini_provider_sends_gms_request_and_strips_code_fence():
    captured: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["key"] = req.headers.get("x-goog-api-key")
        captured["body"] = json.loads(req.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "modelVersion": "gemini-2.5-flash",
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": '```json\n{"summary": "제미나이 요약"}\n```'}]
                        }
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 30,
                    "candidatesTokenCount": 10,
                    "totalTokenCount": 40,
                },
            },
        )

    provider = GeminiProvider(
        model="gemini-2.5-flash",
        api_key="test-gms-key",
        base_url="https://gms.ssafy.io/gmsapi/generativelanguage.googleapis.com",
        transport=httpx.MockTransport(handler),
    )
    res = asyncio.run(
        provider.generate(
            LLMRequest(
                system_prompt="요약해줘",
                user_prompt="[#1] 메모 생성",
                response_schema={"type": "object"},
                temperature=0.3,
            )
        )
    )

    assert (
        captured["url"]
        == "https://gms.ssafy.io/gmsapi/generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    )
    assert captured["key"] == "test-gms-key"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert res.parsed == {"summary": "제미나이 요약"}
    assert res.usage == {"input_tokens": 30, "output_tokens": 10, "total_tokens": 40}


def test_anthropic_provider_sends_gms_request_and_parses_text():
    captured: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["key"] = req.headers.get("x-api-key")
        captured["version"] = req.headers.get("anthropic-version")
        captured["body"] = json.loads(req.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "claude-haiku-5-5",
                "content": [{"type": "text", "text": '{"summary": "클로드 요약"}'}],
                "usage": {"input_tokens": 15, "output_tokens": 9},
            },
        )

    provider = AnthropicProvider(
        model="claude-haiku-5-5",
        api_key="test-gms-key",
        base_url="https://gms.ssafy.io/gmsapi/api.anthropic.com",
        transport=httpx.MockTransport(handler),
    )
    res = asyncio.run(
        provider.generate(
            LLMRequest(
                system_prompt="요약해줘",
                user_prompt="[#1] 도형 이동",
                response_schema={"type": "object"},
            )
        )
    )

    assert captured["url"] == "https://gms.ssafy.io/gmsapi/api.anthropic.com/v1/messages"
    assert captured["key"] == "test-gms-key"
    assert captured["version"] == "2023-06-01"
    assert res.parsed == {"summary": "클로드 요약"}
    assert res.usage == {"input_tokens": 15, "output_tokens": 9, "total_tokens": 24}


def test_provider_maps_timeout_and_http_error_without_leaking_key():
    secret = "super-secret-gms-key"

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    timeout_provider = OpenAIProvider(
        model="gpt-4.1-mini",
        api_key=secret,
        base_url="https://gms.ssafy.io/gmsapi/api.openai.com/v1",
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(AppError) as timeout_exc:
        asyncio.run(timeout_provider.generate(LLMRequest(system_prompt="", user_prompt="hi")))
    assert timeout_exc.value.status_code == 504
    assert timeout_exc.value.code == "AI_TIMEOUT"
    assert secret not in timeout_exc.value.message

    def error_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid api key"})

    error_provider = GeminiProvider(
        model="gemini-2.5-flash",
        api_key=secret,
        base_url="https://gms.ssafy.io/gmsapi/generativelanguage.googleapis.com",
        transport=httpx.MockTransport(error_handler),
    )
    with pytest.raises(AppError) as error_exc:
        asyncio.run(error_provider.generate(LLMRequest(system_prompt="", user_prompt="hi")))
    assert error_exc.value.status_code == 503
    assert error_exc.value.code == "AI_UNAVAILABLE"
    assert secret not in error_exc.value.message
