# 대화형 보드 정리 에이전트 (`POST /board-plan`) API 계약 · 협업 안내

> 기준일: 2026-12-23 · 담당: 황성민 (`seongmini`)  
> 관련 문서: `prototype-site/docs/ai-features.md` (4번 보드에 정리), `back/docs/meeting-ask.md`

## 1. 설계 핵심: 직접 조작 + 자연어 명령 하이브리드
- **직접 조작(버튼·드래그·클릭·`X` 빼기·더블클릭 편집)**과 **자연어 명령(초안 생성·수정·배치·화살표 연결·승인·취소·되돌리기)**이 **동일한 로컬 점선 초안 상태**를 공유합니다.
- **안전 경계**:
  - 승인(`APPROVE` 또는 상단 띠 `보드에 넣기`) 전에는 내 브라우저에만 점선으로 표시하며 DB/WebSocket에 쓰지 않습니다.
  - 기존 보드 요소를 수정하거나 삭제하지 않습니다(신규 `memo` · `text` · `table` · `arrow` 생성만 허용).
  - 픽셀 좌표는 AI가 정하지 않고 의미적 배치(`empty` / `relative_to_element` / `shift` / `keep`)만 지시하며, 실제 좌표 계산과 사용자가 드래그한 위치 보존(`keepPosition`)은 프론트엔드가 담당합니다.

---

## 2. 공개 API 계약 (`back`)

### `POST /api/meetings/{meetingId}/board-plan`
- 헤더: `Authorization: Bearer <accessToken>`
- 권한: 워크스페이스 활성 멤버 확인 (`401 UNAUTHORIZED`, `403 FORBIDDEN`, `404 NOT_FOUND`)
- 응답 헤더: `Cache-Control: no-store`
- DB/스키마/`canvas/` 수정 없음 — 기존 `MeetingSummaryRecords.load(meetingId, userId)` 재사용 후 `AiClient.postJson("/internal/ai/board-plan", ...)` 중계.

#### 요청 본문 (`application/json`)
```json
{
  "instruction": "아직 논의 중은 빼고, 할 일은 표로 바꿔서 정해진 것 오른쪽에 이어줘",
  "currentDrafts": [
    {
      "draftId": "d1",
      "type": "memo",
      "title": "정해진 것",
      "text": "정해진 것\n· 구글 로그인으로 확정",
      "fill": "green",
      "cells": null,
      "keepPosition": false
    }
  ],
  "currentArrows": [],
  "hasRecentCommit": false
}
```
- `instruction`: 문자열, 최대 500자. 생략 또는 빈 문자열 허용(메뉴 버튼 클릭으로 첫 초안 생성 시 AI가 기본 정리 지시 적용).
- `currentDrafts`: 선택 배열(최대 12개). 현재 보드에 떠 있는 점선 초안 목록(사용자가 `X`로 빼거나 텍스트를 직접 고친 최신 상태).
- `currentArrows`: 선택 배열(최대 12개). 현재 초안 간 연결 화살표 목록.
- `hasRecentCommit`: 선택 불리언(기본 `false`). 직전 보드 반영 배치가 남아 있어 말로 되돌리기가 가능한지 여부.

#### 성공 응답 (`200 OK`, `application/json`)
```json
{
  "action": "UPDATE_DRAFT",
  "reply": "‘아직 논의 중’을 빼고 할 일을 표로 바꾼 뒤 화살표로 이었어요. 직접 옮기거나 괜찮으면 '넣어줘'라고 해 주세요.",
  "untilSeq": 232,
  "limited": false,
  "layout": "horizontal",
  "placement": {
    "mode": "empty",
    "targetElementId": null,
    "side": "right",
    "dx": 0,
    "dy": 0
  },
  "drafts": [
    {
      "draftId": "d1",
      "type": "memo",
      "title": "정해진 것",
      "text": "정해진 것\n· 구글 로그인으로 확정",
      "fill": "green",
      "cells": null,
      "keepPosition": true
    },
    {
      "draftId": "d2",
      "type": "table",
      "title": "할 일",
      "text": "",
      "fill": "white",
      "cells": [
        ["항목", "담당자", "상태"],
        ["로그인 화면 구현", "성민", "예정"]
      ],
      "keepPosition": false
    }
  ],
  "arrows": [
    { "fromDraftId": "d1", "toDraftId": "d2" }
  ],
  "sources": []
}
```

