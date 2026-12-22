"""환경변수 기반 AI 서버 설정.

[바꿀 수 있는 부분]
- AI_PROVIDER / AI_MODEL / AI_API_KEY / AI_BASE_URL: 실제 LLM 모델 확정 후 값만 교체합니다.
- AI_TIMEOUT_SECONDS: 기능별 응답 목표 시간(예: F-020 첫 응답 목표)에 맞춰 조정합니다.
- INTERNAL_API_TOKEN: 배포 환경에서 Spring 백엔드와 공유하는 내부 호출 토큰을 설정합니다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

DEFAULT_PROVIDER_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com",
    "anthropic": "https://api.anthropic.com",
}

GMS_PROVIDER_PATHS: dict[str, str] = {
    "openai": "/api.openai.com/v1",
    "gemini": "/generativelanguage.googleapis.com",
    "anthropic": "/api.anthropic.com",
}


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive number, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be greater than 0, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    ai_provider: str = "stub"
    ai_model: str = "stub-v1"
    ai_api_key: str = ""
    ai_base_url: str = ""
    ai_timeout_seconds: float = 15.0
    internal_api_token: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            ai_provider=os.getenv("AI_PROVIDER", "stub").strip().lower() or "stub",
            ai_model=os.getenv("AI_MODEL", "stub-v1").strip() or "stub-v1",
            ai_api_key=os.getenv("AI_API_KEY", "").strip(),
            ai_base_url=os.getenv("AI_BASE_URL", "").strip(),
            ai_timeout_seconds=_float_env("AI_TIMEOUT_SECONDS", 15.0),
            internal_api_token=os.getenv("INTERNAL_API_TOKEN", "").strip(),
        )

    def resolved_base_url(self) -> str:
        """현재 AI_PROVIDER에 맞는 최종 Base URL을 반환합니다.

        - AI_BASE_URL에 SSAFY GMS 공통 루트(`https://gms.ssafy.io/gmsapi`)가 들어 있으면
          공급자별 경로(`/api.openai.com/v1` 등)를 자동으로 붙입니다.
        - 공급자별 전체 URL이 이미 들어 있으면 그대로 사용합니다.
        - 비어 있으면 각 공급자의 기본 공식 엔드포인트를 반환합니다.
        """
        provider = self.ai_provider.strip().lower()
        if provider == "stub":
            return ""

        raw = self.ai_base_url.strip().rstrip("/")
        if raw:
            if raw.endswith("/gmsapi") and provider in GMS_PROVIDER_PATHS:
                return f"{raw}{GMS_PROVIDER_PATHS[provider]}"
            return raw

        return DEFAULT_PROVIDER_BASE_URLS.get(provider, "")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """요청마다 환경변수를 다시 파싱하지 않도록 캐시된 Settings를 반환합니다.

    테스트에서 환경변수를 바꾼 뒤에는 `get_settings.cache_clear()`를 호출합니다.
    """
    return Settings.from_env()
