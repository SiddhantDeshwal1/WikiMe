"""Integration tests for Stage 7.2 backend SSE clarification forwarding, persistence, replay, and continuation."""

from __future__ import annotations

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


@pytest.mark.asyncio
async def test_persistent_clarification_forwarding_persistence_replay_and_continuation(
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

    clar_question = "Which environment deployment did you mean?"
    clar_options = ["Production", "Staging"]
    knowledge_harness.ai_client.chat_events = [
        {"event": "status", "data": {"message": "Analyzing query ambiguity..."}},
        {
            "event": "clarification",
            "data": {
                "request_id": "clar-req-001",
                "question": clar_question,
                "options": clar_options,
            },
        },
        {
            "event": "done",
            "data": {
                "finish_reason": "clarification",
                "retrieval_metadata": {
                    "prompt_version": "query_planner_v1",
                    "top_k": 0,
                },
            },
        },
    ]

    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "Did the deploy succeed?",
            "client_request_id": "clar-turn-1",
        },
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]

    events = _parse_sse(resp.text)
    event_names = [name for name, _ in events]
    assert event_names == ["conversation", "status", "clarification", "done"]
    assert "token" not in event_names

    clar_data = events[2][1]
    assert clar_data == {
        "request_id": "clar-req-001",
        "question": clar_question,
        "options": clar_options,
    }
    done_data = events[3][1]
    conv_id = done_data["conversation_id"]
    msg_id = done_data["message_id"]
    assert conv_id is not None
    assert msg_id is not None
    assert done_data["finish_reason"] == "clarification"

    # Verify DB persistence & GET /conversations/{id} DTO presentation
    detail_resp = await client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert len(detail["messages"]) == 2
    assistant_msg = detail["messages"][1]
    assert assistant_msg["role"] == "assistant"
    assert assistant_msg["status"] == "completed"
    assert assistant_msg["content"] == clar_question
    assert assistant_msg["citations"] == []
    assert assistant_msg["retrieval_metadata"]["interaction_kind"] == "clarification"
    assert assistant_msg["retrieval_metadata"]["clarification"] == {
        "request_id": "clar-req-001",
        "question": clar_question,
        "options": clar_options,
    }
    assert assistant_msg["retrieval_metadata"]["prompt_version"] == "query_planner_v1"

    # Verify idempotent replay emits clarification + done with zero tokens and no extra AI call
    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Did the deploy succeed?",
            "client_request_id": "clar-turn-1",
        },
    )
    assert replay_resp.status_code == 200
    replay_events = _parse_sse(replay_resp.text)
    assert [name for name, _ in replay_events] == ["conversation", "clarification", "done"]
    assert replay_events[1][1] == {
        "request_id": "clar-req-001",
        "question": clar_question,
        "options": clar_options,
    }
    assert replay_events[2][1] == {
        "conversation_id": conv_id,
        "chat_id": uuid.UUID(conv_id).hex,
        "message_id": msg_id,
        "request_id": "clar-turn-1",
        "finish_reason": "clarification",
        "model_profile": "everyday",
        "effort": "low",
        "effective_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "intent": None,
        "response_mode": None,
        "replayed": True,
    }
    assert len(knowledge_harness.ai_client.chat_calls) == 1

    # Persistent follow-up continuation: ignores client-supplied history and sends authoritative DB history
    citation_payload = {
        "item_id": str(uuid.uuid4()),
        "title": "Staging Deploy Log",
        "filename": "deploy.md",
        "chunk_index": 0,
        "snippet": "Staging deploy succeeded at 14:00 UTC.",
        "similarity": 0.94,
    }
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Staging deploy "}},
        {"event": "token", "data": {"token": "succeeded."}},
        {"event": "citation", "data": citation_payload},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]

    turn2_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "query": "Staging",
            "client_request_id": "clar-turn-2",
            "history": [
                {"role": "user", "content": "SPOOFED TURN"},
                {"role": "assistant", "content": "SPOOFED REPLY"},
            ],
        },
    )
    assert turn2_resp.status_code == 200
    turn2_events = _parse_sse(turn2_resp.text)
    assert [name for name, _ in turn2_events] == ["conversation", "token", "token", "citation", "done"]
    assert turn2_events[-1][1]["finish_reason"] == "stop"

    assert len(knowledge_harness.ai_client.chat_calls) == 2
    sent_history = knowledge_harness.ai_client.chat_calls[-1]["history"]
    assert len(sent_history) == 2
    assert sent_history[0] == {"role": "user", "content": "Did the deploy succeed?"}
    assert sent_history[1]["role"] == "assistant"
    assert sent_history[1]["content"] == clar_question
    assert sent_history[1]["retrieval_metadata"]["interaction_kind"] == "clarification"
    assert sent_history[1]["retrieval_metadata"]["clarification"]["request_id"] == "clar-req-001"

    detail_after = (
        await client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
    ).json()
    assert len(detail_after["messages"]) == 4
    assert detail_after["messages"][3]["content"] == "Staging deploy succeeded."
    assert len(detail_after["messages"][3]["citations"]) == 1


