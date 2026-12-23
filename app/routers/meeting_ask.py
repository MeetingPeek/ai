"""회의 기록 질문 답변 및 요소 변경 이유 추적 내부 API 라우터."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.llm.base import create_llm_provider
from app.security import require_internal_token
from app.services.meeting_ask import (
    MeetingAskRequest,
    MeetingAskResponse,
    answer_meeting_question,
)

router = APIRouter(
    prefix="/internal/ai",
    tags=["ai"],
    dependencies=[Depends(require_internal_token)],
)


@router.post("/ask", response_model=MeetingAskResponse)
async def ask_meeting(
    request: MeetingAskRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> MeetingAskResponse:
    """회의 기록에서 질문에 답하거나 특정 캔버스 요소의 변경 이유를 근거와 함께 반환합니다."""
    return await answer_meeting_question(
        request,
        lambda: create_llm_provider(settings),
        timeout_seconds=settings.ai_timeout_seconds,
    )
