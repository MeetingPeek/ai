"""SSAFY GMS 및 공식 엔드포인트 호환 HTTP 기반 LLM 공급자 구현체.

`httpx.AsyncClient` 하나로 OpenAI, Google Gemini, Anthropic Claude 3개 계열을 모두 지원합니다.
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.errors import ai_timeout, ai_unavailable
from app.llm.base import LLMRequest, LLMResponse

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)
_FIXED_TEMPERATURE_PREFIXES = ("gpt-5", "gpt-6-luna", "o1", "o3", "o4")


def _build_system_prompt(system_prompt: str, response_schema: dict[str, Any] | None) -> str:
    if not response_schema:
        return system_prompt
    schema_text = json.dumps(response_schema, ensure_ascii=False)
    instruction = (
        "반드시 아래 JSON 스키마에 맞는 유효한 JSON 객체만 출력하세요. "
        f"설명 문장이나 코드 블록 없이 JSON만 반환하세요.\n스키마: {schema_text}"
    )
    return f"{system_prompt}\n\n{instruction}" if system_prompt else instruction


def _parse_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped:
        return None
    match = _JSON_FENCE_RE.match(stripped)
    candidate = match.group(1).strip() if match else stripped
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def _post_json(
    *,
    provider_name: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        ) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
    except httpx.TimeoutException as exc:
        raise ai_timeout(f"{provider_name} 응답 시간이 초과되었습니다.") from exc
    except httpx.HTTPStatusError as exc:
        raise ai_unavailable(
            f"{provider_name} 호출이 실패했습니다 (HTTP {exc.response.status_code})."
        ) from exc
    except httpx.RequestError as exc:
        raise ai_unavailable(f"{provider_name} 서버에 연결할 수 없습니다.") from exc
    except ValueError as exc:
        raise ai_unavailable(f"{provider_name} 응답 JSON을 해석할 수 없습니다.") from exc

    if not isinstance(data, dict):
        raise ai_unavailable(f"{provider_name} 응답 형식이 올바르지 않습니다.")
    return data


class OpenAIProvider:
    """OpenAI Chat Completions API 호환 공급자 (SSAFY GMS 포함)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def name(self) -> str:
        return "openai"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        system_prompt = _build_system_prompt(request.system_prompt, request.response_schema)
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": request.user_prompt})

        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
        }
        if not self._model.lower().startswith(_FIXED_TEMPERATURE_PREFIXES):
            payload["temperature"] = request.temperature
        if request.response_schema:
            payload["response_format"] = {"type": "json_object"}

        data = await _post_json(
            provider_name=self.name,
            url=f"{self._base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            payload=payload,
            timeout_seconds=self._timeout_seconds,
            transport=self._transport,
        )

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ai_unavailable("openai 응답에 choices가 비어 있습니다.")

        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            text = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        elif isinstance(content, str):
            text = content
        else:
            raise ai_unavailable("openai 응답 본문이 비어 있습니다.")

        raw_usage = data.get("usage")
        usage = None
        if isinstance(raw_usage, dict):
            usage = {
                "input_tokens": int(raw_usage.get("prompt_tokens", 0)),
                "output_tokens": int(raw_usage.get("completion_tokens", 0)),
                "total_tokens": int(raw_usage.get("total_tokens", 0)),
            }

        return LLMResponse(
            text=text,
            parsed=_parse_json_object(text) if request.response_schema else None,
            model=str(data.get("model") or self._model),
            usage=usage,
        )


class GeminiProvider:
    """Google Gemini GenerateContent API 호환 공급자 (SSAFY GMS 포함)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def name(self) -> str:
        return "gemini"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        system_prompt = _build_system_prompt(request.system_prompt, request.response_schema)
        generation_config: dict[str, Any] = {"temperature": request.temperature}
        if request.response_schema:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": request.user_prompt}]}],
            "generationConfig": generation_config,
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        data = await _post_json(
            provider_name=self.name,
            url=f"{self._base_url}/v1beta/models/{self._model}:generateContent",
            headers={
                "x-goog-api-key": self._api_key,
                "Content-Type": "application/json",
            },
            payload=payload,
            timeout_seconds=self._timeout_seconds,
            transport=self._transport,
        )

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ai_unavailable("gemini 응답에 candidates가 비어 있습니다.")

        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            raise ai_unavailable("gemini 응답 본문이 비어 있습니다.")

        text = "".join(
            part.get("text", "")
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
        if not text:
            raise ai_unavailable("gemini 응답 텍스트가 비어 있습니다.")

        raw_usage = data.get("usageMetadata")
        usage = None
        if isinstance(raw_usage, dict):
            input_tokens = int(raw_usage.get("promptTokenCount", 0))
            output_tokens = int(raw_usage.get("candidatesTokenCount", 0))
            total_tokens = int(raw_usage.get("totalTokenCount", input_tokens + output_tokens))
            usage = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total_tokens,
            }

        return LLMResponse(
            text=text,
            parsed=_parse_json_object(text) if request.response_schema else None,
            model=str(data.get("modelVersion") or self._model),
            usage=usage,
        )


class AnthropicProvider:
    """Anthropic Messages API 호환 공급자 (SSAFY GMS 포함)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str,
        timeout_seconds: float = 15.0,
        max_tokens: int = 4096,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_tokens = max_tokens
        self._transport = transport

    @property
    def name(self) -> str:
        return "anthropic"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        system_prompt = _build_system_prompt(request.system_prompt, request.response_schema)
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "temperature": request.temperature,
            "messages": [{"role": "user", "content": request.user_prompt}],
        }
        if system_prompt:
            payload["system"] = system_prompt

        data = await _post_json(
            provider_name=self.name,
            url=f"{self._base_url}/v1/messages",
            headers={
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            payload=payload,
            timeout_seconds=self._timeout_seconds,
            transport=self._transport,
        )

        blocks = data.get("content")
        if not isinstance(blocks, list) or not blocks:
            raise ai_unavailable("anthropic 응답 본문이 비어 있습니다.")

        text = "".join(
            block.get("text", "")
            for block in blocks
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
        if not text:
            raise ai_unavailable("anthropic 응답 텍스트가 비어 있습니다.")

        raw_usage = data.get("usage")
        usage = None
        if isinstance(raw_usage, dict):
            input_tokens = int(raw_usage.get("input_tokens", 0))
            output_tokens = int(raw_usage.get("output_tokens", 0))
            usage = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            }

        return LLMResponse(
            text=text,
            parsed=_parse_json_object(text) if request.response_schema else None,
            model=str(data.get("model") or self._model),
            usage=usage,
        )
