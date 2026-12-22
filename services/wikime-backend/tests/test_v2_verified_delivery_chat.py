"""Integration tests for Phase 10 Stage 10.3 verified chat delivery, error taxonomy, interrupted delivery, and replay."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient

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
        role=str(user.get("role", "owner")),
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_verified_delivery_persists_evidence_map_atomically_and_replays_cleanly(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    item_id = str(uuid.uuid4())
    rev_id = str(uuid.uuid4())
    disclaimer = "Answer grounded in your checked knowledge snapshot as of 2026-12-14T18:00:00Z."
    citation_payload = {
        "item_id": item_id,
        "source_revision_id": rev_id,
        "chunk_index": 0,
        "title": "PostgreSQL 18 Cutover",
        "filename": "pg18.md",
        "snippet": "Production runs on Neon PostgreSQL 18.7.",
        "similarity": 0.96,
    }
    claim_evidence_map = {
        "c1": [
            {
                "evidence_id": "ev-pg18-1",
                "item_id": item_id,
                "source_revision_id": rev_id,
                "char_start": 0,
                "char_end": 39,
                "quote": "Production runs on Neon PostgreSQL 18.7.",
            }
        ]
    }
    verified_metadata = {
        "pipeline_version": "v2",
        "snapshot_checked_at": "2026-12-14T18:00:00Z",
        "snapshot_disclaimer": f"  {disclaimer}  ",
        "verification_status": "VERIFIED",
        "approved_answer": "Production runs on Neon PostgreSQL 18.7.",
        "claim_evidence_map": claim_evidence_map,
        "outcome": "ANSWERED",
        "prompt_versions": {"composer": "v2.1", "verifier": "v2.0"},
    }

    knowledge_harness.ai_client.chat_events = [
        {"event": "status", "data": {"stage": "checking_evidence", "message": "Checking evidence..."}},
        {"event": "status", "data": {"stage": "verifying", "message": "Verifying answer..."}},
        {"event": "token", "data": {"token": "Production runs on "}},
        {"event": "token", "data": {"token": "Neon PostgreSQL 18.7."}},
        {"event": "citation", "data": citation_payload},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": verified_metadata,
                "usage": {"prompt_tokens": 120, "completion_tokens": 24, "total_tokens": 144},
            },
        },
    ]

    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "Which Postgres version is production on?",
            "client_request_id": "v2-verified-req-1",
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert [name for name, _ in events] == [
        "conversation",
        "status",
        "status",
        "token",
        "token",
        "citation",
        "done",
    ]
    live_done = events[-1][1]
    conv_id = live_done["conversation_id"]
    msg_id = live_done["message_id"]
    assert conv_id is not None
    assert msg_id is not None
    assert live_done["finish_reason"] == "stop"
    assert live_done["snapshot_disclaimer"] == disclaimer

    # Verify atomic PG persistence in conversation_messages and GET /conversations/{id}
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT status, content, citations, retrieval_metadata FROM conversation_messages WHERE id = $1;",
            uuid.UUID(msg_id),
        )
    assert row is not None
    assert row["status"] == "completed"
    assert row["content"] == "Production runs on Neon PostgreSQL 18.7."
    persisted_meta = json.loads(row["retrieval_metadata"])
    assert persisted_meta["pipeline_version"] == "v2"
    assert persisted_meta["snapshot_checked_at"] == "2026-12-14T18:00:00Z"
    assert persisted_meta["snapshot_disclaimer"] == disclaimer
    assert persisted_meta["verification_status"] == "VERIFIED"
    assert persisted_meta["approved_answer"] == "Production runs on Neon PostgreSQL 18.7."
    assert persisted_meta["claim_evidence_map"] == claim_evidence_map
    assert persisted_meta["outcome"] == "ANSWERED"
    assert persisted_meta["prompt_versions"] == {"composer": "v2.1", "verifier": "v2.0"}
    assert persisted_meta["delivery_status"] == "delivered"
    assert persisted_meta["generation_valid"] is True

    detail_resp = await client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
    assert detail_resp.status_code == 200
    assistant_dto = detail_resp.json()["messages"][1]
    assert assistant_dto["status"] == "completed"
    assert assistant_dto["retrieval_metadata"]["claim_evidence_map"] == claim_evidence_map
    assert assistant_dto["retrieval_metadata"]["delivery_status"] == "delivered"

    # Idempotent replay returns saved answer + citations + retrieval_metadata without re-invoking AI
    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Which Postgres version is production on?",
            "client_request_id": "v2-verified-req-1",
        },
    )
    assert replay_resp.status_code == 200
    assert len(knowledge_harness.ai_client.chat_calls) == 1
    replay_events = _parse_sse(replay_resp.text)
    assert [name for name, _ in replay_events] == ["conversation", "token", "citation", "done"]
    assert replay_events[1][1] == {"token": "Production runs on Neon PostgreSQL 18.7."}
    assert replay_events[2][1] == citation_payload
    replay_done = replay_events[3][1]
    assert replay_done["conversation_id"] == conv_id
    assert replay_done["message_id"] == msg_id
    assert replay_done["finish_reason"] == "stop"
    assert replay_done["replayed"] is True
    assert replay_done["delivery_status"] == "delivered"
    assert replay_done["snapshot_disclaimer"] == disclaimer
    assert replay_done["retrieval_metadata"]["claim_evidence_map"] == claim_evidence_map
    assert replay_done["retrieval_metadata"]["approved_answer"] == "Production runs on Neon PostgreSQL 18.7."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "retryable", "stale_reasons", "include_trailing_done"),
    [
        ("KNOWLEDGE_CHANGED", True, ["source_revision_updated"], False),
        ("VERIFICATION_FAILED", False, None, True),
        ("PROVIDER_UNAVAILABLE", True, None, False),
        ("RETRIEVAL_FAILED", True, None, True),
    ],
)
async def test_error_taxonomy_preserved_live_persisted_and_replayed(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    code: str,
    retryable: bool,
    stale_reasons: list[str] | None,
    include_trailing_done: bool,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    error_msg = f"Failure due to {code}."
    error_data: dict[str, Any] = {
        "code": code,
        "message": error_msg,
        "retryable": retryable,
    }
    if stale_reasons is not None:
        error_data["stale_reasons"] = stale_reasons

    events_to_send: list[dict[str, Any]] = [
        {"event": "status", "data": {"stage": "verifying", "message": "Checking sources..."}},
        {"event": "error", "data": error_data},
    ]
    if include_trailing_done:
        events_to_send.append(
            {
                "event": "done",
                "data": {
                    "finish_reason": "error",
                    "retrieval_metadata": {"pipeline_version": "v2"},
                },
            }
        )

    knowledge_harness.ai_client.chat_events = events_to_send
    client_req_id = f"err-req-{code.lower()}"

    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Trigger verified error", "client_request_id": client_req_id},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert [name for name, _ in events] == ["conversation", "status", "error", "done"]
    assert "no_answer" not in [name for name, _ in events]
    assert "token" not in [name for name, _ in events]

    err_evt = events[2][1]
    assert err_evt["code"] == code
    assert err_evt["message"] == error_msg
    assert err_evt["retryable"] is retryable
    if stale_reasons is not None:
        assert err_evt["stale_reasons"] == stale_reasons
    else:
        assert "stale_reasons" not in err_evt

    done_evt = events[3][1]
    assert done_evt["finish_reason"] == "error"
    assert done_evt["error_code"] == code
    conv_id = done_evt["conversation_id"]
    msg_id = done_evt["message_id"]

    # Verify PG persists status="failed" (never "completed" or "no_answer") with exact taxonomy
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT status, content, retrieval_metadata FROM conversation_messages WHERE id = $1;",
            uuid.UUID(msg_id),
        )
    assert row is not None
    assert row["status"] == "failed"
    assert row["content"] == error_msg
    persisted_meta = json.loads(row["retrieval_metadata"])
    assert persisted_meta["error_code"] == code
    assert persisted_meta["retryable"] is retryable
    assert persisted_meta["delivery_status"] == "delivered"
    assert persisted_meta["generation_valid"] is False
    if stale_reasons is not None:
        assert persisted_meta["stale_reasons"] == stale_reasons
    if include_trailing_done:
        assert persisted_meta["pipeline_version"] == "v2"

    # Idempotent replay must preserve exact code, retryable, stale_reasons, and error_code
    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Trigger verified error",
            "client_request_id": client_req_id,
        },
    )
    assert replay_resp.status_code == 200
    assert len(knowledge_harness.ai_client.chat_calls) == 1
    replay_events = _parse_sse(replay_resp.text)
    assert [name for name, _ in replay_events] == ["conversation", "error", "done"]
    assert replay_events[1][1]["code"] == code
    assert replay_events[1][1]["retryable"] is retryable
    if stale_reasons is not None:
        assert replay_events[1][1]["stale_reasons"] == stale_reasons
    assert replay_events[2][1]["finish_reason"] == "error"
    assert replay_events[2][1]["error_code"] == code
    assert replay_events[2][1]["replayed"] is True
    assert replay_events[2][1]["delivery_status"] == "delivered"

    # Failed turn must NOT be counted or forwarded as completed/no_answer assistant history
    knowledge_harness.ai_client.chat_events = [
        {"event": "no_answer", "data": {"message": "Nothing found in your saved knowledge."}},
        {"event": "done", "data": {"finish_reason": "no_answer"}},
    ]
    follow_up = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Follow-up after failure",
            "client_request_id": f"{client_req_id}-next",
        },
    )
    assert follow_up.status_code == 200
    assert knowledge_harness.ai_client.chat_calls[-1]["history"] == [
        {"role": "user", "content": "Trigger verified error"}
    ]


@pytest.mark.asyncio
async def test_client_disconnect_mid_token_tracks_interrupted_delivery_and_replays_stopped(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.requests import Request

    headers = _auth_headers(knowledge_harness, seeded_user)
    knowledge_harness.ai_client.chat_events = [
        {"event": "status", "data": {"stage": "verifying", "message": "Verifying..."}},
        {"event": "token", "data": {"token": "chunk0 "}},
        {"event": "token", "data": {"token": "chunk1 "}},
        {"event": "token", "data": {"token": "chunk2 "}},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": {"pipeline_version": "v2"},
            },
        },
    ]

    # Disconnect on the 4th check (after status, chunk0, chunk1 have been emitted)
    disconnect_checks = 0

    async def _disconnect_after_two_tokens(self: Request) -> bool:
        nonlocal disconnect_checks
        disconnect_checks += 1
        return disconnect_checks >= 4

    monkeypatch.setattr(Request, "is_disconnected", _disconnect_after_two_tokens)

    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "Stream interrupted mid-delivery",
            "client_request_id": "disconnect-mid-token-1",
        },
    )
    assert resp.status_code == 200
    live_events = _parse_sse(resp.text)
    assert [name for name, _ in live_events] == ["conversation", "status", "token", "token"]

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, conversation_id, status, content, retrieval_metadata
            FROM conversation_messages
            WHERE client_request_id = 'disconnect-mid-token-1:assistant';
            """
        )

    assert knowledge_harness.ai_client.stream_closed is True
    assert row is not None
    assert row["status"] == "stopped"
    assert row["content"] == "chunk0 chunk1 "
    meta = json.loads(row["retrieval_metadata"])
    assert meta["delivery_status"] == "interrupted"
    assert meta["generation_valid"] is True

    # Replay of stopped turn returns partial content + done(finish_reason="stopped") without claiming "completed"
    conv_id = str(row["conversation_id"])
    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Stream interrupted mid-delivery",
            "client_request_id": "disconnect-mid-token-1",
        },
    )
    assert replay_resp.status_code == 200
    assert len(knowledge_harness.ai_client.chat_calls) == 1
    replay_events = _parse_sse(replay_resp.text)
    assert [name for name, _ in replay_events] == ["conversation", "token", "done"]
    assert replay_events[1][1]["token"] == "chunk0 chunk1 "
    replay_done = replay_events[2][1]
    assert replay_done["finish_reason"] == "stopped"
    assert replay_done["replayed"] is True
    assert replay_done["delivery_status"] == "interrupted"
    assert replay_done["retrieval_metadata"]["generation_valid"] is True

    # Disconnect before any tokens (0 tokens -> generation_valid=False, replay emits only done)
    disconnect_checks = 0

    async def _disconnect_before_tokens(self: Request) -> bool:
        nonlocal disconnect_checks
        disconnect_checks += 1
        return disconnect_checks >= 2

    monkeypatch.setattr(Request, "is_disconnected", _disconnect_before_tokens)
    knowledge_harness.ai_client.chat_events = [
        {"event": "status", "data": {"stage": "checking_evidence", "message": "Checking..."}},
        {"event": "token", "data": {"token": "never emitted"}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    pre_token_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Disconnect before first token",
            "client_request_id": "disconnect-pre-token-1",
        },
    )
    assert pre_token_resp.status_code == 200
    assert [name for name, _ in _parse_sse(pre_token_resp.text)] == ["conversation", "status"]

    async with db_pool.acquire() as conn:
        pre_row = await conn.fetchrow(
            """
            SELECT status, content, retrieval_metadata
            FROM conversation_messages
            WHERE client_request_id = 'disconnect-pre-token-1:assistant';
            """
        )
    assert pre_row is not None
    assert pre_row["status"] == "stopped"
    assert pre_row["content"] == ""
    pre_meta = json.loads(pre_row["retrieval_metadata"])
    assert pre_meta["delivery_status"] == "interrupted"
    assert pre_meta["generation_valid"] is False

    # Restore normal is_disconnected and verify stopped turns are excluded from assistant history
    async def _never_disconnected(self: Request) -> bool:
        return False

    monkeypatch.setattr(Request, "is_disconnected", _never_disconnected)
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Fresh answer."}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    next_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Ask again",
            "client_request_id": "disconnect-mid-token-2",
        },
    )
    assert next_resp.status_code == 200
    assert knowledge_harness.ai_client.chat_calls[-1]["history"] == [
        {"role": "user", "content": "Stream interrupted mid-delivery"},
        {"role": "user", "content": "Disconnect before first token"},
    ]


