"""LLM 공급자 추상화 패키지.

[미구현 / 교체 지점]
- 현재는 API 키 없이 동작하는 `StubLLMProvider`만 포함되어 있습니다.
- OpenAI 또는 Gemini 모델이 확정되면 `openai_provider.py` 또는 `gemini_provider.py`를 추가하고
  `create_llm_provider`에 분기 한 줄만 연결하면 됩니다.
"""

from app.llm.base import LLMProvider, LLMRequest, LLMResponse, create_llm_provider
from app.llm.stub import StubLLMProvider

__all__ = [
    "LLMProvider",
    "LLMRequest",
    "LLMResponse",
    "StubLLMProvider",
    "create_llm_provider",
]
