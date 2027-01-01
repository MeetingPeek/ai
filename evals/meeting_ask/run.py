"""Run /internal/ai/ask against synthetic meetings, optionally stopping before model calls."""

import argparse
import asyncio
import json
import subprocess
from pathlib import Path
from time import perf_counter

import httpx

from app.config import get_settings
from app.routers import meeting_ask
from app.services import meeting_ask as meeting_ask_service
from main import app

from fixtures import fixtures


class StopBeforeModel(Exception):
    """The request reached the model boundary in evidence-only mode."""


class ObservedProvider:
    def __init__(self, provider, capture):
        self.provider = provider
        self.capture = capture
        self.name = provider.name if provider is not None else "evidence-probe"

    async def generate(self, request):
        prompt = json.loads(request.user_prompt)
        for name in ("evidence", "contextEvidence", "targetElementHistory"):
            if name in prompt:
                self.capture[name] = [row["seq"] for row in prompt[name]]
        if self.provider is None:
            raise StopBeforeModel
        return await self.provider.generate(request)


def missing_groups(groups, seqs):
    return [group for group in groups if not set(group).intersection(seqs)]


async def evaluate_case(client, case, meeting, evidence_only):
    original_factory = meeting_ask.create_llm_provider
    captured = {}

    def observed_factory(settings):
        provider = None if evidence_only else original_factory(settings)
        return ObservedProvider(provider, captured)

    started = perf_counter()
    response = None
    meeting_ask.create_llm_provider = observed_factory
    try:
        response = await client.post("/internal/ai/ask", json={
            **meeting,
            "question": case["question"],
            "elementId": case["elementId"],
        })
    except StopBeforeModel:
        pass
    finally:
        meeting_ask.create_llm_provider = original_factory

    body = response.json() if response is not None else None
    visible = {seq for seqs in captured.values() for seq in seqs}
    source_seqs = {source["seq"] for source in (body or {}).get("sources", [])}
    expected_deleted = {(item["seq"], item["elementId"]) for item in case["expectedDeletedItems"]}
    actual_deleted = {(item["seq"], item["elementId"]) for item in (body or {}).get("deletedItems", [])}
    answered = body is not None and "status" in body
    return {
        **case,
        "httpStatus": response.status_code if response is not None else None,
        "elapsedMs": round((perf_counter() - started) * 1000),
        "response": body,
        "modelInput": captured or None,
        "missingInputGroups": missing_groups(case["evidenceGroups"], visible) if captured else None,
        "missingInputDeletedSeqs": sorted(seq for seq, _ in expected_deleted if seq not in visible) if captured else None,
        "statusMatches": body["status"] == case["expectedStatus"] if answered else None,
        "missingCitationGroups": missing_groups(case["evidenceGroups"], source_seqs) if answered else None,
        "deletedItemsMatch": actual_deleted == expected_deleted if answered else None,
    }


async def run(args):
    meetings, cases = fixtures()
    settings = get_settings()
    transport = httpx.ASGITransport(app=app)
    headers = {"X-Internal-Token": settings.internal_api_token}
    rows = []
    async with httpx.AsyncClient(transport=transport, base_url="http://evaluation", headers=headers) as client:
        for case in cases:
            if args.case and case["id"] not in args.case:
                continue
            row = await evaluate_case(client, case, meetings[case["meetingId"]], args.evidence_only)
            rows.append(row)
            print(case["id"], row["httpStatus"],
                  (row["response"] or {}).get("status") or (row["response"] or {}).get("code"),
                  "missing input", row["missingInputGroups"], flush=True)
    return {
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "evidenceSourceBlob": subprocess.check_output(
            ["git", "hash-object", meeting_ask_service.__file__], text=True,
        ).strip(),
        "mode": "evidence-only" if args.evidence_only else "configured-model",
        "provider": settings.ai_provider,
        "model": settings.ai_model,
        "meetingEventCounts": {key: len(value["events"]) for key, value in meetings.items()},
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-only", action="store_true")
    parser.add_argument("--case", action="append", help="Run only this case, e.g. Q01")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run(args))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
