"""PG 18 integration tests for Phase 11 Stage 11.2 token accounting and redacted telemetry."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from wikime_db.repositories import TokenUsageRepository

from tests.conftest import KnowledgeTestHarness, create_user_with_workspace


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_str = "{}"
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_str = line[5:].strip()
        events.append((event_name, json.loads(data_str)))
    return events


def _auth_headers(harness: KnowledgeTestHarness, user: dict[str, Any]) -> dict[str, str]:
    token = harness.issue_token(
        user_id=user["user_id"],
        email=user["email"],
        org_id=user["org_id"],
        workspace_id=user["workspace_id"],
        role=str(user.get("role", "owner")),
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_v2_retry_repair_request_count_and_tokens_attributed_to_exact_user_and_sanitized(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    caplog: pytest.LogCaptureFixture,
) -> None:
    other_user = await create_user_with_workspace(
        db_pool,
        email="other-user@wikime.dev",
        display_name="Other User",
    )
    headers = _auth_headers(knowledge_harness, seeded_user)
    usage_repo = TokenUsageRepository(db_pool)
    today = datetime.now(UTC).date()

    private_sentinels = [
        "PRIVATE_QUERY_TEXT_SECRET_001",
        "PRIVATE_NOTE_SNIPPET_SECRET_002",
        "PRIVATE_DRAFT_PROSE_SECRET_003",
        "PRIVATE_SYSTEM_PROMPT_SECRET_004",
        "PRIVATE_COT_REASONING_SECRET_005",
    ]
    build_id = str(uuid.uuid4())
    req_id = "v2-req-accounting-1"

    usage_payload: dict[str, Any] = {
        "prompt_tokens": 920,
        "completion_tokens": 230,
        "total_tokens": 1150,
        "usage_source": "mixed",
        "request_count": 6,
        "call_count": 6,
        "retry_or_repair_count": 2,
        "by_stage": {
            "planner": {
                "prompt_tokens": 180,
                "completion_tokens": 45,
                "total_tokens": 225,
                "usage_source": "provider",
                "call_count": 2,
                "request_count": 2,
                "retry_or_repair_count": 1,
                "models": ["nvidia/nemotron-3.5-super-vl-120b-a12b"],
            },
            "assessor": {
                "prompt_tokens": 210,
                "completion_tokens": 40,
                "total_tokens": 250,
                "usage_source": "provider",
                "call_count": 1,
                "request_count": 1,
                "retry_or_repair_count": 0,
            },
            "composer": {
                "prompt_tokens": 170,
                "completion_tokens": 55,
                "total_tokens": 225,
                "usage_source": "provider",
                "call_count": 1,
                "request_count": 1,
                "retry_or_repair_count": 0,
            },
            "repair": {
                "prompt_tokens": 190,
                "completion_tokens": 50,
                "total_tokens": 240,
                "usage_source": "estimated",
                "call_count": 1,
                "request_count": 1,
                "retry_or_repair_count": 1,
            },
            "verifier": {
                "prompt_tokens": 170,
                "completion_tokens": 40,
                "total_tokens": 210,
                "usage_source": "provider",
                "call_count": 1,
                "request_count": 1,
                "retry_or_repair_count": 0,
            },
            # Unknown/unallowlisted stage must be dropped by sanitization
            "secret_stage": {"prompt_tokens": 999, "completion_tokens": 999, "total_tokens": 1998},
        },
    }
    raw_v2_diagnostics: dict[str, Any] = {
        "request_id": req_id,
        "workspace_id": str(seeded_user["workspace_id"]),
        "user_id": str(seeded_user["user_id"]),
        "pipeline_version": "v2",
        "stage_durations_ms": {
            "understanding": 120.5,
            "retrieving": 85.2,
            "checking_evidence": 110.0,
            "generating": 210.4,
            "verifying": 140.1,
            "repair": 195.8,
            "total": 862.0,
            "prompt": 9999.0,  # nested sensitive key must be stripped
        },
        "model_versions": {
            "planner": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "note": private_sentinels[1],
        },
        "prompt_versions": {"query_planner": "v2.0", "answer_verifier": "v2.0"},
        "candidate_counts": {"dense_hits": 14, "rerank_passed": 3, "snippet": 42},
        "coverage": {
            "covered_subquestions": 1,
            "total_subquestions": 1,
            "outcome": "supported",
            "question": private_sentinels[0],
        },
        "build_ids": [build_id],
        "repair_counts": {"planner_repairs": 1, "verifier_repairs": 1, "total_repairs": 2},
        # Top-level private keys that MUST be stripped by backend sanitization
        "query": private_sentinels[0],
        "note": private_sentinels[1],
        "draft": private_sentinels[2],
        "prose": private_sentinels[2],
        "prompt": private_sentinels[3],
        "reasoning": private_sentinels[4],
    }

    knowledge_harness.ai_client.chat_events = [
        {"event": "status", "data": {"stage": "verifying", "message": "Verifying answer..."}},
        {"event": "token", "data": {"token": f"Verified reply referencing {private_sentinels[2]} [E1]."}},
        {
            "event": "citation",
            "data": {
                "item_id": str(uuid.uuid4()),
                "source_revision_id": str(uuid.uuid4()),
                "chunk_index": 0,
                "title": "Internal Spec",
                "filename": "spec.md",
                "snippet": private_sentinels[1],
            },
        },
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": {
                    "pipeline_version": "v2",
                    "snapshot_checked_at": "2026-12-14T18:30:00Z",
                    "snapshot_disclaimer": "Snapshot checked.",
                    "verification_status": "approved",
                    "approved_answer": f"Verified reply referencing {private_sentinels[2]} [E1].",
                    "claim_evidence_map": {"c1": []},
                    "outcome": "supported",
                    "prompt_versions": {"answer_verifier": "v2.0"},
                    "v2_diagnostics": raw_v2_diagnostics,
                },
                "usage": usage_payload,
            },
        },
    ]

    with caplog.at_level(logging.DEBUG):
        resp = await client.post(
            "/api/v1/chat",
            headers=headers,
            json={
                "query": f"Find {private_sentinels[0]}",
                "client_request_id": req_id,
            },
        )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert events[-1][0] == "done"
    assert "usage" not in events[-1][1]
    conv_id = events[-1][1]["conversation_id"]
    msg_id = events[-1][1]["message_id"]

    # 1. TokenUsageRepository attributes all 6 model requests and exact tokens to auth.user_id only
    owner_rows = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert len(owner_rows) == 1
    assert owner_rows[0]["prompt_tokens"] == 920
    assert owner_rows[0]["completion_tokens"] == 230
    assert owner_rows[0]["total_tokens"] == 1150
    assert owner_rows[0]["request_count"] == 6

    other_rows = await usage_repo.get_daily_usage(
        user_id=other_user["user_id"], start_date=today, end_date=today
    )
    assert other_rows == []

    # 2. Public /usage/tokens endpoint reflects multi-call request_count = 6
    usage_resp = await client.get("/api/v1/usage/tokens?days=7", headers=headers)
    assert usage_resp.status_code == 200
    usage_json = usage_resp.json()
    assert usage_json["total_tokens"] == 1150
    assert usage_json["total_requests"] == 6

    # 3. Persisted retrieval_metadata keeps usage_source, by_stage, and sanitized v2_diagnostics
    async with db_pool.acquire() as conn:
        msg_row = await conn.fetchrow(
            "SELECT retrieval_metadata FROM conversation_messages WHERE id = $1;",
            uuid.UUID(msg_id),
        )
    assert msg_row is not None
    persisted_meta = json.loads(msg_row["retrieval_metadata"])
    assert persisted_meta["usage_source"] == "mixed"
    assert set(persisted_meta["by_stage"].keys()) == {
        "planner",
        "assessor",
        "composer",
        "repair",
        "verifier",
    }
    assert persisted_meta["by_stage"]["planner"]["request_count"] == 2
    assert persisted_meta["by_stage"]["repair"]["retry_or_repair_count"] == 1

    persisted_diag = persisted_meta["v2_diagnostics"]
    assert persisted_diag["build_ids"] == [build_id]
    assert persisted_diag["repair_counts"] == {
        "planner_repairs": 1,
        "verifier_repairs": 1,
        "total_repairs": 2,
    }
    assert persisted_diag["coverage"] == {
        "covered_subquestions": 1,
        "total_subquestions": 1,
        "outcome": "supported",
    }
    assert "prompt" not in persisted_diag["stage_durations_ms"]
    assert "note" not in persisted_diag["model_versions"]
    assert "snippet" not in persisted_diag["candidate_counts"]
    for forbidden in ("query", "note", "draft", "prose", "prompt", "reasoning"):
        assert forbidden not in persisted_diag

    # 4. Idempotent replay does NOT double-count request_count or tokens
    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": f"Find {private_sentinels[0]}",
            "client_request_id": req_id,
        },
    )
    assert replay_resp.status_code == 200
    owner_rows_after = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert owner_rows_after[0]["request_count"] == 6
    assert owner_rows_after[0]["total_tokens"] == 1150

    # 5. Zero private sentinel strings in logs
    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    for sentinel in private_sentinels:
        assert sentinel not in log_blob


@pytest.mark.asyncio
async def test_temporary_chat_persists_zero_messages_while_accounting_multi_call_usage(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    caplog: pytest.LogCaptureFixture,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    usage_repo = TokenUsageRepository(db_pool)
    today = datetime.now(UTC).date()
    temp_secret_query = "TEMPORARY_PRIVATE_QUERY_999"
    temp_secret_draft = "TEMPORARY_PRIVATE_DRAFT_888"

    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": f"Temp answer {temp_secret_draft} [E1]."}},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": {
                    "pipeline_version": "v2",
                    "v2_diagnostics": {
                        "pipeline_version": "v2",
                        "stage_durations_ms": {"total": 412.5},
                        "query": temp_secret_query,
                        "draft": temp_secret_draft,
                    },
                },
                "usage": {
                    "prompt_tokens": 640,
                    "completion_tokens": 160,
                    "total_tokens": 800,
                    "usage_source": "provider",
                    "request_count": 5,
                },
            },
        },
    ]

    with caplog.at_level(logging.DEBUG):
        resp = await client.post(
            "/api/v1/chat",
            headers=headers,
            json={"query": temp_secret_query, "temporary": True},
        )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert [name for name, _ in events] == ["token", "done"]
    assert events[-1][1]["conversation_id"] is None
    assert events[-1][1]["message_id"] is None
    assert "usage" not in events[-1][1]

    # Zero conversation or message persistence for temporary=True
    async with db_pool.acquire() as conn:
        conv_count = await conn.fetchval("SELECT COUNT(*) FROM conversations;")
        msg_count = await conn.fetchval("SELECT COUNT(*) FROM conversation_messages;")
        event_rows = await conn.fetch(
            "SELECT prompt_tokens, completion_tokens, total_tokens FROM ai_token_usage_events WHERE user_id = $1;",
            seeded_user["user_id"],
        )
    assert conv_count == 0
    assert msg_count == 0
    assert len(event_rows) == 1
    assert event_rows[0]["prompt_tokens"] == 640
    assert event_rows[0]["completion_tokens"] == 160
    assert event_rows[0]["total_tokens"] == 800

    daily_rows = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert len(daily_rows) == 1
    assert daily_rows[0]["request_count"] == 5
    assert daily_rows[0]["total_tokens"] == 800

    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    assert temp_secret_query not in log_blob
    assert temp_secret_draft not in log_blob


@pytest.mark.asyncio
async def test_error_diagnostics_and_request_count_floor_never_leak_private_text(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    caplog: pytest.LogCaptureFixture,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    usage_repo = TokenUsageRepository(db_pool)
    today = datetime.now(UTC).date()
    private_err_query = "ERR_PRIVATE_QUERY_ABC"
    private_err_reasoning = "ERR_PRIVATE_REASONING_DEF"
    private_err_note = "ERR_PRIVATE_NOTE_GHI"

    knowledge_harness.ai_client.chat_events = [
        {
            "event": "error",
            "data": {
                "code": "VERIFICATION_FAILED",
                "message": "Unable to verify a grounded answer from your saved knowledge.",
                "retryable": True,
            },
        },
        {
            "event": "done",
            "data": {
                "finish_reason": "error",
                "retrieval_metadata": {
                    "pipeline_version": "v2",
                    "error_code": "VERIFICATION_FAILED",
                    "v2_diagnostics": {
                        "pipeline_version": "v2",
                        "error_code": "VERIFICATION_FAILED",
                        "stage_durations_ms": {"verifying": 95.0, "total": 310.0},
                        "repair_counts": {"verifier_repairs": 1},
                        "query": private_err_query,
                        "reasoning": private_err_reasoning,
                        "note": private_err_note,
                    },
                },
                "usage": {
                    "prompt_tokens": 300,
                    "completion_tokens": 0,
                    "total_tokens": 300,
                    "usage_source": "estimated",
                    "request_count": 0,  # router must clamp request_increment >= 1
                },
            },
        },
    ]

    with caplog.at_level(logging.DEBUG):
        resp = await client.post(
            "/api/v1/chat",
            headers=headers,
            json={
                "query": private_err_query,
                "client_request_id": "v2-err-telemetry-1",
            },
        )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert [name for name, _ in events] == ["conversation", "error", "done"]
    msg_id = events[-1][1]["message_id"]

    rows = await usage_repo.get_daily_usage(
        user_id=seeded_user["user_id"], start_date=today, end_date=today
    )
    assert len(rows) == 1
    assert rows[0]["request_count"] == 1
    assert rows[0]["total_tokens"] == 300

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT retrieval_metadata FROM conversation_messages WHERE id = $1;",
            uuid.UUID(msg_id),
        )
    assert row is not None
    meta = json.loads(row["retrieval_metadata"])
    assert meta["usage_source"] == "estimated"
    diag = meta["v2_diagnostics"]
    assert diag["error_code"] == "VERIFICATION_FAILED"
    assert diag["stage_durations_ms"] == {"verifying": 95.0, "total": 310.0}
    assert "query" not in diag
    assert "reasoning" not in diag
    assert "note" not in diag

    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    assert private_err_query not in log_blob
    assert private_err_reasoning not in log_blob
    assert private_err_note not in log_blob
