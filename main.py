"""MeetingPeek AI FastAPI 진입점.

실행 명령(`uvicorn main:app`)과 기존 테스트(`from main import app`) 호환을 유지합니다.
도메인 기획이 확정되면 `app/routers/`에 기능별 라우터를 추가해 `app.include_router(...)`로 연결합니다.
"""

from fastapi import FastAPI

from app.errors import register_error_handlers
from app.routers.catch_up import router as catch_up_router


def create_app() -> FastAPI:
    application = FastAPI(title="MeetingPeek AI")
    register_error_handlers(application)
    application.include_router(catch_up_router)

    @application.get("/health")
    def health() -> dict[str, str]:
        """외부 LLM이나 DB를 호출하지 않고 서버 생존 여부만 확인합니다."""
        return {"status": "ok"}

    return application


app = create_app()
