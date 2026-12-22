"""외부 API 키 없이 로컬 개발과 CI 테스트에 사용하는 임시 LLM 구현체.

[임시 모듈]
- 실제 LLM(OpenAI / Gemini 등)을 연결하기 전까지 연동 테스트와 단위 테스트 용도로만 사용합니다.
- 실제 운영 환경에서는 `AI_PROVIDER`를 실제 구현체로 교체합니다.
"""

from __future__ import annotations

import json
import re

from app.llm.base import LLMRequest, LLMResponse

_SEQ_RE = re.compile(r"#(\d+)")


class StubLLMProvider:
    """입력 프롬프트 첫 줄을 요약 형태로 되돌려 주는 결정적(deterministic) 스텁."""

    def __init__(self, model: str = "stub-v1") -> None:
        self._model = model

    @property
    def name(self) -> str:
        return "stub"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        first_line = next(
            (line.strip() for line in request.user_prompt.splitlines() if line.strip()),
            "입력 없음",
        )
        props = (
            request.response_schema.get("properties")
            if isinstance(request.response_schema, dict)
            else None
        )
        if isinstance(props, dict) and "items" in props:
            seqs = [int(match.group(1)) for match in _SEQ_RE.finditer(request.user_prompt)]
            source_seqs = [seqs[0]] if seqs else []
            parsed = {
                "headline": f"[stub] {first_line}",
                "items": [
                    {
                        "category": "DISCUSSION",
                        "summary": f"[stub] {first_line}",
                        "sourceSeqs": source_seqs,
                    }
                ],
            }
        else:
            parsed = {"summary": f"[stub] {first_line}", "sources": []}

        return LLMResponse(
            text=json.dumps(parsed, ensure_ascii=False),
            parsed=parsed,
            model=self._model,
        )
