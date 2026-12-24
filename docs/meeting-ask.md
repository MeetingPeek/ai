# 회의 질문 답변 및 변경 이유 추적 (`POST /ask`) API 계약 · 협업 안내

> 기준일: 2026-12-23 · 담당: 황성민 (`seongmini`)  
> 관련 문서: `prototype-site/docs/ai-features.md` (2번 질문과 변경 이유), `back/docs/meeting-events.md`

## 1. 하나의 API로 통합한 이유
- **일반 질문 답변**과 **요소 변경 이유 추적**은 모두 동일한 회의 컨텍스트(`meetingId`, `meetingTitle`, `events`, `members`, `canvasSnapshot`)와 동일한 근거 검증(`validate_sources`)·응답 형식(`answer`, `sources`)을 사용합니다.
- 요청 본문의 `elementId` 유무(`null` vs 양의 정수)로 모드를 분기하면 `back` 중계 컨트롤러·`front` API 클라이언트·에러 처리를 중복 없이 1곳에서 관리할 수 있습니다.
- 추후 3번 **버린 아이디어 찾기(말로 찾기)**도 같은 `/ask` 파이프라인에서 자연스럽게 확장할 수 있습니다.

## 2. 팀원(`unfl1`) 진행 PR과의 충돌 점검
| 저장소 | 현재 열린 PR (2026-12-23 기준) | 이번 작업 변경 범위 | 충돌 위험 |
|---|---|---|---|
| `ai` | 없음 | `app/services/meeting_ask.py`, `app/routers/meeting_ask.py`, `main.py`, `tests/test_meeting_ask.py` | 없음 |
| `back` | Draft #50 (`canvas/` 전용) | `event/MeetingAskController.java`, `docs/meeting-ask.md`, 테스트 (기존 `MeetingSummaryRecords.load()` 재사용) | 없음 |
| `front` | Draft #76 (`src/canvas/CanvasView.vue`, `live.js`, `outbox.js`, `undo.js`) | `src/peek/*` 중심 + `CanvasView.vue` 우클릭 메뉴 1항목(`왜 이렇게 됐어?`)만 최소 추가 | 낮음 (`CanvasView.vue` 우클릭 메뉴 부근만 주의) |

---

## 3. 공개 API 계약 (`back`)

### `POST /api/meetings/{meetingId}/ask`
- 헤더: `Authorization: Bearer <accessToken>`
- 권한: 워크스페이스 활성 멤버 확인 (`401 UNAUTHORIZED`, `403 FORBIDDEN`, `404 NOT_FOUND`)
- 응답 헤더: `Cache-Control: no-store`
- **저장/방송 없음**: 질문과 답변은 요청자 패널에서만 표시하며 DB 저장·소켓 방송을 하지 않습니다.

#### 요청 본문 (`application/json`)
```json
{
  "question": "카카오 로그인은 왜 빠졌어?",
  "elementId": null
}
```
- `question`: 문자열, 최대 500자.
  - `elementId`가 `null`이면 공백 제외 1자 이상 필수(위반 시 `400 INVALID_REQUEST`).
  - `elementId`가 있으면 생략·빈 문자열 허용(AI 서버에서 기본 질문으로 보완).
- `elementId`: `null` 또는 양의 정수(`>= 1`). 음수/0이면 `400 INVALID_REQUEST`.
  - 되살린 요소면 생성 이벤트의 `payload.restoredFrom`을 따라 원본의 이력도 함께 봅니다. 원본은 가져온 시점(`restoredFrom.seq`)까지만 포함합니다.

#### 성공 응답 (`200 OK`, `application/json`)
```json
{
  "answer": "일정이 빠듯해서 이번에는 구글 로그인만 쓰기로 했어요.",
  "status": "ANSWERED",
  "untilSeq": 232,
  "limited": false,
  "sources": [
    {
      "seq": 14,
      "messageId": 102,
      "kind": "CHAT",
      "time": "14:21",
      "actor": "박지호",
      "label": "박지호: 일정이 빠듯해서 카카오 로그인은 이번에 빼죠."
    },
    {
      "seq": 15,
      "messageId": null,
      "kind": "CANVAS",
      "time": "14:22",
      "actor": "이서윤",
      "label": "이서윤님 · 메모 삭제 ‘카카오 로그인’"
    }
  ],
  "deletedItems": [
    {
      "seq": 15,
      "elementId": 11,
      "reason": "일정이 빠듯해서 이번 발표에서는 빼기로 했어요."
    }
  ]
}
```
- `deletedItems`: 질문이 삭제·버려진 보드 요소를 다룰 때 검증된 `ELEMENT_DELETE` 참조 목록(최대 5개, 해당 없으면 `[]`).
  - `seq`: 삭제 이벤트 순번 (프론트 `그때 보기`는 직전 시점 `seq - 1`로 이동)
  - `elementId`: 삭제된 보드 요소 번호 (실제 이벤트의 `el` 기준 검증)
  - `reason`: 채팅 기록에 삭제 이유가 있을 때만 해요체 1문장, 없으면 `""`

