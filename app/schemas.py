"""Spring 통합 이벤트 로그(F-014)와 맞추는 공통 입출력 스키마.

`back/docs/meeting-events.md`에 확정된 이벤트 형태를 기준으로 정의했습니다.
캐치업 요약(F-020), 회의 Q&A, 보드 제안(F-022) 등 어떤 AI 기능을 추가하더라도
이 스키마의 `MeetingEvent`와 `SourceRef`를 그대로 재사용합니다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# 현재 back(F-014)에서 발행하는 기본 이벤트 타입 참고용.
# 추후 새 이벤트 타입이 추가되어도 깨지지 않도록 모델 검증은 str로 열어 둡니다.
KNOWN_EVENT_TYPES = ("CHAT", "ELEMENT_CREATE", "ELEMENT_UPDATE", "ELEMENT_DELETE")
CatchUpCategory = Literal["DECISION", "CHANGE", "DISCUSSION", "OPEN"]


class MeetingEvent(BaseModel):
    """back `GET /api/meetings/{id}/events`의 단일 항목과 동일한 구조."""

    model_config = ConfigDict(extra="ignore")

    seq: int = Field(..., ge=1, description="회의별 1부터 시작하는 공통 이벤트 순번")
    type: str = Field(..., min_length=1, description="이벤트 타입 (향후 신규 타입 확장 허용)")
    who: int | None = Field(default=None, description="작성자 사용자 번호")
    el: int | None = Field(default=None, description="캔버스 요소 번호 (CHAT은 None)")
    payload: dict[str, Any] = Field(default_factory=dict)
    at: datetime | None = Field(default=None, description="이벤트 생성 시각")


class SourceRef(BaseModel):
    """AI 결과 항목이 인용하는 근거 이벤트 참조.

    프론트엔드는 `seq`로 당시 캔버스 시점을 복기하고, 채팅 근거라면 `messageId`로 원문과 연결합니다.
    """

    model_config = ConfigDict(extra="ignore")

    seq: int = Field(..., ge=1)
    messageId: int | None = None


class CatchUpSourceRef(SourceRef):
    """캐치업 카드 UI와 근거 따라가기 띠에서 바로 표시할 수 있도록 보강된 근거 참조."""

    kind: Literal["CHAT", "CANVAS"] = "CANVAS"
    time: str | None = None
    label: str | None = None
    actor: str | None = None


class SummaryItem(BaseModel):
    """요약 또는 답변 항목 하나와 그 근거 목록 (SSE `event: item` 데이터 형식)."""

    summary: str = Field(..., min_length=1)
    sources: list[SourceRef] = Field(default_factory=list)


class CatchUpItem(BaseModel):
    """캐치업 요약 카드 하나 (SSE `event: item` 데이터 형식)."""

    category: CatchUpCategory = "DISCUSSION"
    summary: str = Field(..., min_length=1)
    sources: list[CatchUpSourceRef] = Field(default_factory=list)


class CanvasSnapshotElement(BaseModel):
    """선택적 현재 캔버스 스냅샷 요소 (이전 이벤트에 없는 화살표 대상 라벨 해석용)."""

    model_config = ConfigDict(extra="ignore")

    elementId: int = Field(..., ge=1)
    type: str = Field(default="ELEMENT")
    data: dict[str, Any] = Field(default_factory=dict)


class MeetingRecords(BaseModel):
    """권한이 확인된 회의의 이벤트와 참조 데이터."""

    model_config = ConfigDict(extra="ignore")

    meetingId: int | None = Field(default=None, ge=1)
    meetingTitle: str = ""
    events: list[MeetingEvent] = Field(default_factory=list)
    members: dict[int, str] = Field(default_factory=dict)
    canvasSnapshot: list[CanvasSnapshotElement] = Field(default_factory=list)


class CatchUpRequest(MeetingRecords):
    maxItems: int = Field(default=6, ge=1, le=12)
