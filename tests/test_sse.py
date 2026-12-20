import asyncio
from collections.abc import AsyncIterator

import httpx
from fastapi import FastAPI

from app.errors import ai_unavailable, register_error_handlers
from app.sse import SseEvent, format_sse_event, sse_stream_response


def test_format_sse_event_uses_notion_spec_layout():
    frame = format_sse_event("item", {"summary": "API 경로 합의", "sources": [{"seq": 81, "messageId": 135}]})
    assert frame == 'event: item\ndata: {"summary":"API 경로 합의","sources":[{"seq":81,"messageId":135}]}\n\n'


def test_sse_stream_emits_items_and_done():
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/stream")
    async def endpoint():
        async def gen() -> AsyncIterator[SseEvent]:
            yield SseEvent("item", {"summary": "메모 이동", "sources": [{"seq": 3, "messageId": None}]})
            yield SseEvent("done", {"untilSeq": 3})

        return sse_stream_response(gen(), timeout_seconds=5.0)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/stream")

    res = asyncio.run(run())
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    assert "event: item\n" in res.text
    assert '"untilSeq":3' in res.text


def test_sse_stream_emits_ai_timeout_error_frame():
    app = FastAPI()

    @app.get("/slow")
    async def slow():
        async def gen() -> AsyncIterator[SseEvent]:
            await asyncio.sleep(0.2)
            yield SseEvent("done", {"untilSeq": 1})

        return sse_stream_response(gen(), timeout_seconds=0.02)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/slow")

    res = asyncio.run(run())
    assert res.status_code == 200
    assert "event: error\n" in res.text
    assert '"code":"AI_TIMEOUT"' in res.text


def test_sse_stream_emits_app_error_and_unexpected_error_frames():
    app = FastAPI()

    @app.get("/app-fail")
    async def app_fail():
        async def gen() -> AsyncIterator[SseEvent]:
            raise ai_unavailable("모델 준비 전")
            yield SseEvent("done", {"untilSeq": 0})

        return sse_stream_response(gen(), timeout_seconds=5.0)

    @app.get("/boom")
    async def boom():
        async def gen() -> AsyncIterator[SseEvent]:
            raise RuntimeError("unexpected")
            yield SseEvent("done", {"untilSeq": 0})

        return sse_stream_response(gen(), timeout_seconds=5.0)

    async def run(path: str):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get(path)

    res_app = asyncio.run(run("/app-fail"))
    assert '"code":"AI_UNAVAILABLE"' in res_app.text
    assert "모델 준비 전" in res_app.text

    res_boom = asyncio.run(run("/boom"))
    assert "event: error\n" in res_boom.text
    assert '"code":"AI_UNAVAILABLE"' in res_boom.text
