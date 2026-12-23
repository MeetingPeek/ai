"""대화형 보드 정리 에이전트 내부 API 라우터."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.llm.base import create_llm_provider
from app.security import require_internal_token
from app.services.board_plan import (
    BoardPlanRequest,
    BoardPlanResponse,
    plan_board_update,
)

router = APIRouter(
    prefix="/internal/ai",
    tags=["ai"],
    dependencies=[Depends(require_internal_token)],
)


@router.post("/board-plan", response_model=BoardPlanResponse)
async def board_plan(
    request: BoardPlanRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> BoardPlanResponse:
    """회의 기록과 현재 보드 초안을 바탕으로 다음 보드 정리 행동(생성·수정·승인·취소·되돌리기)을 반환합니다."""
    return await plan_board_update(
        request,
        lambda: create_llm_provider(settings),
        timeout_seconds=settings.ai_timeout_seconds,
    )