#### `action` 값별 프론트 동작
| `action` | 의미 | 프론트 실행 동작 |
|---|---|---|
| `UPDATE_DRAFT` | 초안 생성 또는 수정 | `drafts`, `arrows`, `layout`, `placement`로 점선 미리보기 갱신(`keepPosition: true`인 기존 `draftId`는 사용자가 옮긴 좌표 유지) + `reply` 안내 |
| `APPROVE` | 승인 (또는 수정+즉시 승인) | `drafts`/`arrows` 최종안 반영 후 즉시 실제 보드에 일괄 `create` + 화살표 연결 + 배치 되돌리기 가능 상태(`hasRecentCommit = true`) 기록 |
| `CANCEL` | 초안 취소 | 모든 점선 미리보기 제거, 실제 보드 무변경 |
| `UNDO_LAST_COMMIT` | 직전 반영 말로 되돌리기 | 방금 에이전트가 보드에 넣은 요소 묶음을 기존 `undo` 안전 규칙으로 되돌림 |
| `CLARIFY` | 정리할 내용 없음 / 추가 확인 필요 | 기존 점선 초안 유지, `reply` 안내만 표시 |

#### 빈 회의 최적화 (`back`)
- `context.events().isEmpty()`이고 `currentDrafts`가 비어 있으며 `hasRecentCommit`가 `false`이면 AI 호출 없이 즉시 `CLARIFY` JSON 반환:
  `{"action":"CLARIFY","reply":"아직 보드에 정리할 회의 기록이 없어요. 대화나 보드 기록이 쌓인 뒤 다시 요청해 주세요.","untilSeq":0,"limited":false,"layout":"horizontal","placement":{"mode":"empty","targetElementId":null,"side":"right","dx":0,"dy":0},"drafts":[],"arrows":[],"sources":[]}`

#### 오류 응답
- `400 INVALID_REQUEST`, `401 UNAUTHORIZED`, `403 FORBIDDEN`, `404 NOT_FOUND`, `502 AI_UNAVAILABLE`, `504 AI_TIMEOUT` (기존 `/ask`와 동일).

---

## 3. 프론트 입력창 하이브리드 라우팅 규칙
- **점선 초안이 떠 있지 않을 때**:
  - `"보드에 정리해줘"`, `"결론 보드에 올려줘"`, `"할 일 표로 보드에 그려줘"` → `board-plan` 에이전트 실행 (피크 `board` 화면 + 점선 미리보기 표시).
  - `"방금 넣은 거 되돌려줘"`, `"방금 보드에 올린 거 취소해줘"` (`hasRecentCommit === true`) → `board-plan` 실행 (`UNDO_LAST_COMMIT`).
  - 그 외 기존 명령(`캐치업`, `회의록`, `결정`, `버린 아이디어`) 및 일반 질문(`/ask`)은 기존 그대로 동작.
- **점선 초안이 떠 있을 때**:
  - 사용자가 피크 `board` 화면에서 입력하거나, 초안 편집/승인/취소/색상/배치/표/화살표 관련 지시를 입력하면 → `board-plan` 에이전트로 전달(현재 `currentDrafts`, `currentArrows` 함께 전송).
  - 명확한 일반 질문(`"카카오 로그인은 왜 빠졌어?"` 등 의문사·`?` 중심 질문)은 기존 `/ask`로 보내 초안을 닫지 않고도 궁금한 걸 물어볼 수 있게 함.
- **버튼·마우스 직접 조작(0ms 즉시 실행)**:
  - 점선 카드 드래그 이동, 카드 우측 상단 `X` 개별 삭제, 카드 더블클릭 내용 직접 수정, 상단 띠 `취소` / `보드에 넣기 N`, 승인 직후 토스트 `되돌리기` 버튼 모두 서버 왕복 없이 즉시 동작.
