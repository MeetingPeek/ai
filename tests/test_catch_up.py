import asyncio
import json
from datetime import datetime, timezone

import httpx

from app.config import get_settings
from app.errors import ai_timeout
from app.llm.base import LLMRequest, LLMResponse
from app.routers.catch_up import get_llm_provider
from main import create_app


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_text = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_text = line.removeprefix("data:").strip()
        frames.append((event_name, json.loads(data_text)))
    return frames


class FakeProvider:
    def __init__(self, responder):
        self._responder = responder
        self.calls: list[LLMRequest] = []

    @property
    def name(self) -> str:
        return "fake"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        return self._responder(request, len(self.calls))


def _post_catch_up(app, payload: dict, headers: dict[str, str] | None = None) -> httpx.Response:
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            return await client.post("/internal/ai/catch-up", json=payload, headers=headers)

    return asyncio.run(run())


def test_catch_up_empty_events_skips_llm_call(monkeypatch):
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    get_settings.cache_clear()
    app = create_app()
    fake = FakeProvider(lambda req, idx: (_ for _ in ()).throw(AssertionError("LLM must not be called")))
    app.dependency_overrides[get_llm_provider] = lambda: fake

    res = _post_catch_up(app, {"meetingId": 1, "events": [], "members": {}})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    frames = _parse_sse(res.text)
    assert len(frames) == 1
    assert frames[0][0] == "done"
    assert frames[0][1]["empty"] is True
    assert frames[0][1]["strategy"] == "empty"
    assert frames[0][1]["untilSeq"] == 0
    assert fake.calls == []


def test_catch_up_noise_only_events_skips_llm_call(monkeypatch):
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    get_settings.cache_clear()
    app = create_app()
    fake = FakeProvider(lambda req, idx: (_ for _ in ()).throw(AssertionError("LLM must not be called")))
    app.dependency_overrides[get_llm_provider] = lambda: fake

    payload = {
        "meetingId": 3,
        "events": [
            {
                "seq": 10,
                "type": "ELEMENT_UPDATE",
                "who": 1,
                "el": 5,
                "payload": {
                    "data": {"z": 4},
                    "version": 1,
                    "before": {"type": "RECT", "version": 0, "data": {"x": 0, "y": 0, "z": 0}},
                },
            },
            {
                "seq": 11,
                "type": "ELEMENT_UPDATE",
                "who": 1,
                "el": 5,
                "payload": {
                    "data": {"x": 80, "y": 40},
                    "version": 2,
                    "before": {"type": "RECT", "version": 1, "data": {"x": 0, "y": 0, "z": 4}},
                },
            },
        ],
        "members": {"1": "성민"},
    }
    res = _post_catch_up(app, payload)

    assert res.status_code == 200
    frames = _parse_sse(res.text)
    assert len(frames) == 1
    assert frames[0][0] == "done"
    assert frames[0][1]["empty"] is True
    assert frames[0][1]["strategy"] == "noise_only"
    assert frames[0][1]["untilSeq"] == 11
    assert frames[0][1]["droppedNoiseEvents"] == 2
    assert fake.calls == []


