# MeetingPeek AI

Spring에서 호출할 Python AI 서버의 초기 프로젝트. 현재는 FastAPI 서버가 요청에 응답하는지만 확인할 수 있습니다. DB와 API 키 없이 실행됩니다.

## 로컬 실행

[uv](https://docs.astral.sh/uv/)를 설치하고 저장소 루트에서 실행합니다. Python 3.12와 의존성 버전은 프로젝트 파일과 `uv.lock`에 지정했습니다.

```sh
uv sync --locked
uv run uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

[GET /health](http://127.0.0.1:8000/health)에서 HTTP 200과 `{"status":"ok"}` 응답을 확인합니다. [API 문서](http://127.0.0.1:8000/docs)에서도 요청할 수 있습니다.

## 테스트

```sh
uv run --locked python -m pytest -q
```

## 구현 범위

프론트엔드는 Spring에 요청하고 Spring이 접근 권한을 확인합니다. Python 서버는 향후 임베딩 생성, pgvector 검색, 회의 요약과 질문 답변을 담당합니다.

모델, 데이터 전달 방식, 서버 간 인증과 스트리밍 규칙은 협의 후 구현합니다. 현재 상태 확인 API는 DB나 외부 모델 연결을 검사하지 않습니다.
