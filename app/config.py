"""환경변수 기반 AI 서버 설정.

[바꿀 수 있는 부분]
- AI_PROVIDER / AI_MODEL / AI_API_KEY: 실제 LLM 모델 확정 후 값만 교체합니다.
- AI_TIMEOUT_SECONDS: 기능별 응답 목표 시간(예: F-020 첫 응답 목표)에 맞춰 조정합니다.
- INTERNAL_API_TOKEN: 배포 환경에서 Spring 백엔드와 공유하는 내부 호출 토큰을 설정합니다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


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
    ai_timeout_seconds: float = 15.0
    internal_api_token: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            ai_provider=os.getenv("AI_PROVIDER", "stub").strip().lower() or "stub",
            ai_model=os.getenv("AI_MODEL", "stub-v1").strip() or "stub-v1",
            ai_api_key=os.getenv("AI_API_KEY", "").strip(),
            ai_timeout_seconds=_float_env("AI_TIMEOUT_SECONDS", 15.0),
            internal_api_token=os.getenv("INTERNAL_API_TOKEN", "").strip(),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """요청마다 환경변수를 다시 파싱하지 않도록 캐시된 Settings를 반환합니다.

    테스트에서 환경변수를 바꾼 뒤에는 `get_settings.cache_clear()`를 호출합니다.
    """
    return Settings.from_env()