def test_catch_up_single_call_filters_hallucinations_and_enriches_sources(monkeypatch):
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    get_settings.cache_clear()
    app = create_app()

    def responder(req: LLMRequest, _: int) -> LLMResponse:
        # z 순서 변경은 압축 단계에서 제거되어 LLM 프롬프트에 아예 안 들어가야 함
        assert "z=9" not in req.user_prompt
        parsed = {
            "headline": "구글 로그인에 아이디와 비밀번호를 추가하기로 확정했어요.",
            "items": [
                {
                    "category": "DECISION",
                    "summary": "로그인은 구글 계정 기본에 아이디와 비밀번호를 추가하기로 확정했어요.",
                    "sourceSeqs": [12, 14, 999],  # 999는 환각 -> 제거되어야 함
                },
                {
                    "category": "DISCUSSION",
                    "summary": "근거가 없는 환각 항목",
                    "sourceSeqs": [888],  # 검증 통과 근거 0개 -> 항목 전체 제외
                },
            ],
        }
        return LLMResponse(text=json.dumps(parsed, ensure_ascii=False), parsed=parsed, model="gpt-4o-mini")

    fake = FakeProvider(responder)
    app.dependency_overrides[get_llm_provider] = lambda: fake

    payload = {
        "meetingId": 7,
        "meetingTitle": "첫 진입 플로우 설계",
        "members": {"1": "성민", "2": "현준"},
        "events": [
            {
                "seq": 12,
                "type": "CHAT",
                "who": 2,
                "el": None,
                "payload": {"messageId": 101, "content": "구글 로그인에 아이디 비번도 추가하죠"},
                "at": "2026-12-22T14:03:00+09:00",
            },
            {
                "seq": 13,
                "type": "ELEMENT_UPDATE",
                "who": 1,
                "el": 99,
                "payload": {
                    "data": {"z": 9},
                    "version": 1,
                    "before": {"type": "RECT", "version": 0, "data": {"z": 0}},
                },
                "at": "2026-12-22T14:03:30+09:00",
            },
            {
                "seq": 14,
                "type": "ELEMENT_CREATE",
                "who": 1,
                "el": 7,
                "payload": {"type": "MEMO", "version": 0, "data": {"text": "구글 로그인 + 아이디/비번"}},
                "at": "2026-12-22T14:04:00+09:00",
            },
        ],
    }

    res = _post_catch_up(app, payload)
    assert res.status_code == 200
    frames = _parse_sse(res.text)
    assert len(frames) == 3

    assert frames[0] == (
        "headline",
        {"headline": "구글 로그인에 아이디와 비밀번호를 추가하기로 확정했어요."},
    )

    event_name, item = frames[1]
    assert event_name == "item"
    assert item["category"] == "DECISION"
    assert item["sources"] == [
        {"seq": 12, "messageId": 101, "kind": "CHAT", "time": "14:03", "label": "대화", "actor": "현준"},
        {"seq": 14, "messageId": None, "kind": "CANVAS", "time": "14:04", "label": "메모 추가", "actor": "성민"},
    ]

    done_name, done = frames[2]
    assert done_name == "done"
    assert done["headline"] == "구글 로그인에 아이디와 비밀번호를 추가하기로 확정했어요."
    assert done["untilSeq"] == 14
    assert done["totalEvents"] == 3
    assert done["compressedLines"] == 2
    assert done["droppedNoiseEvents"] == 1
    assert done["strategy"] == "single"
    assert done["empty"] is False
    assert len(fake.calls) == 1


def test_catch_up_uses_hierarchical_map_reduce_for_long_meetings(monkeypatch):
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    get_settings.cache_clear()
    app = create_app()

    # 240개의 의미 있는 채팅 이벤트 생성 (SINGLE_CALL_MAX_LINES=180 초과)
    events = [
        {
            "seq": i,
            "type": "CHAT",
            "who": 1 if i % 2 else 2,
            "el": None,
            "payload": {"messageId": 1000 + i, "content": f"안건 {i} 논의 내용입니다"},
            "at": datetime(2026, 12, 22, 10, i % 60, tzinfo=timezone.utc).isoformat(),
        }
        for i in range(1, 241)
    ]

    def responder(req: LLMRequest, call_idx: int) -> LLMResponse:
        if "구간별 중간 요약" in req.user_prompt:
            # Reduce 단계
            parsed = {
                "items": [
                    {"category": "DECISION", "summary": "초반 안건 10과 후반 안건 230을 최종 통합했어요.", "sourceSeqs": [10, 230]},
                ]
            }
            return LLMResponse(text=json.dumps(parsed, ensure_ascii=False), parsed=parsed, model="gpt-4o-mini")
        # Map 단계: 각 구간에서 대표 seq 인용
        anchor = 10 if call_idx == 1 else (120 if call_idx == 2 else 230)
        parsed = {
            "items": [
                {"category": "DISCUSSION", "summary": f"구간 {call_idx} 논의", "sourceSeqs": [anchor]},
            ]
        }
        return LLMResponse(text=json.dumps(parsed, ensure_ascii=False), parsed=parsed, model="gpt-4o-mini")

    fake = FakeProvider(responder)
    app.dependency_overrides[get_llm_provider] = lambda: fake

    res = _post_catch_up(app, {"meetingId": 9, "events": events, "members": {"1": "성민", "2": "현준"}})
    assert res.status_code == 200
    frames = _parse_sse(res.text)

    # 3 Map chunks + 1 Reduce = 4 calls
    assert len(fake.calls) == 4
    assert frames[0][0] == "item"
    assert [s["seq"] for s in frames[0][1]["sources"]] == [10, 230]
    assert frames[1][0] == "done"
    assert frames[1][1]["strategy"] == "hierarchical"
    assert frames[1][1]["untilSeq"] == 240
    assert frames[1][1]["totalEvents"] == 240


