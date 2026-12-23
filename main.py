"""MeetingPeek AI FastAPI 진입점.

실행 명령(`uvicorn main:app`)과 기존 테스트(`from main import app`) 호환을 유지합니다.
"""

from fastapi import FastAPI

from app.errors import register_error_handlers
from app.proofreading import router as proofreading_router
from app.routers.board_plan import router as board_plan_router
from app.routers.catch_up import router as catch_up_router
from app.routers.meeting_ask import router as meeting_ask_router
from app.routers.meeting_summary import router as meeting_summary_router
from app.routers.peek_route import router as peek_route_router
from app.routers.workspace_peek import router as workspace_peek_router


def create_app() -> FastAPI:
    application = FastAPI(title="MeetingPeek AI")
    register_error_handlers(application)
    application.include_router(proofreading_router)
    application.include_router(board_plan_router)
    application.include_router(catch_up_router)
    application.include_router(meeting_ask_router)
    application.include_router(meeting_summary_router)
    application.include_router(peek_route_router)
    application.include_router(workspace_peek_router)

    @application.get("/health")
    def health() -> dict[str, str]:
        """외부 LLM이나 DB를 호출하지 않고 서버 생존 여부만 확인합니다."""
        return {"status": "ok"}

    return application


app = create_app()
