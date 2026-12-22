# MeetingPeek AI

Spring 백엔드(`MeetingPeek/back`)에서 호출하는 Python FastAPI AI 서버입니다.
프론트엔드는 항상 Spring에만 요청하고, Spring이 권한을 확인한 뒤 이 서버를 호출합니다.

## 로컬 실행

[uv](https://docs.astral.sh/uv/)를 설치하고 저장소 루트에서 실행합니다. Python 3.12와 의존성 버전은 `pyproject.toml`과 `uv.lock`에 고정되어 있습니다.

```sh
uv sync --locked
uv run uvicorn main:app --reload --host 127.0.0.1 --port 8000
# .env 파일을 만들어 실제 모델 키를 주입할 때는 --env-file .env 옵션을 붙입니다.
```

- 생존 확인: `GET http://127.0.0.1:8000/health` → `200 {"status":"ok"}`
- 자동 문서: `http://127.0.0.1:8000/docs`
- 환경변수 템플릿: `.env.example` 참고 (로컬에서 키 없이 실행할 때는 기본 `stub` 설정으로 동작)

## 맞춤법·띄어쓰기 교정

맞춤법·띄어쓰기 교정은 Spring이 `POST /internal/ai/proofread`에 `{"text":"회의를 시작 할게요."}`를 보내 호출합니다. 응답은 `{"correctedText":"회의를 시작할게요."}` 형식입니다. 교정을 사용하려면 기존 GMS 또는 공식 API 공급자 설정에 실제 모델과 키를 지정합니다.

## 테스트

```sh
uv run --locked python -m pytest -q
```

## 모듈 구조

기획과 LLM 모델에 종속되지 않도록 공통 기반을 역할별로 분리했습니다.

| 경로 | 역할 | 교체·확장 방식 |
|---|---|---|
| `main.py` | FastAPI 앱 진입점 (`create_app`, `/health`) | 기능별 라우터 추가 후 `include_router` 연결 |
| `app/config.py` | 환경변수 기반 `Settings` (`AI_PROVIDER`, `AI_MODEL`, `AI_API_KEY`, `AI_TIMEOUT_SECONDS`, `INTERNAL_API_TOKEN`) | `.env` 값만 변경 |
| `app/errors.py` | 공통 오류 응답(`{"code", "message"}`) 및 예외 핸들러 | 필요 시 오류 코드 팩토리 추가 |
| `app/security.py` | `X-Internal-Token` 내부 호출 보호 의존성 (미설정 시 로컬 패스) | 서버 간 인증 방식 변경 시 이 파일만 수정 |
| `app/schemas.py` | `back` 통합 이벤트 로그(`MeetingEvent`)와 근거(`SourceRef`, `SummaryItem`) 계약 | 기능별 요청/응답 스키마 확장 |
| `app/timeline.py` | 이벤트 배열 → LLM용 타임라인 변환(`STROKE` 좌표 압축) 및 근거 `seq` 환각 검증 | 프롬프트 입력 형식 변경 시 `_format_data`만 수정 |
| `app/sse.py` | `event: item` / `done` / `error` SSE 스트리밍 및 타임아웃·예외 자동 래퍼 | 모든 스트리밍 엔드포인트에서 그대로 재사용 |
| `app/llm/base.py` | 모델 비종속 `LLMProvider` 인터페이스와 팩토리 | 실제 모델 확정 후 공급자 분기 추가 |
| `app/llm/stub.py` | API 키 없이 테스트·연동 확인하는 임시 스텁 | 실제 모델 구현체(`openai`/`gemini` 등)로 교체 |

## 미구현 항목 및 연동 가이드

아직 확정되지 않은 모델 연결과 기능 라우터 추가 방법은 [`docs/foundation-handoff.md`](./docs/foundation-handoff.md)를 참고하세요.
