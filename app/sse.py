"""Notion 명세와 맞추는 SSE(Server-Sent Events) 스트리밍 헬퍼.

지원하는 표준 이벤트 프레임:
- `event: item`  -> 개별 요약/응답 항목
- `event: done`  -> 스트림 정상 완료 (예: {"untilSeq": 90})
- `event: error` -> 스트림 시작 뒤 발생한 오류 (예: {"code": "AI_TIMEOUT", "message": "..."})

`sse_stream_response`로 비동기 제너레이터를 감싸면 타임아웃(`AI_TIMEOUT`)과
예외(`AI_UNAVAILABLE`)를 자동으로 표준 `event: error` 프레임으로 변환합니다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from fastapi.responses import StreamingResponse

from app.errors import AppError


@dataclass(frozen=True)
class SseEvent:
    event: str
    data: dict[str, Any]


def format_sse_event(event: str, data: dict[str, Any]) -> str:
    """단일 SSE 프레임을 UTF-8 문자열로 직렬화합니다."""
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {encoded}\n\n"


def sse_stream_response(
    events: AsyncIterator[SseEvent],
    *,
    timeout_seconds: float,
) -> StreamingResponse:
    """비동기 SseEvent 스트림에 타임아웃과 표준 error 프레임을 적용한 StreamingResponse를 만듭니다."""

    async def stream() -> AsyncIterator[str]:
        try:
            async with asyncio.timeout(timeout_seconds):
                async for item in events:
                    yield format_sse_event(item.event, item.data)
        except TimeoutError:
            yield format_sse_event(
                "error",
                {"code": "AI_TIMEOUT", "message": "요약 응답 시간이 초과되었습니다."},
            )
        except AppError as exc:
            yield format_sse_event("error", exc.to_payload())
        except Exception:
            yield format_sse_event(
                "error",
                {"code": "AI_UNAVAILABLE", "message": "AI 스트리밍 중 오류가 발생했습니다."},
            )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
