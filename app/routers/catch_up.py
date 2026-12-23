"""캐치업 요약(F-020) 내부 API 라우터."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.config import Settings, get_settings
from app.llm.base import LLMProvider, create_llm_provider
from app.schemas import CatchUpRequest
from app.security import require_internal_token
from app.services.catch_up import stream_catch_up
from app.sse import sse_stream_response

router = APIRouter(
    prefix="/internal/ai",
    tags=["ai"],
    dependencies=[Depends(require_internal_token)],
)


def get_llm_provider(settings: Settings = Depends(get_settings)) -> LLMProvider:
    return create_llm_provider(settings)


@router.post("/catch-up")
async def catch_up(
    request: CatchUpRequest,
    settings: Settings = Depends(get_settings),
    provider: LLMProvider = Depends(get_llm_provider),
) -> StreamingResponse:
    """Spring 백엔드에서 전달받은 회의 이벤트 목록을 캐치업 요약 SSE로 스트리밍합니다."""
    return sse_stream_response(
        stream_catch_up(request, provider, model_name=settings.ai_model),
        timeout_seconds=settings.ai_timeout_seconds,
    )
