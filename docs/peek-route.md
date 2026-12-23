# 피크 하이브리드 입력 라우터 (`POST /peek-route`) API 계약

> 기준일: 2026-12-23 · 관련 실험: Notion `피크(AI) 자연어 입력 라우팅 4가지 방식 비교 실험`

## 1. 목적 (D. 하이브리드 라우터)
- 명확한 명령(`"캐치업 해줘"`, `"보드에 정리해줘"`, `"버린 아이디어 찾아줘"`, `"응 넣어줘"` 등)과 단순 질문은 프론트에서 **0ms·0토큰**으로 즉시 분기합니다.
- 기존 정규식으로 판별하기 애매한 **구어체·은유·복합 지시**(예: *"기존 메모 없애고 30초 회의록을 캔버스에다가 이해 잘 되게 보여줄 수 있어?"*)만 `POST /api/meetings/{meetingId}/peek-route`를 호출해 6개 타깃 중 하나로 분류합니다.
- 라우터가 실패·타임아웃되면 프론트는 즉시 기존 로컬 정규식 결과로 폴백합니다.

## 2. 공개 API (`back`)

### `POST /api/meetings/{meetingId}/peek-route`
- 헤더: `Authorization: Bearer <accessToken>`
- 권한: 워크스페이스 활성 멤버 확인 (`MeetingEventLog.requireMember(meetingId, userId)` — **회의 이벤트 DB 조회 없음**, 초저지연)
- 응답 헤더: `Cache-Control: no-store`

#### 요청 본문 (`application/json`)
```json
{
  "text": "30초 회의록이라고 채팅에 써놓은 거를 캔버스에다가 이해 잘 되게 보여줄 수 있어?",
  "hasDrafts": false,
  "hasRecentCommit": false,
  "view": "ask"
}
```
- `text`: 필수, 공백 제외 1~500자 문자열 (위반 시 `400 INVALID_REQUEST`)
- `hasDrafts`: 선택 불리언 (기본 `false`)
- `hasRecentCommit`: 선택 불리언 (기본 `false`)
- `view`: 선택 문자열, 최대 32자 (기본 `"home"`)

#### 성공 응답 (`200 OK`)
```json
{
  "target": "board-plan"
}
```
- `target`: `"board-plan" | "catch-up" | "decisions" | "minutes" | "lost-ideas" | "ask"`

#### 오류 응답
- `400 INVALID_REQUEST`, `401 UNAUTHORIZED`, `403 FORBIDDEN`, `404 NOT_FOUND`, `502 AI_UNAVAILABLE`, `504 AI_TIMEOUT`

## 3. 내부 API (`back` → `ai`)
- `POST /internal/ai/peek-route` — 공개 요청·응답 JSON과 동일(`X-Internal-Token` 인증, 최대 5초 타임아웃).
