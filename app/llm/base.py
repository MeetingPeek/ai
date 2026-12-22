"""모델 비종속 LLM 인터페이스와 팩토리.

[왜 분리했는가]
- OpenAI, Gemini, Claude 중 어떤 모델을 선택하더라도 도메인 코드(캐치업, Q&A, 보드 제안)는
  이 Protocol(`LLMProvider`)에만 의존하도록 격리합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from app.config import Settings
from app.errors import ai_unavailable


@dataclass(frozen=True)
class LLMRequest:
    """모델 호출에 필요한 최소 공통 입력."""

    system_prompt: str
    user_prompt: str
    response_schema: dict[str, Any] | None = None
    temperature: float = 0.2


@dataclass(frozen=True)
class LLMResponse:
    """모델 호출 결과 (원문 텍스트 또는 구조화 JSON)."""

    text: str
    parsed: dict[str, Any] | None = None
    model: str = ""
    usage: dict[str, int] | None = None


class LLMProvider(Protocol):
    """모든 실제/테스트 LLM 클라이언트가 구현해야 하는 최소 인터페이스."""

    @property
    def name(self) -> str: ...

    async def generate(self, request: LLMRequest) -> LLMResponse: ...


def create_llm_provider(settings: Settings) -> LLMProvider:
    """설정의 AI_PROVIDER 값에 따라 적절한 LLMProvider 구현체를 반환합니다."""
    provider = settings.ai_provider.strip().lower()
    if provider == "stub":
        from app.llm.stub import StubLLMProvider

        return StubLLMProvider(model=settings.ai_model)

    if provider in {"openai", "gemini", "anthropic"}:
        if not settings.ai_api_key:
            raise ai_unavailable("AI_API_KEY가 설정되지 않았습니다.")

        from app.llm.providers import AnthropicProvider, GeminiProvider, OpenAIProvider

        base_url = settings.resolved_base_url()
        common_kwargs = {
            "model": settings.ai_model,
            "api_key": settings.ai_api_key,
            "base_url": base_url,
            "timeout_seconds": settings.ai_timeout_seconds,
        }
        if provider == "openai":
            return OpenAIProvider(**common_kwargs)
        if provider == "gemini":
            return GeminiProvider(**common_kwargs)
        return AnthropicProvider(**common_kwargs)

    raise ai_unavailable(
        f"지원하지 않거나 아직 연결되지 않은 AI_PROVIDER입니다: {settings.ai_provider}"
    )
