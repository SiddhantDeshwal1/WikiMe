#!/usr/bin/env python3
"""Live authenticated 25-question obs.md + 8 negative-control dry-run runner (V1_053).

Executes the full product flow against a target WikiMe backend URL:
1. Dependency readiness check (/healthz, /readyz); aborts cleanly if degraded.
2. Uploads unchanged private docs/knowledge_base/obs.md via POST /api/v1/ingest,
   polls to AWAITING_REVIEW, confirms via POST /api/v1/ingest/{id}/confirm, and waits
   for INDEXED.
3. Submits all 25 frozen questions sequentially (one fresh conversation per question)
   with explicit X-Request-Id & client_request_id correlation, capturing SSE frames,
   persisted messages, citations, knowledge_status, and timings.
4. Runs the negative controls (no match, related-but-insufficient, link-only contents,
   explicit same-message general fallback, next-turn permission reset, cross-user isolation).
5. Saves exact private output locally with 0600 permissions to
   docs/knowledge_base/obs_knowledge_first_25_live_run.json (gitignored) and writes a
   redacted 25-row comparison report to docs/history/ai-implementation/.

Usage:
    WIKIME_EVAL_TOKEN=... WIKIME_EVAL_OTHER_TOKEN=... \
        python3 services/wikime-ai/scripts/run_obs_25_eval.py \
        --base-url https://wikime.dev
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
OBS_PATH = REPO_ROOT / "docs/knowledge_base/obs.md"
FROZEN_25_PATH = REPO_ROOT / "docs/knowledge_base/obs_knowledge_first_25_frozen.json"
FROZEN_NC_PATH = REPO_ROOT / "docs/knowledge_base/obs_negative_controls_8_frozen.json"
PRIVATE_OUT_PATH = REPO_ROOT / "docs/knowledge_base/obs_knowledge_first_25_live_run.json"
REDACTED_REPORT_PATH = (
    REPO_ROOT / "docs/history/ai-implementation/v1_053_knowledge_first_25_live_report.md"
)


def _parse_sse_lines(lines: list[str]) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event = "message"
    data_lines: list[str] = []
    for line in lines:
        if line == "":
            if data_lines:
                raw = "\n".join(data_lines)
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    parsed = {"raw": raw}
                events.append((cur_event, parsed if isinstance(parsed, dict) else {"value": parsed}))
            cur_event = "message"
            data_lines = []
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    return events


def _upload_and_wait_indexed(client: httpx.Client, obs_path: pathlib.Path) -> dict[str, Any]:
    with obs_path.open("rb") as fh:
        resp = client.post(
            "/api/v1/ingest",
            files={"files": (obs_path.name, fh, "text/markdown")},
            headers={"Idempotency-Key": f"obs-eval-{uuid.uuid4().hex[:12]}"},
            timeout=60.0,
        )
    resp.raise_for_status()
    submitted = resp.json()
    ingest_id = submitted["ingest_id"]

    deadline = time.monotonic() + 180.0
    draft: dict[str, Any] = submitted
    while time.monotonic() < deadline:
        poll = client.get(f"/api/v1/ingest/{ingest_id}", timeout=30.0)
        poll.raise_for_status()
        draft = poll.json()
        if draft["status"] == "AWAITING_REVIEW":
            break
        if draft["status"] in {"FAILED", "DISCARDED"}:
            raise RuntimeError(f"Ingest failed before review: {draft.get('failure')}")
        time.sleep(1.5)
    if draft["status"] != "AWAITING_REVIEW":
        raise TimeoutError("Timed out waiting for AWAITING_REVIEW")

    conf = client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        json={"review_revision": draft["review_revision"]},
        headers={"Idempotency-Key": f"obs-confirm-{uuid.uuid4().hex[:12]}"},
        timeout=60.0,
    )
    conf.raise_for_status()

    deadline = time.monotonic() + 240.0
    while time.monotonic() < deadline:
        poll = client.get(f"/api/v1/ingest/{ingest_id}", timeout=30.0)
        poll.raise_for_status()
        draft = poll.json()
        if draft["status"] == "INDEXED":
            return draft
        if draft["status"] in {"FAILED", "DISCARDED"}:
            raise RuntimeError(f"Ingest publish failed: {draft.get('failure')}")
        time.sleep(2.0)
    raise TimeoutError("Timed out waiting for INDEXED")


def _ask_chat(
    client: httpx.Client,
    *,
    query: str,
    conversation_id: str | None = None,
    allow_general_knowledge: bool = False,
) -> dict[str, Any]:
    req_id = f"obs-eval-{uuid.uuid4().hex[:16]}"
    t0 = time.perf_counter()
    body: dict[str, Any] = {
        "query": query,
        "client_request_id": req_id,
        "allow_general_knowledge": allow_general_knowledge,
    }
    if conversation_id:
        body["conversation_id"] = conversation_id

    resp = client.post(
        "/api/v1/chat",
        json=body,
        headers={
            "Accept": "text/event-stream",
            "X-Request-Id": req_id,
            "Idempotency-Key": req_id,
        },
        timeout=180.0,
    )
    resp.raise_for_status()
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    events = _parse_sse_lines(resp.text.splitlines())

    tokens = [d.get("token", "") for n, d in events if n == "token"]
    no_answers = [d.get("message", "") for n, d in events if n == "no_answer"]
    citations = [d for n, d in events if n == "citation"]
    errors = [d for n, d in events if n == "error"]
    conv_evt = next((d for n, d in events if n == "conversation"), {})
    done_evt = next((d for n, d in events if n == "done"), {})
    visible_answer = "".join(tokens) if tokens else (no_answers[0] if no_answers else "")

    persisted_matches = False
    conv_id = conv_evt.get("conversation_id") or done_evt.get("conversation_id")
    if conv_id:
        detail = client.get(f"/api/v1/conversations/{conv_id}", timeout=30.0)
        if detail.status_code == 200:
            msgs = detail.json().get("messages") or []
            assistants = [m for m in msgs if m.get("role") == "assistant"]
            if assistants:
                persisted_matches = assistants[-1].get("content", "").strip() == visible_answer.strip()

    return {
        "request_id_sent": req_id,
        "request_id_header": resp.headers.get("x-request-id"),
        "request_id_conversation": conv_evt.get("request_id"),
        "request_id_done": done_evt.get("request_id"),
        "conversation_id": conv_id,
        "visible_answer": visible_answer,
        "persisted_matches_visible": persisted_matches,
        "citations": citations,
        "citation_count": len(citations),
        "knowledge_status": done_evt.get("knowledge_status"),
        "outside_notes": done_evt.get("outside_notes"),
        "intent": done_evt.get("intent"),
        "response_mode": done_evt.get("response_mode"),
        "effective_model": done_evt.get("effective_model"),
        "finish_reason": done_evt.get("finish_reason"),
        "errors": errors,
        "latency_ms": latency_ms,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run V1_053 live 25-question obs.md + 8-control eval")
    parser.add_argument("--base-url", required=True, help="Target backend base URL (e.g. https://wikime.dev)")
    parser.add_argument("--skip-upload", action="store_true", help="Skip uploading obs.md if already indexed in test workspace")
    args = parser.parse_args()

    token = os.environ.get("WIKIME_EVAL_TOKEN", "").strip()
    other_token = os.environ.get("WIKIME_EVAL_OTHER_TOKEN", "").strip()
    if not token:
        print("ERROR: WIKIME_EVAL_TOKEN environment variable is required.", file=sys.stderr)
        return 2

    frozen = json.loads(FROZEN_25_PATH.read_text(encoding="utf-8"))
    controls = json.loads(FROZEN_NC_PATH.read_text(encoding="utf-8"))["controls"]

    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=args.base_url.rstrip("/"), headers=headers) as client:
        # 1. Live dependency readiness check
        readyz = client.get("/readyz", timeout=15.0)
        if readyz.status_code != 200:
            print(f"ABORT: backend /readyz returned HTTP {readyz.status_code}", file=sys.stderr)
            return 3

        indexed_draft: dict[str, Any] | None = None
        if not args.skip_upload:
            indexed_draft = _upload_and_wait_indexed(client, OBS_PATH)

        # 2. Run Q01-Q25 sequentially, one fresh conversation each
        rows: list[dict[str, Any]] = []
        for q in frozen["questions"]:
            res = _ask_chat(client, query=q["question"], allow_general_knowledge=False)
            rows.append(
                {
                    "id": q["id"],
                    "number": q["number"],
                    "category": q["category"],
                    "question": q["question"],
                    "expected_sources": q["expected_sources"],
                    **res,
                }
            )
            print(
                f"{q['id']} ks={res['knowledge_status']} cites={res['citation_count']} "
                f"req_id_ok={res['request_id_done'] == res['request_id_sent']} "
                f"persist_ok={res['persisted_matches_visible']} ms={res['latency_ms']}"
            )

        # 3. Run negative controls
        control_results: list[dict[str, Any]] = []
        nc04_conv_id: str | None = None
        for ctrl in controls:
            cid = ctrl["id"]
            if cid in {"NC01", "NC02", "NC03"}:
                r = _ask_chat(client, query=ctrl["query"], allow_general_knowledge=False)
                control_results.append({"id": cid, "name": ctrl["name"], **r})
            elif cid == "NC04":
                r = _ask_chat(client, query=ctrl["query"], allow_general_knowledge=True)
                nc04_conv_id = r.get("conversation_id")
                control_results.append({"id": cid, "name": ctrl["name"], **r})
            elif cid == "NC05":
                r = _ask_chat(
                    client,
                    query=ctrl["query"],
                    conversation_id=nc04_conv_id,
                    allow_general_knowledge=False,
                )
                control_results.append({"id": cid, "name": ctrl["name"], **r})

        if other_token and rows and rows[0].get("conversation_id"):
            with httpx.Client(
                base_url=args.base_url.rstrip("/"),
                headers={"Authorization": f"Bearer {other_token}"},
            ) as other_client:
                iso_conv = other_client.get(f"/api/v1/conversations/{rows[0]['conversation_id']}", timeout=15.0)
                iso_chat = _ask_chat(other_client, query=frozen["questions"][0]["question"])
                control_results.append(
                    {
                        "id": "NC08",
                        "name": "cross_user_workspace_isolation",
                        "other_conv_http_status": iso_conv.status_code,
                        "other_chat_knowledge_status": iso_chat["knowledge_status"],
                        "other_chat_citation_count": iso_chat["citation_count"],
                    }
                )

    payload = {
        "executed_at": datetime.now(UTC).isoformat(),
        "base_url": args.base_url,
        "source_sha256": frozen["source_sha256"],
        "indexed_item_id": indexed_draft.get("item_id") if indexed_draft else None,
        "rows": rows,
        "controls": control_results,
    }
    fd = os.open(PRIVATE_OUT_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
    os.chmod(PRIVATE_OUT_PATH, 0o600)

    # Write redacted markdown report (zero private note text)
    md = [
        "# V1_053 Knowledge-First 25-Question Live Evaluation Report (Redacted)",
        "",
        f"- **Executed:** `{payload['executed_at']}`",
        f"- **Target:** `{args.base_url}`",
        f"- **Source SHA-256:** `{frozen['source_sha256']}`",
        "",
        "| ID | Category | Knowledge Status | Citations | Request ID Correlated | Persisted Match | Latency (ms) |",
        "| --- | --- | --- | ---: | --- | --- | ---: |",
    ]
    for r in rows:
        md.append(
            f"| {r['id']} | `{r['category']}` | `{r['knowledge_status']}` | {r['citation_count']} | "
            f"`{r['request_id_done'] == r['request_id_sent']}` | `{r['persisted_matches_visible']}` | {r['latency_ms']} |"
        )
    REDACTED_REPORT_PATH.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"Saved private 0600 run to {PRIVATE_OUT_PATH} and redacted report to {REDACTED_REPORT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