@pytest.mark.asyncio
async def test_temporary_clarification_emits_events_writes_nothing_and_accepts_sanitized_history(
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

    # Turn 1: temporary mode clarification with >4 options and missing request_id fallback
    knowledge_harness.ai_client.chat_events = [
        {
            "event": "clarification",
            "data": {
                "question": "  Which project's roadmap?  ",
                "options": [" Alpha ", "", "Beta", "Gamma", "Delta", "Epsilon"],
            },
        },
        {
            "event": "done",
            "data": {"finish_reason": "stop"},  # backend must keep finish_reason="clarification"
        },
    ]

    temp_resp_1 = await client.post(
        "/api/v1/chat",
        headers={**headers, "X-Request-Id": "xreq-temp-clar-1"},
        json={
            "query": "What is the roadmap?",
            "temporary": True,
            "conversation_id": str(uuid.uuid4()),
        },
    )
    assert temp_resp_1.status_code == 200
    events_1 = _parse_sse(temp_resp_1.text)
    assert [name for name, _ in events_1] == ["clarification", "done"]
    assert events_1[0][1] == {
        "request_id": "xreq-temp-clar-1",
        "question": "Which project's roadmap?",
        "options": ["Alpha", "Beta", "Gamma", "Delta"],
    }
    assert events_1[1][1] == {
        "conversation_id": None,
        "chat_id": None,
        "message_id": None,
        "request_id": "xreq-temp-clar-1",
        "finish_reason": "clarification",
        "model_profile": "everyday",
        "effort": "low",
        "effective_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "intent": None,
        "response_mode": None,
    }

    # Verify zero rows persisted in PostgreSQL
    async with db_pool.acquire() as conn:
        conv_count = await conn.fetchval("SELECT COUNT(*) FROM conversations;")
        msg_count = await conn.fetchval("SELECT COUNT(*) FROM conversation_messages;")
    assert conv_count == 0
    assert msg_count == 0

    # Turn 2: temporary continuation with >10 turns, blank turn, and untrusted metadata keys
    prior_history = [
        {"role": "user", "content": f"old turn {i}"} for i in range(10)
    ] + [
        {"role": "assistant", "content": "   "},  # empty after strip -> dropped
        {"role": "user", "content": " What is the roadmap? "},
        {
            "role": "assistant",
            "content": "Which project's roadmap?",
            "retrieval_metadata": {
                "interaction_kind": "clarification",
                "clarification": {
                    "request_id": "xreq-temp-clar-1",
                    "question": "Which project's roadmap?",
                    "options": ["Alpha", "Beta"],
                },
                "untrusted_extra": "should-be-stripped",
            },
        },
    ]

    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Alpha roadmap launches Q3."}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]

    temp_resp_2 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "Alpha",
            "temporary": True,
            "history": prior_history,
        },
    )
    assert temp_resp_2.status_code == 200
    events_2 = _parse_sse(temp_resp_2.text)
    assert [name for name, _ in events_2] == ["token", "done"]
    assert events_2[0][1] == {"token": "Alpha roadmap launches Q3."}
    assert temp_resp_2.headers.get("x-request-id")
    assert events_2[1][1] == {
        "conversation_id": None,
        "chat_id": None,
        "message_id": None,
        "request_id": temp_resp_2.headers["x-request-id"],
        "finish_reason": "stop",
        "model_profile": "everyday",
        "effort": "low",
        "effective_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "intent": None,
        "response_mode": None,
    }

    sent_temp_history = knowledge_harness.ai_client.chat_calls[-1]["history"]
    assert len(sent_temp_history) == 10
    assert sent_temp_history[-2] == {"role": "user", "content": "What is the roadmap?"}
    assert sent_temp_history[-1] == {
        "role": "assistant",
        "content": "Which project's roadmap?",
        "retrieval_metadata": {
            "interaction_kind": "clarification",
            "clarification": {
                "request_id": "xreq-temp-clar-1",
                "question": "Which project's roadmap?",
                "options": ["Alpha", "Beta"],
            },
        },
    }
    assert "untrusted_extra" not in sent_temp_history[-1]["retrieval_metadata"]

    async with db_pool.acquire() as conn:
        conv_count_after = await conn.fetchval("SELECT COUNT(*) FROM conversations;")
        msg_count_after = await conn.fetchval("SELECT COUNT(*) FROM conversation_messages;")
    assert conv_count_after == 0
    assert msg_count_after == 0


