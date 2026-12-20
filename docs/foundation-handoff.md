# AI 공통 기반 안내 · 미구현 및 교체 지점

> **문서 성격: 임시 안내 문서 (파기 예정)**
> 모델과 첫 번째 AI 기능 구현이 끝날 때까지 팀원·에이전트가 교체 지점을 빠르게 파악하기 위해 작성했습니다.

---

## 1. 지금 이미 구현된 것 (기획·모델과 무관하게 재사용)

1. **입력 계약 (`app/schemas.py`)**: `back`의 `GET /api/meetings/{id}/events` 응답과 동일한 `MeetingEvent`, 근거 참조 `SourceRef(seq, messageId)`, 결과 항목 `SummaryItem`
2. **타임라인 변환 & 환각 차단 (`app/timeline.py`)**:
   - `format_events_for_llm(events, members)`: 순번순 정렬, `NOTE` → `MEMO` 정규화, `STROKE`의 긴 `points` 배열을 좌표 개수로 압축해 토큰 절약
   - `validate_sources(sources, events)`: 입력에 없는 `seq`(환각) 제거, `CHAT` 이벤트는 원본 `messageId`로 보정, 캔버스 이벤트는 `messageId=None` 정규화
   - `latest_seq(events)`: 마지막 순번 계산 (`untilSeq` 반환용)
3. **SSE 스트리밍 (`app/sse.py`)**: `sse_stream_response(gen(), timeout_seconds=...)`로 감싸면 `event: item` / `done` / `error` 프레임과 `AI_TIMEOUT`, `AI_UNAVAILABLE` 자동 처리
4. **공통 오류 & 내부 인증 (`app/errors.py`, `app/security.py`)**: Spring과 동일한 `{"code", "message"}` 포맷, `INTERNAL_API_TOKEN` 설정 시 `X-Internal-Token` 검증
5. **모델 격리 인터페이스 (`app/llm/base.py`, `app/llm/stub.py`)**: `LLMProvider` Protocol과 키 없이 테스트 가능한 `StubLLMProvider`

---

## 2. 아직 미구현인 항목 (기획·모델 합의 후 추가할 부분)

| 항목 | 현재 상태 | 어디에 추가할지 |
|---|---|---|
| 실제 LLM SDK 연결 (OpenAI / Gemini 등) | 미구현 (`stub`만 존재) | `pyproject.toml`에 선택한 SDK 1개 추가 → `app/llm/openai_provider.py` 또는 `gemini_provider.py` 작성 → `app/llm/base.py`의 `create_llm_provider`에 분기 추가 |
| `F-020` 캐치업 요약 엔드포인트 | 미구현 (규격·프롬프트 합의 대기) | `app/routers/catch_up.py` 작성 → `main.py`의 `create_app()`에 `include_router` |
| 회의 기록 Q&A / 근거 찾기 (확장 후보) | 미구현 (범위 합의 대기) | `app/routers/qa.py` 작성 (같은 `timeline.py` + `LLMProvider` 재사용) |
| `F-022` 승인형 보드 요소 제안 (Could) | 미구현 (범위 합의 대기) | `app/routers/canvas_suggest.py` 작성 (신규 요소 제안 JSON만 반환, 실제 저장은 Spring 경유) |
| 임베딩 / pgvector 검색 (장기 확장) | 미구현 (단일 회의는 이벤트 직접 전달 우선) | 필요 시 `app/retrieval/` 패키지로 분리 |

---

## 3. 실제 모델과 기능 라우터를 붙이는 방법 (요약)

### ① 새 LLM 프로바이더 연결
1. `app/llm/<provider>_provider.py`에서 `LLMProvider` Protocol(`name`, `async def generate(self, request: LLMRequest) -> LLMResponse`)을 구현합니다.
2. `app/llm/base.py`의 `create_llm_provider(settings)`에 `if provider == "openai": ...` 분기를 추가합니다.
3. `.env`에 `AI_PROVIDER`, `AI_MODEL`, `AI_API_KEY`를 채웁니다. (도메인 라우터 코드는 수정 불필요)

### ② 새 AI 기능 라우터 추가 (예: 캐치업 요약)
1. 요청 본문으로 `events: list[MeetingEvent]`, `members: dict[int, str]`를 받습니다.
2. `events`가 비어 있으면 LLM을 호출하지 않고 즉시 `done(untilSeq=0)`을 반환합니다.
3. `timeline = format_events_for_llm(req.events, req.members)`로 입력을 만들고 `provider.generate(...)`를 호출합니다.
4. 응답의 근거 목록을 반드시 `validate_sources(raw_sources, req.events)`로 통과시킨 뒤 `sse_stream_response(...)`로 반환합니다.
5. 라우터에 `dependencies=[Depends(require_internal_token)]`를 달아 내부 호출만 허용합니다.

---

## 파기 시점 안내

이 문서는 **실제 LLM 프로바이더(OpenAI/Gemini 등)와 첫 번째 AI 기능(`F-020` 캐치업 요약)이 구현되어 `MeetingPeek/ai`의 `main` 브랜치에 병합될 때까지만** 유지하고, 병합이 끝나면 삭제(파기)하며 `README.md` 하단 링크도 함께 제거합니다.
