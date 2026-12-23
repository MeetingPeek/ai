from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.llm.base import LLMResponse
from app.routers import board_plan as plan_router
from app.services.board_plan import (
    EMPTY_MEETING_REPLY,
    NO_DRAFT_TO_APPROVE_REPLY,
    NO_RECENT_COMMIT_REPLY,
)
from main import create_app


def _make_client(monkeypatch, provider=None, *, token: str = "") -> TestClient:
    if provider is not None:
        monkeypatch.setattr(plan_router, "create_llm_provider", lambda _: provider)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(internal_api_token=token)
    return TestClient(app)


def test_empty_meeting_without_drafts_skips_llm_and_enforces_token(monkeypatch):
    def unexpected(_):
        raise AssertionError("기록과 초안이 모두 없으면 AI를 호출하지 않는다")

    client = _make_client(monkeypatch, token="secret")
    monkeypatch.setattr(plan_router, "create_llm_provider", unexpected)

    assert client.post("/internal/ai/board-plan", json={}).status_code == 401
    res = client.post(
        "/internal/ai/board-plan",
        json={"instruction": "보드에 정리해줘", "events": []},
        headers={"X-Internal-Token": "secret"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["action"] == "CLARIFY"
    assert body["reply"] == EMPTY_MEETING_REPLY
    assert body["drafts"] == []


def test_update_draft_validates_memo_table_arrows_placement_and_sources(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "action": "UPDATE_DRAFT",
                    "reply": "정해진 것 메모와 할 일 표를 화살표로 연결해 띄웠어요.",
                    "layout": "horizontal",
                    "placement": {
                        "mode": "relative_to_element",
                        "targetElementId": 101,
                        "side": "right",
                    },
                    "drafts": [
                        {
                            "draftId": "d1",
                            "type": "memo",
                            "title": "정해진 것",
                            "text": "정해진 것\n· 구글 로그인 확정",
                            "fill": "green",
                        },
                        {
                            "draftId": "d2",
                            "type": "table",
                            "title": "할 일",
                            "text": "",
                            "fill": "white",
                            "cells": [["항목", "담당자"], ["로그인 구현"]],  # uneven row padded
                        },
                    ],
                    "arrows": [
                        {"fromDraftId": "d1", "toDraftId": "d2"},
                        {"fromDraftId": "d1", "toDraftId": "ghost"},  # invalid target dropped
                        {"fromDraftId": "d1", "toDraftId": "d1"},  # self-loop dropped
                    ],
                    "sourceSeqs": [1, 999],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/board-plan",
        json={
            "meetingTitle": "로그인 설계",
            "instruction": "구글 로그인 메모 오른쪽에 결정이랑 할 일 표 이어서 띄워줘",
            "members": {"1": "성민"},
            "canvasSnapshot": [{"elementId": 101, "type": "MEMO", "data": {"text": "구글 로그인"}}],
            "events": [
                {"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 10, "content": "구글 로그인으로 확정하고 제가 구현할게요."}},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["action"] == "UPDATE_DRAFT"
    assert body["placement"]["mode"] == "relative_to_element"
    assert body["placement"]["targetElementId"] == 101
    assert len(body["drafts"]) == 2
    assert body["drafts"][0]["fill"] == "green"
    assert body["drafts"][1]["type"] == "table"
    assert body["drafts"][1]["cells"] == [["항목", "담당자"], ["로그인 구현", ""]]
    assert body["arrows"] == [{"fromDraftId": "d1", "toDraftId": "d2"}]
    assert [s["seq"] for s in body["sources"]] == [1]


def test_relative_placement_falls_back_to_empty_when_element_not_in_snapshot(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "action": "UPDATE_DRAFT",
                    "reply": "초안을 만들었어요.",
                    "layout": "vertical",
                    "placement": {"mode": "relative_to_element", "targetElementId": 9999, "side": "bottom"},
                    "drafts": [{"draftId": "d1", "type": "memo", "title": "요약", "text": "요약\n· 항목", "fill": "yellow"}],
                    "arrows": [],
                    "sourceSeqs": [1],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/board-plan",
        json={
            "instruction": "정리해줘",
            "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "확정해요."}}],
        },
    )
    body = res.json()
    assert body["placement"]["mode"] == "empty"
    assert body["placement"]["targetElementId"] is None


def test_approve_keeps_current_drafts_or_applies_one_shot_edit(monkeypatch):
    class KeepProvider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "action": "APPROVE",
                    "reply": "그대로 보드에 넣을게요.",
                    "layout": "horizontal",
                    "placement": {"mode": "keep"},
                    "drafts": [],
                    "arrows": [],
                    "sourceSeqs": [],
                },
            )

    existing = [
        {"draftId": "d1", "type": "memo", "title": "정해진 것", "text": "정해진 것\n· 구글", "fill": "green"},
        {"draftId": "d2", "type": "memo", "title": "논의 중", "text": "논의 중\n· 만료", "fill": "pink"},
    ]
    client = _make_client(monkeypatch, provider=KeepProvider())
    res = client.post(
        "/internal/ai/board-plan",
        json={
            "instruction": "응 그대로 넣어줘",
            "currentDrafts": existing,
            "currentArrows": [{"fromDraftId": "d1", "toDraftId": "d2"}],
            "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "확정"}}],
        },
    )
    body = res.json()
    assert body["action"] == "APPROVE"
    assert [d["draftId"] for d in body["drafts"]] == ["d1", "d2"]
    assert body["arrows"] == [{"fromDraftId": "d1", "toDraftId": "d2"}]


def test_approve_without_any_drafts_downgrades_to_clarify(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "action": "APPROVE",
                    "reply": "넣을게요.",
                    "layout": "horizontal",
                    "placement": {"mode": "empty"},
                    "drafts": [],
                    "arrows": [],
                    "sourceSeqs": [],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    res = client.post(
        "/internal/ai/board-plan",
        json={
            "instruction": "응 넣어줘",
            "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "안녕"}}],
        },
    )
    body = res.json()
    assert body["action"] == "CLARIFY"
    assert body["reply"] == NO_DRAFT_TO_APPROVE_REPLY


def test_undo_last_commit_requires_has_recent_commit(monkeypatch):
    class Provider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "action": "UNDO_LAST_COMMIT",
                    "reply": "방금 넣은 항목을 되돌릴게요.",
                    "layout": "horizontal",
                    "placement": {"mode": "keep"},
                    "drafts": [],
                    "arrows": [],
                    "sourceSeqs": [],
                },
            )

    client = _make_client(monkeypatch, provider=Provider())
    denied = client.post(
        "/internal/ai/board-plan",
        json={
            "instruction": "방금 넣은 거 되돌려줘",
            "hasRecentCommit": False,
            "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "안녕"}}],
        },
    ).json()
    assert denied["action"] == "CLARIFY"
    assert denied["reply"] == NO_RECENT_COMMIT_REPLY

    allowed = client.post(
        "/internal/ai/board-plan",
        json={
            "instruction": "방금 넣은 거 되돌려줘",
            "hasRecentCommit": True,
            "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "안녕"}}],
        },
    ).json()
    assert allowed["action"] == "UNDO_LAST_COMMIT"


def test_cancel_clears_drafts_and_timeout_returns_504(monkeypatch):
    class CancelProvider:
        name = "test"

        async def generate(self, request):
            return LLMResponse(
                text="",
                parsed={
                    "action": "CANCEL",
                    "reply": "초안을 닫았어요.",
                    "layout": "horizontal",
                    "placement": {"mode": "keep"},
                    "drafts": [{"draftId": "d1", "type": "memo", "title": "무시", "text": "무시", "fill": "yellow"}],
                    "arrows": [],
                    "sourceSeqs": [],
                },
            )

    client = _make_client(monkeypatch, provider=CancelProvider())
    res = client.post(
        "/internal/ai/board-plan",
        json={
            "instruction": "안 넣을게 취소해줘",
            "currentDrafts": [{"draftId": "d1", "type": "memo", "title": "정리", "text": "정리", "fill": "green"}],
            "events": [],
        },
    )
    assert res.status_code == 200
    assert res.json()["action"] == "CANCEL"
    assert res.json()["drafts"] == []

    class SlowProvider:
        name = "test"

        async def generate(self, request):
            await asyncio.sleep(1.0)
            return LLMResponse(text="", parsed={})

    monkeypatch.setattr(plan_router, "create_llm_provider", lambda _: SlowProvider())
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(ai_timeout_seconds=0.02)
    timeout_res = TestClient(app).post(
        "/internal/ai/board-plan",
        json={
            "instruction": "보드에 정리해줘",
            "events": [{"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "확정"}}],
        },
    )
    assert timeout_res.status_code == 504
    assert timeout_res.json()["code"] == "AI_TIMEOUT"