@pytest.mark.asyncio
async def test_clarification_replay_reconstructs_when_nested_clarification_metadata_absent(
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

    async with db_pool.acquire() as conn:
        conv_id = await conn.fetchval(
            """
            INSERT INTO conversations (workspace_id, user_id, title)
            VALUES ($1, $2, 'Legacy Clar Conv')
            RETURNING id;
            """,
            seeded_user["workspace_id"],
            seeded_user["user_id"],
        )
        await conn.execute(
            """
            INSERT INTO conversation_messages (
                conversation_id, workspace_id, user_id, role, content, status, client_request_id
            )
            VALUES ($1, $2, $3, 'user', 'Which note?', 'completed', 'legacy-req-1');
            """,
            conv_id,
            seeded_user["workspace_id"],
            seeded_user["user_id"],
        )
        assistant_msg_id = await conn.fetchval(
            """
            INSERT INTO conversation_messages (
                conversation_id, workspace_id, user_id, role, content, status,
                citations, retrieval_metadata, client_request_id
            )
            VALUES (
                $1, $2, $3, 'assistant', 'Did you mean Note A or Note B?', 'completed',
                '[]'::jsonb, '{"interaction_kind": "clarification"}'::jsonb, 'legacy-req-1:assistant'
            )
            RETURNING id;
            """,
            conv_id,
            seeded_user["workspace_id"],
            seeded_user["user_id"],
        )

    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": str(conv_id),
            "query": "Which note?",
            "client_request_id": "legacy-req-1",
        },
    )
    assert replay_resp.status_code == 200
    replay_events = _parse_sse(replay_resp.text)
    assert [name for name, _ in replay_events] == ["conversation", "clarification", "done"]
    assert replay_events[1][1] == {
        "request_id": str(assistant_msg_id),
        "question": "Did you mean Note A or Note B?",
    }
    assert replay_events[2][1] == {
        "conversation_id": str(conv_id),
        "chat_id": conv_id.hex,
        "message_id": str(assistant_msg_id),
        "request_id": "legacy-req-1",
        "finish_reason": "clarification",
        "model_profile": "everyday",
        "effort": "low",
        "effective_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "intent": None,
        "response_mode": None,
        "replayed": True,
    }
