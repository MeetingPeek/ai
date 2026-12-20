"""MeetingPeek 공통 오류 형식과 FastAPI 예외 핸들러.

Spring 백엔드·Notion 명세와 동일한 JSON 오류 본문을 사용합니다:
    {"code": "AI_UNAVAILABLE", "message": "요약 서비스를 사용할 수 없습니다."}
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class AppError(Exception):
    """HTTP 상태 코드와 공통 오류 코드를 함께 전달하는 애플리케이션 예외."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message

    def to_payload(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


def unauthorized(message: str = "내부 인증이 필요합니다.") -> AppError:
    return AppError(401, "UNAUTHORIZED", message)


def invalid_request(message: str = "요청 값이 올바르지 않습니다.") -> AppError:
    return AppError(400, "INVALID_REQUEST", message)


def ai_timeout(message: str = "AI 응답 시간이 초과되었습니다.") -> AppError:
    return AppError(504, "AI_TIMEOUT", message)


def ai_unavailable(message: str = "AI 서비스를 사용할 수 없습니다.") -> AppError:
    return AppError(503, "AI_UNAVAILABLE", message)


def register_error_handlers(app: FastAPI) -> None:
    """FastAPI 앱에 공통 오류 응답 형식을 등록합니다."""

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID_REQUEST", "message": "요청 형식이 올바르지 않습니다."},
        )