@pytest.mark.asyncio
async def test_cancelled_error_mid_token_tracks_interrupted_delivery(
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.auth.deps import AuthContext
    from app.cache import get_cache
    from app.chat.router import stream_chat
    from app.chat.schemas import ChatRequest
    from starlette.requests import Request

    async def _cancelled_stream(**kwargs: Any):
        knowledge_harness.ai_client.chat_calls.append({"query": kwargs["query"]})
        try:
            yield {"event": "token", "data": {"token": "partial verified "}}
            raise asyncio.CancelledError()
        finally:
            knowledge_harness.ai_client.stream_closed = True

    monkeypatch.setattr(knowledge_harness.ai_client, "stream_rag_chat", _cancelled_stream)

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    fake_request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/chat",
            "headers": [],
            "query_string": b"",
        },
        receive=_receive,
    )
    auth = AuthContext(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        display_name=seeded_user["display_name"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
        workspace_name=seeded_user["workspace_name"],
        role="owner",
    )
    response = await stream_chat(
        payload=ChatRequest(
            query="Cancel during delivery",
            client_request_id="cancel-mid-token-1",
        ),
        request=fake_request,
        auth=auth,
        ai_client=knowledge_harness.ai_client,
        cache=get_cache(),
    )

    emitted: list[str] = []
    with pytest.raises(asyncio.CancelledError):
        async for chunk in response.body_iterator:
            emitted.append(chunk)

    assert len(emitted) == 2
    assert "conversation" in emitted[0]
    assert "partial verified " in emitted[1]

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT status, content, retrieval_metadata
            FROM conversation_messages
            WHERE client_request_id = 'cancel-mid-token-1:assistant';
            """
        )
    assert knowledge_harness.ai_client.stream_closed is True
    assert row is not None
    assert row["status"] == "stopped"
    assert row["content"] == "partial verified "
    meta = json.loads(row["retrieval_metadata"])
    assert meta["delivery_status"] == "interrupted"
    assert meta["generation_valid"] is True


@pytest.mark.asyncio
async def test_temporary_mode_forwards_verified_delivery_and_errors_without_persisting(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    citation_payload = {
        "item_id": str(uuid.uuid4()),
        "source_revision_id": str(uuid.uuid4()),
        "chunk_index": 0,
        "title": "Temp Verified Note",
        "filename": "temp.md",
        "snippet": "Temporary verified excerpt.",
        "similarity": 0.92,
    }
    disclaimer = "Snapshot checked at 2026-12-14T18:05:00Z."

    # 1. Temporary verified answer + citation + snapshot_disclaimer
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Temporary verified reply."}},
        {"event": "citation", "data": citation_payload},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": {
                    "pipeline_version": "v2",
                    "snapshot_checked_at": "2026-12-14T18:05:00Z",
                    "snapshot_disclaimer": disclaimer,
                    "approved_answer": "Temporary verified reply.",
                    "claim_evidence_map": {"c1": [{"evidence_id": "ev-temp-1"}]},
                },
            },
        },
    ]

    ok_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Temp verified query", "temporary": True},
    )
    assert ok_resp.status_code == 200
    ok_events = _parse_sse(ok_resp.text)
    assert [name for name, _ in ok_events] == ["token", "citation", "done"]
    assert ok_events[0][1] == {"token": "Temporary verified reply."}
    assert ok_events[1][1] == citation_payload
    assert ok_resp.headers.get("x-request-id")
    assert ok_events[2][1] == {
        "conversation_id": None,
        "chat_id": None,
        "message_id": None,
        "request_id": ok_resp.headers["x-request-id"],
        "finish_reason": "stop",
        "model_profile": "everyday",
        "effort": "low",
        "effective_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "intent": None,
        "response_mode": None,
        "snapshot_disclaimer": disclaimer,
    }

    # 2. Blank/whitespace snapshot_disclaimer is omitted cleanly
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Blank disclaimer check."}},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": {"snapshot_disclaimer": "   "},
            },
        },
    ]
    blank_disc_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Temp blank disclaimer", "temporary": True},
    )
    assert blank_disc_resp.status_code == 200
    blank_events = _parse_sse(blank_disc_resp.text)
    assert blank_disc_resp.headers.get("x-request-id")
    assert blank_events[-1][1] == {
        "conversation_id": None,
        "chat_id": None,
        "message_id": None,
        "request_id": blank_disc_resp.headers["x-request-id"],
        "finish_reason": "stop",
        "model_profile": "everyday",
        "effort": "low",
        "effective_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "intent": None,
        "response_mode": None,
    }

    # 3. Temporary KNOWLEDGE_CHANGED error preserves error taxonomy
    knowledge_harness.ai_client.chat_events = [
        {
            "event": "error",
            "data": {
                "code": "KNOWLEDGE_CHANGED",
                "message": "Knowledge updated mid-generation.",
                "retryable": True,
                "stale_reasons": ["memory_corrected"],
            },
        }
    ]
    err_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Temp stale query", "temporary": True},
    )
    assert err_resp.status_code == 200
    err_events = _parse_sse(err_resp.text)
    assert [name for name, _ in err_events] == ["error", "done"]
    assert err_events[0][1] == {
        "code": "KNOWLEDGE_CHANGED",
        "message": "Knowledge updated mid-generation.",
        "retryable": True,
        "stale_reasons": ["memory_corrected"],
    }
    assert err_resp.headers.get("x-request-id")
    assert err_events[1][1] == {
        "conversation_id": None,
        "chat_id": None,
        "message_id": None,
        "request_id": err_resp.headers["x-request-id"],
        "finish_reason": "error",
        "model_profile": "everyday",
        "effort": "low",
        "effective_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "intent": None,
        "response_mode": None,
        "error_code": "KNOWLEDGE_CHANGED",
    }

    # Zero rows persisted in PostgreSQL
    async with db_pool.acquire() as conn:
        conv_count = await conn.fetchval("SELECT COUNT(*) FROM conversations;")
        msg_count = await conn.fetchval("SELECT COUNT(*) FROM conversation_messages;")
    assert conv_count == 0
    assert msg_count == 0
