"""Integration tests for V1_030 SSE chat, persistence, disconnect, and workspace/role isolation."""

from __future__ import annotations

import json
import uuid
from typing import Any

import asyncpg
import pytest
from app.ai_client import AiServiceError
from httpx import AsyncClient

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


@pytest.mark.asyncio
async def test_chat_sse_persistence_citations_history_and_idempotency(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
    )
    headers = {"Authorization": f"Bearer {token}"}

    citation_payload = {
        "item_id": str(uuid.uuid4()),
        "title": "PG Advisory Locks",
        "filename": "locks.md",
        "chunk_index": 0,
        "snippet": "pg_advisory_xact_lock serializes writes per tenant.",
        "similarity": 0.91,
    }
    knowledge_harness.ai_client.chat_events = [
        {"event": "status", "data": {"message": "Retrieving saved knowledge..."}},
        {"event": "token", "data": {"token": "WikiMe uses "}},
        {"event": "token", "data": {"token": "advisory locks."}},
        {"event": "citation", "data": citation_payload},
        {"event": "done", "data": {"finish_reason": "stop", "retrieval_metadata": {"top_k": 3}}},
    ]

    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "How does WikiMe serialize writes?",
            "client_request_id": "req-100",
        },
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]

    events = _parse_sse(resp.text)
    event_names = [name for name, _ in events]
    assert event_names == ["conversation", "status", "token", "token", "citation", "done"]
    assert events[0][1]["chat_id"] == uuid.UUID(events[0][1]["conversation_id"]).hex
    done_data = events[-1][1]
    conv_id = done_data["conversation_id"]
    msg_id = done_data["message_id"]
    assert conv_id is not None
    assert msg_id is not None

    # Verify persisted conversation + messages + citations
    detail_resp = await client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert len(detail["messages"]) == 2
    assert detail["messages"][0]["role"] == "user"
    assert detail["messages"][1]["role"] == "assistant"
    assert detail["messages"][1]["content"] == "WikiMe uses advisory locks."
    assert detail["messages"][1]["status"] == "completed"
    assert len(detail["messages"][1]["citations"]) == 1
    assert detail["messages"][1]["citations"][0]["title"] == "PG Advisory Locks"

    # Idempotent replay with same client_request_id does not re-call AI or duplicate messages
    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "How does WikiMe serialize writes?",
            "client_request_id": "req-100",
        },
    )
    assert replay_resp.status_code == 200
    replay_events = _parse_sse(replay_resp.text)
    assert replay_events[-1][1]["replayed"] is True
    assert len(knowledge_harness.ai_client.chat_calls) == 1

    # Follow-up turn receives prior history
    knowledge_harness.ai_client.chat_events = [
        {"event": "no_answer", "data": {"message": "Nothing found in your saved knowledge."}},
        {"event": "done", "data": {"finish_reason": "no_answer"}},
    ]
    turn2 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Unrelated question",
            "client_request_id": "req-101",
        },
    )
    assert turn2.status_code == 200
    turn2_events = _parse_sse(turn2.text)
    assert turn2_events[0][0] == "conversation"
    assert turn2_events[1][0] == "no_answer"
    assert len(knowledge_harness.ai_client.chat_calls[-1]["history"]) == 2

    # Temporary chat does NOT persist conversation or messages
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Ephemeral reply"}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    temp_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Temporary query", "temporary": True},
    )
    assert temp_resp.status_code == 200
    convs = (await client.get("/api/v1/conversations", headers=headers)).json()["items"]
    assert len(convs) == 1


@pytest.mark.asyncio
async def test_chat_error_is_never_masked_as_no_answer_and_disconnect_closes_stream(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
    )
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Real AI provider error -> emits event: error (NOT no_answer) and marks failed
    knowledge_harness.ai_client.chat_error = AiServiceError(
        "NVIDIA rate limit",
        status_code=503,
        code="RATE_LIMITED",
        retryable=True,
    )
    err_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Trigger provider error"},
    )
    assert err_resp.status_code == 200
    events = _parse_sse(err_resp.text)
    names = [n for n, _ in events]
    assert "error" in names
    assert "no_answer" not in names
    assert events[0][0] == "conversation"
    assert events[1][1]["code"] == "RATE_LIMITED"
    assert knowledge_harness.ai_client.stream_closed is True

    # 2. Mid-stream disconnection closes upstream AI stream
    knowledge_harness.ai_client.chat_error = None
    knowledge_harness.ai_client.stream_closed = False
    knowledge_harness.ai_client.stream_delay_seconds = 0.01
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": f"tok{i} "}} for i in range(20)
    ]

    async with client.stream(
        "POST",
        "/api/v1/chat",
        headers=headers,
        json={"query": "Long stream"},
    ) as stream_resp:
        async for chunk in stream_resp.aiter_text():
            if "tok0" in chunk:
                break

    assert knowledge_harness.ai_client.stream_closed is True


@pytest.mark.asyncio
async def test_workspace_isolation_x_workspace_id_and_role_normalization(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    alice_token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
        role="OWNER",  # uppercase role must normalize cleanly
    )
    bob = await create_user_with_workspace(
        db_pool,
        email="bob@wikime.dev",
        display_name="Bob",
        workspace_name="Bob Workspace",
        role="MEMBER",
    )
    bob_token = knowledge_harness.issue_token(
        user_id=bob["user_id"],
        email=bob["email"],
        org_id=bob["org_id"],
        workspace_id=bob["workspace_id"],
        role="MEMBER",
    )

    # Alice creates a conversation in her Personal workspace
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Alice secret answer"}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    r = await client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {alice_token}"},
        json={"query": "Alice private note"},
    )
    conv_id = _parse_sse(r.text)[-1][1]["conversation_id"]

    # Bob cannot access Alice's conversation directly
    assert (
        await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"Authorization": f"Bearer {bob_token}"},
        )
    ).status_code == 404

    # Bob cannot spoof X-Workspace-Id to Alice's workspace -> 403 Forbidden!
    spoof_resp = await client.get(
        "/api/v1/memories",
        headers={
            "Authorization": f"Bearer {bob_token}",
            "X-Workspace-Id": str(seeded_user["workspace_id"]),
        },
    )
    assert spoof_resp.status_code == 403
    assert spoof_resp.json()["code"] == "WORKSPACE_ACCESS_DENIED"

    # Alice cannot spoof Bob's user_id via headers; when Alice IS added to a second workspace, X-Workspace-Id works and isolates data
    async with db_pool.acquire() as conn, conn.transaction():
        ws2_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Team Space') RETURNING id;",
            seeded_user["org_id"],
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'ADMIN');",
            ws2_id,
            seeded_user["user_id"],
        )

    ws2_convs = await client.get(
        "/api/v1/conversations",
        headers={
            "Authorization": f"Bearer {alice_token}",
            "X-Workspace-Id": str(ws2_id),
        },
    )
    assert ws2_convs.status_code == 200
    assert ws2_convs.json()["items"] == []

    # Soft-delete Alice's conversation in workspace 1
    del_resp = await client.delete(
        f"/api/v1/conversations/{conv_id}",
        headers={"Authorization": f"Bearer {alice_token}"},
    )
    assert del_resp.status_code == 200
    assert (
        await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"Authorization": f"Bearer {alice_token}"},
        )
    ).status_code == 404