def test_catch_up_enforces_internal_token_and_maps_timeout_to_sse_error(monkeypatch):
    monkeypatch.setenv("INTERNAL_API_TOKEN", "top-secret")
    get_settings.cache_clear()
    app = create_app()

    denied = _post_catch_up(app, {"events": []})
    assert denied.status_code == 401
    assert denied.json()["code"] == "UNAUTHORIZED"

    def timeout_responder(_: LLMRequest, __: int) -> LLMResponse:
        raise ai_timeout("시간 초과")

    app.dependency_overrides[get_llm_provider] = lambda: FakeProvider(timeout_responder)
    res = _post_catch_up(
        app,
        {
            "events": [
                {"seq": 1, "type": "CHAT", "who": 1, "payload": {"messageId": 1, "content": "안녕"}},
            ]
        },
        headers={"X-Internal-Token": "top-secret"},
    )
    assert res.status_code == 200
    frames = _parse_sse(res.text)
    assert frames == [("error", {"code": "AI_TIMEOUT", "message": "시간 초과"})]
    get_settings.cache_clear()


def test_catch_up_works_with_default_stub_provider(monkeypatch):
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setenv("AI_PROVIDER", "stub")
    get_settings.cache_clear()
    app = create_app()

    res = _post_catch_up(
        app,
        {
            "events": [
                {"seq": 5, "type": "CHAT", "who": 1, "payload": {"messageId": 55, "content": "테스트 채팅"}},
            ],
            "members": {"1": "성민"},
        },
    )
    assert res.status_code == 200
    frames = _parse_sse(res.text)
    assert frames[0][0] == "headline"
    assert frames[1][0] == "item"
    assert frames[1][1]["sources"][0]["seq"] == 5
    assert frames[1][1]["sources"][0]["messageId"] == 55
    assert frames[1][1]["sources"][0]["actor"] == "성민"
    assert frames[2][0] == "done"
    assert frames[2][1]["untilSeq"] == 5
    get_settings.cache_clear()