#### `status` 값별 의미와 프론트 표시 규칙
| `status` | 의미 | `sources` | 프론트 표시 |
|---|---|---|---|
| `ANSWERED` | 회의 기록 근거 기반 답변 완료 | 검증된 근거 1~5개 (시간순) | `answer` + 근거 목록 (`PeekSources`) |
| `NOT_FOUND` | 질문 근거 없음 / 없는 요소 ID | `[]` | `answer` + `"회의 채팅이나 보드에 나온 말로 물어보면 더 잘 찾아요."` |
| `HISTORY_ONLY` | 이유를 말한 대화가 없어 변경 기록만 제공 | 대상 요소의 실제 변경 이력 1~6개 | `answer` + 변경 이력 근거 목록 (`PeekSources`) |
| `EMPTY` | 회의 이벤트 자체가 0건 (AI 미호출) | `[]` | `answer` (AI 미호출 즉시 응답) |

#### 오류 응답
- `400 INVALID_REQUEST`: 잘못된 경로 파라미터·`elementId`·빈 질문
- `401 UNAUTHORIZED` / `403 FORBIDDEN` / `404 NOT_FOUND`: 인증·권한·회의 없음
- `502 AI_UNAVAILABLE` / `504 AI_TIMEOUT`: AI 서버 오류 또는 타임아웃

---

## 4. 내부 API 계약 (`back` → `ai`)

### `POST /internal/ai/ask`
- 헤더: `X-Internal-Token` (`INTERNAL_API_TOKEN` 설정 시 필수)
- 요청 본문: `MeetingSummaryRecords.Context`의 필드 전체 + `question`, `elementId`
  ```json
  {
    "meetingId": 7,
    "meetingTitle": "첫 진입 플로우 설계",
    "events": [],
    "members": { "1": "이서윤", "2": "박지호" },
    "canvasSnapshot": [],
    "question": "카카오 로그인은 왜 빠졌어?",
    "elementId": null
  }
  ```
- 응답 본문: 3절의 성공 응답 JSON과 동일 (`back`은 `JsonNode`로 그대로 중계).
- 빈 회의 최적화: `context.events().isEmpty()`이면 `back`에서 AI를 호출하지 않고 `{"answer":"아직 기록된 대화나 보드 변경이 없어요.","status":"EMPTY","untilSeq":0,"limited":false,"sources":[]}`를 즉시 반환합니다.

---

## 5. 프론트 하단 입력창 자동 뷰 이동 규칙
패널 하단 질문 입력창(`#peek-ask`)은 아래처럼 **명확한 기능 실행 명령**일 때만 기존 피크 뷰로 자동 이동하고, 그 외 모든 문장은 `POST /api/meetings/{meetingId}/ask`로 보냅니다.

- `catch-up`으로 이동: `"캐치업"`, `"못 본"`, `"놓친"`이 포함된 요청/명령 (예: `"캐치업 해줘"`, `"놓친 내용 요약해줘"`)
- `minutes`로 이동: `"회의록"`, `"할 일"` + 정리/만들기/뽑기 의도 (예: `"30초 회의록 만들어줘"`, `"할 일 뽑아줘"`)
- `decisions`로 이동: `"결정"`, `"이슈"`, `"미해결"` + 정리/나누기 의도 (예: `"결정과 이슈 정리해줘"`)
- `lost-ideas`로 이동: 특정 주제 조건 없이 전체 삭제 목록만 요청하는 명령 (예: `"버린 아이디어 찾아줘"`, `"아까 지운 메모 보여줘"`) → AI 호출 없이 즉시 `ELEMENT_DELETE` 카드 목록 표시
- **주제·조건이 있는 버린 아이디어 검색**: `"로그인 관련해서 버린 거 찾아줘"`, `"카카오 지운 메모 찾아줘"`처럼 특정 키워드·조건이 포함되면 `/ask`로 전송 → `deletedItems` 카드로 이유·`그때 보기`·`현재로 가져오기` 표시
- **오탐 방지**: `"회의록에 카카오 얘기 있었어?"`, `"로그인 결정 이유가 뭐야?"`처럼 **질문 어미(`?`, `왜`, `뭐`, `누가`, `언제`, `어떻게`, `있었어`)**가 있으면 다른 뷰로 넘기지 않고 `/ask`로 질문합니다.
