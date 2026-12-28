"""Characterization tests for stream_chat SSE ordering, quirks, replay, and temp mode (V1_055 Phase 2)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient

import app.chat.router as chat_router
from app.ai_client import AiServiceError
from tests.conftest import KnowledgeTestHarness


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
    )
    return {"Authorization": f"Bearer {token}"}


def test_chat_router_reexports() -> None:
    """Protect symbols imported directly by existing backend tests."""
    assert hasattr(chat_router, "_extract_usage_dict")
    assert hasattr(chat_router, "stream_chat")
    assert hasattr(chat_router, "get_db_pool")
    assert hasattr(chat_router, "ConversationRepository")
    assert hasattr(chat_router, "TokenUsageRepository")


@pytest.mark.asyncio
async def test_live_sse_consumes_usage_strips_metadata_and_replay_differs_as_baseline(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """Pin exact live SSE event order, internal-only usage consumption, and replay quirks."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    req_id = f"req-{uuid.uuid4().hex}"
    item_id = str(uuid.uuid4())
    knowledge_harness.ai_client.chat_events = [
        {"event": "intent", "data": {"intent": "memory_question", "response_mode": "rag", "show_progress": True, "extra_drop": "x"}},
        {"event": "status", "data": {"stage": "retrieving", "message": "Searching notes"}},
        {"event": "token", "data": {"token": "Hello "}},
        {"event": "token", "data": {"token": "Atlas."}},
        {"event": "citation", "data": {"item_id": item_id, "title": "Atlas"}},
        {"event": "usage", "data": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": {"pipeline_version": "kf", "outcome": "ANSWERED"},
                "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
            },
        },
    ]

    resp = await client.post(
        "/api/v1/chat",
        headers={**headers, "Idempotency-Key": req_id, "X-Request-Id": req_id},
        json={"query": "What is Atlas?", "client_request_id": req_id},
    )
    assert resp.status_code == 200
    assert resp.headers.get("x-request-id") == req_id

    events = _parse_sse(resp.text)
    names = [name for name, _ in events]
    assert names == ["conversation", "intent", "status", "token", "token", "citation", "done"]
    assert "usage" not in names
    assert "extra_drop" not in events[1][1]
    done_payload = events[-1][1]
    assert "usage" not in done_payload
    assert "retrieval_metadata" not in done_payload
    assert done_payload["request_id"] == req_id
    conv_id = events[0][1]["conversation_id"]

    # Replay quirk (documented in V1_055): omits X-Request-Id header and includes retrieval_metadata on done.
    replay = await client.post(
        "/api/v1/chat",
        headers={**headers, "Idempotency-Key": req_id},
        json={"conversation_id": conv_id, "query": "What is Atlas?", "client_request_id": req_id},
    )
    assert replay.status_code == 200
    assert replay.headers.get("x-request-id") is None
    replay_events = _parse_sse(replay.text)
    assert replay_events[-1][0] == "done"
    assert replay_events[-1][1]["replayed"] is True
    assert "retrieval_metadata" in replay_events[-1][1]


@pytest.mark.asyncio
async def test_stream_error_suppresses_trailing_tokens_and_emits_done_with_null_request_id_quirk(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After an error event, trailing token/citation are dropped; exception paths emit done(request_id=None)."""
    headers = _auth_headers(knowledge_harness, seeded_user)

    knowledge_harness.ai_client.chat_events = [
        {"event": "error", "data": {"code": "RATE_LIMITED", "message": "Slow down", "retryable": True}},
        {"event": "token", "data": {"token": "SHOULD_NOT_APPEAR"}},
        {"event": "citation", "data": {"item_id": str(uuid.uuid4())}},
        {"event": "done", "data": {"finish_reason": "error"}},
    ]
    r1 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Trigger rate limit"},
    )
    assert r1.status_code == 200
    names1 = [name for name, _ in _parse_sse(r1.text)]
    assert names1 == ["conversation", "error", "done"]

    # Unexpected exception mid-stream -> CHAT_STREAM_ERROR + done with request_id=None quirk.
    async def _explode(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "status", "data": {"stage": "retrieving", "message": "Working"}}
        raise RuntimeError("boom internal secret traceback")

    monkeypatch.setattr(knowledge_harness.ai_client, "stream_rag_chat", _explode)
    r2 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Trigger crash"},
    )
    assert r2.status_code == 200
    events2 = _parse_sse(r2.text)
    assert [n for n, _ in events2] == ["conversation", "status", "error", "done"]
    assert events2[2][1]["code"] == "CHAT_STREAM_ERROR"
    assert "boom internal secret" not in json.dumps(events2[2][1])
    assert events2[3][1]["request_id"] is None

    # AI_STREAM_TIMEOUT -> propagates code + done with request_id=None quirk.
    async def _timeout(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        raise AiServiceError("timed out", status_code=504, code="AI_STREAM_TIMEOUT")
        yield {}  # pragma: no cover

    monkeypatch.setattr(knowledge_harness.ai_client, "stream_rag_chat", _timeout)
    r3 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Trigger timeout"},
    )
    assert r3.status_code == 200
    events3 = _parse_sse(r3.text)
    assert [n for n, _ in events3] == ["conversation", "error", "done"]
    assert events3[1][1]["code"] == "AI_STREAM_TIMEOUT"
    assert events3[2][1]["request_id"] is None


@pytest.mark.asyncio
async def test_missing_done_emits_fallback_and_outside_notes_clears_persisted_citations(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """Missing upstream done emits synthetic done; outside_notes clears persisted citations."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Partial answer"}},
        {"event": "citation", "data": {"item_id": str(uuid.uuid4()), "title": "Leak?"}},
    ]
    r1 = await client.post("/api/v1/chat", headers=headers, json={"query": "No done"})
    assert r1.status_code == 200
    events1 = _parse_sse(r1.text)
    assert events1[-1][0] == "done"

    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "General info"}},
        {"event": "citation", "data": {"item_id": str(uuid.uuid4()), "title": "Dropped on persist"}},
        {"event": "done", "data": {"finish_reason": "stop", "outside_notes": True}},
    ]
    r2 = await client.post("/api/v1/chat", headers=headers, json={"query": "Outside notes"})
    assert r2.status_code == 200
    events2 = _parse_sse(r2.text)
    conv_id = events2[0][1]["conversation_id"]
    async with db_pool.acquire() as conn:
        raw_citations = await conn.fetchval(
            "SELECT citations FROM conversation_messages WHERE conversation_id = $1 AND role = 'assistant';",
            uuid.UUID(conv_id),
        )
    parsed = json.loads(raw_citations) if isinstance(raw_citations, str) else raw_citations
    assert parsed == []


@pytest.mark.asyncio
async def test_temporary_chat_skips_conversation_persistence_but_records_token_usage(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """Temporary chat emits no conversation event, writes zero conversations, yet records token usage."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Ephemeral answer."}},
        {"event": "done", "data": {"finish_reason": "stop", "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}}},
    ]
    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Secret temp question", "temporary": True},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert "conversation" not in [n for n, _ in events]
    assert events[-1][0] == "done"

    async with db_pool.acquire() as conn:
        conv_count = await conn.fetchval(
            "SELECT COUNT(*) FROM conversations WHERE workspace_id = $1;",
            seeded_user["workspace_id"],
        )
        token_sum = await conn.fetchval(
            "SELECT COALESCE(SUM(total_tokens), 0) FROM daily_ai_token_usage WHERE user_id = $1;",
            seeded_user["user_id"],
        )
    assert conv_count == 0
    assert token_sum == 18