def test_catch_up_handles_massive_unbounded_events_within_chunk_budget(monkeypatch):
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    get_settings.cache_clear()
    app = create_app()

    # back에서 afterSeq 명시 시 1,000건 제한 없이 대량 이벤트(2,500건)를 보낸 상황
    events = [
        {
            "seq": 1,
            "type": "ELEMENT_CREATE",
            "who": 1,
            "el": 1,
            "payload": {"type": "MEMO", "data": {"text": "초반 안건 확정"}},
            "at": "2026-12-22T10:00:00+09:00",
        }
    ]
    for i in range(2, 2500):
        if i % 2 == 0:
            events.append(
                {
                    "seq": i,
                    "type": "CHAT",
                    "who": 1 if i % 4 == 0 else 2,
                    "el": None,
                    "payload": {"messageId": i, "content": f"긴 회의 안건 {i}에 대한 세부 논의 메시지입니다."},
                    "at": "2026-12-22T10:15:00+09:00",
                }
            )
        else:
            events.append(
                {
                    "seq": i,
                    "type": "ELEMENT_UPDATE",
                    "who": 1,
                    "el": 1,
                    "payload": {"data": {"x": i, "z": i}, "before": {"type": "MEMO", "data": {"text": "초반 안건 확정"}}},
                    "at": "2026-12-22T10:15:00+09:00",
                }
            )
    events.append(
        {
            "seq": 2500,
            "type": "CHAT",
            "who": 2,
            "el": None,
            "payload": {"messageId": 2500, "content": "마지막 결론으로 모두 동의하고 확정했습니다."},
            "at": "2026-12-22T11:30:00+09:00",
        }
    )

    chunk_prompt_lengths: list[int] = []

    def responder(req: LLMRequest, call_idx: int) -> LLMResponse:
        if "구간별 중간 요약" in req.user_prompt:
            parsed = {
                "headline": "초반 안건부터 마지막 결론까지 모두 확정했어요.",
                "items": [
                    {"category": "DECISION", "summary": "초반 안건과 마지막 결론을 확정했어요.", "sourceSeqs": [1, 2500]},
                ],
            }
            return LLMResponse(text=json.dumps(parsed, ensure_ascii=False), parsed=parsed, model="gpt-4o-mini")
        chunk_prompt_lengths.append(len(req.user_prompt))
        anchor = 1 if call_idx == 1 else 2500
        parsed = {
            "headline": f"구간 {call_idx} 요약",
            "items": [{"category": "DISCUSSION", "summary": f"구간 {call_idx} 핵심", "sourceSeqs": [anchor]}],
        }
        return LLMResponse(text=json.dumps(parsed, ensure_ascii=False), parsed=parsed, model="gpt-4o-mini")

    fake = FakeProvider(responder)
    app.dependency_overrides[get_llm_provider] = lambda: fake

    res = _post_catch_up(app, {"meetingId": 99, "events": events, "members": {"1": "성민", "2": "현준"}})
    assert res.status_code == 200
    frames = _parse_sse(res.text)

    # 최대 5 Map + 1 Reduce = 6회 이하 호출, 각 Map 청크는 예산 내로 제한
    assert 2 <= len(chunk_prompt_lengths) <= 5
    assert all(length <= 9_000 for length in chunk_prompt_lengths)
    assert frames[0] == ("headline", {"headline": "초반 안건부터 마지막 결론까지 모두 확정했어요."})
    assert frames[1][0] == "item"
    assert [s["seq"] for s in frames[1][1]["sources"]] == [1, 2500]
    done = frames[2][1]
    assert done["strategy"] == "hierarchical"
    assert done["totalEvents"] == 2500
    assert done["untilSeq"] == 2500
    assert done["droppedNoiseEvents"] >= 1200
    assert done["budgetCompactedEvents"] > 0


def test_chunk_overlap_preserves_boundary_context_and_large_context_model_uses_single_call(monkeypatch):
    from app.compression import CompressedEntry
    from app.services.catch_up import CHUNK_OVERLAP_LINES, _split_entries_into_chunks

    sample_entries = [
        CompressedEntry(seq=i, end_seq=i, kind="CHAT", who=1, at=None, text=f"[#{i} 성민] 안건 {i} 내용")
        for i in range(1, 221)
    ]
    chunks = _split_entries_into_chunks(sample_entries)
    assert len(chunks) >= 2
    assert chunks[0][-CHUNK_OVERLAP_LINES:] == chunks[1][:CHUNK_OVERLAP_LINES]

    # 128K+ 모델(gpt-4.1-mini)은 220줄을 1회 호출(single)로 처리
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setenv("AI_MODEL", "gpt-4.1-mini")
    get_settings.cache_clear()
    app = create_app()

    events = [
        {
            "seq": i,
            "type": "CHAT",
            "who": 1 if i % 2 else 2,
            "el": None,
            "payload": {"messageId": i, "content": f"안건 {i} 논의"},
        }
        for i in range(1, 221)
    ]
    fake = FakeProvider(
        lambda req, _: LLMResponse(
            text='{"headline":"전체 요약","items":[{"category":"DISCUSSION","summary":"안건 정리","sourceSeqs":[1,220]}]}',
            parsed={"headline": "전체 요약", "items": [{"category": "DISCUSSION", "summary": "안건 정리", "sourceSeqs": [1, 220]}]},
            model="gpt-4.1-mini",
        )
    )
    app.dependency_overrides[get_llm_provider] = lambda: fake

    res = _post_catch_up(app, {"meetingId": 10, "events": events, "members": {"1": "성민", "2": "현준"}})
    assert res.status_code == 200
    frames = _parse_sse(res.text)
    assert len(fake.calls) == 1
    assert frames[-1][1]["strategy"] == "single"
    get_settings.cache_clear()
