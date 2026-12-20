#!/usr/bin/env python3
"""Opt-in, redacted development-set intent baseline for V1_053."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVICE_ROOT))

from app.config import Settings  # noqa: E402
from app.nvidia import NvidiaAuthError, NvidiaModelProvider  # noqa: E402
from app.rag.dispatcher import (  # noqa: E402
    INTENT_CLASSIFIER_SYSTEM_PROMPT,
    IntentClassificationOutput,
    build_bounded_classifier_context,
    match_deterministic_intent,
    response_mode_for_intent,
)

FIXTURE = SERVICE_ROOT / "tests/eval/agent_quality_dev.json"


async def evaluate(*, live: bool) -> dict[str, object]:
    cases = json.loads(FIXTURE.read_text())["cases"]
    settings = Settings(_env_file=None)
    rows: list[dict[str, object]] = []

    async def run_cases(provider: NvidiaModelProvider | None) -> None:
        auth_blocked = False
        for case in cases:
            row: dict[str, object] = {
                "id": case["id"],
                "category": case["category"],
                "expected_intent": case["expected_intent"],
            }
            if case.get("attachment_count"):
                row["status"] = "requires_browser_attachment_trace"
                rows.append(row)
                continue

            deterministic = match_deterministic_intent(case["input"])
            if deterministic is not None:
                intent, mode, _ = deterministic
                row.update(
                    status="measured",
                    path="deterministic",
                    predicted_intent=intent.value,
                    predicted_response_mode=mode.value,
                    correct=intent.value == case["expected_intent"],
                    provider_calls=0,
                )
            elif provider is None:
                row["status"] = "requires_live_classifier"
            elif auth_blocked:
                row["status"] = "blocked_by_provider_auth"
            else:
                started = time.perf_counter()
                try:
                    result = await provider.generate_structured(
                        messages=build_bounded_classifier_context(
                            case["input"], case.get("history", [])
                        ),
                        response_model=IntentClassificationOutput,
                        model=settings.INTENT_CLASSIFIER_MODEL,
                        temperature=0.0,
                        max_tokens=512,
                        json_schema_name="intent_classification",
                    )
                    row.update(
                        status="measured",
                        path="model",
                        predicted_intent=result.intent.value,
                        predicted_response_mode=response_mode_for_intent(result.intent).value,
                        correct=result.intent.value == case["expected_intent"],
                        provider_calls=1,
                        usage=provider.last_structured_usage,
                    )
                except Exception as exc:
                    row.update(status="provider_error", error_type=type(exc).__name__)
                    if isinstance(exc, NvidiaAuthError):
                        row["provider_status_code"] = exc.status_code
                        auth_blocked = True
                row["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
            rows.append(row)

    if live:
        if not settings.NVIDIA_API_KEY:
            raise SystemExit("NVIDIA_API_KEY is required for --live")
        async with NvidiaModelProvider.from_settings(settings) as provider:
            await run_cases(provider)
    else:
        await run_cases(None)

    measured = [row for row in rows if row["status"] == "measured"]
    correct = sum(row["correct"] for row in measured)
    return {
        "fixture_version": "1.0",
        "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        "prompt_sha256": hashlib.sha256(
            INTENT_CLASSIFIER_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest(),
        "live_provider": live,
        "classifier_model": settings.INTENT_CLASSIFIER_MODEL if live else None,
        "total": len(rows),
        "measured": len(measured),
        "correct": correct,
        "text_routing_accuracy": (
            round(correct / len(measured), 4)
            if live and len(measured) == sum(not case.get("attachment_count") for case in cases)
            else None
        ),
        "deterministic_correct": sum(
            row["correct"] for row in measured if row.get("path") == "deterministic"
        ),
        "status_counts": dict(Counter(str(row["status"]) for row in rows)),
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="Call the configured NVIDIA classifier (paid opt-in)"
    )
    args = parser.parse_args()
    print(json.dumps(asyncio.run(evaluate(live=args.live)), indent=2))


if __name__ == "__main__":
    main()
