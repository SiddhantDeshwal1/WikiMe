"""Integration and unit tests for V1_049 contracts, intent/save_proposal SSE, idempotency, chat-upload association, and Phase 6 file validation."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

import asyncpg
import pytest
from app.knowledge.schemas import project_ingest_display
from app.knowledge.storage import ALLOWED_EXTENSIONS, ALLOWED_FILENAMES
from httpx import AsyncClient
from wikime_db.repositories import IngestRepository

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
async def test_chat_capabilities_endpoint(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    assert (await client.get("/api/v1/chat/capabilities")).status_code == 401

    headers = _auth_headers(knowledge_harness, seeded_user)
    resp = await client.get("/api/v1/chat/capabilities", headers=headers)
    assert resp.status_code == 200
    body = resp.json()

    assert body["default_model_profile"] == "everyday"
    assert body["default_effort"] == "low"
    assert body["efforts"] == ["low", "medium", "high"]
    assert body["model_profiles"] == {
        "everyday": {
            "id": "everyday",
            "label": "Everyday — Nemotron Lightning",
            "default_effort": "low",
            "supported_efforts": ["low", "medium", "high"],
            "enabled": True,
        },
        "reasoning": {
            "id": "reasoning",
            "label": "Deep reasoning — Nemotron Super",
            "default_effort": "high",
            "supported_efforts": ["low", "medium", "high"],
            "enabled": True,
        },
    }

    upload = body["upload"]
    assert upload["max_files"] == knowledge_harness.cfg.MAX_UPLOAD_FILES
    assert upload["max_file_bytes"] == knowledge_harness.cfg.MAX_UPLOAD_FILE_BYTES
    assert upload["max_total_bytes"] == knowledge_harness.cfg.MAX_UPLOAD_TOTAL_BYTES
    assert upload["max_extracted_chars"] == knowledge_harness.cfg.MAX_SOURCE_CHARS
    assert upload["max_pdf_pages"] == 100
    assert upload["allowed_extensions"] == sorted(ALLOWED_EXTENSIONS)
    assert upload["allowed_filenames"] == ["Dockerfile", "Makefile"]
    assert ".py" in upload["allowed_extensions"]
    assert ".tsx" in upload["allowed_extensions"]
    assert upload["mime_hints"][".py"] == "text/x-python"
    assert upload["mime_hints"]["Dockerfile"] == "text/plain"
    assert upload["mime_hints"]["Makefile"] == "text/plain"


@pytest.mark.asyncio
async def test_user_model_and_effort_preferences_persist_and_invalidate_cache(
    client: AsyncClient,
    seeded_user: dict[str, Any],
) -> None:
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login_resp.status_code == 200
    initial_user = login_resp.json()["user"]
    assert initial_user["preferred_model_profile"] == "everyday"
    assert initial_user["preferred_effort_everyday"] == "low"
    assert initial_user["preferred_effort_reasoning"] == "high"

    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Warm /auth/me cache
    me_before = await client.get("/api/v1/auth/me", headers=headers)
    assert me_before.status_code == 200
    assert me_before.json()["user"]["preferred_model_profile"] == "everyday"

    # Invalid values rejected with 422
    assert (
        await client.patch(
            "/api/v1/auth/preferences",
            headers=headers,
            json={"preferred_model_profile": "invalid_model"},
        )
    ).status_code == 422
    assert (
        await client.patch(
            "/api/v1/auth/preferences",
            headers=headers,
            json={"preferred_effort_reasoning": "extreme"},
        )
    ).status_code == 422

    # Update model/effort preferences
    patch_resp = await client.patch(
        "/api/v1/auth/preferences",
        headers=headers,
        json={
            "preferred_model_profile": "reasoning",
            "preferred_effort_everyday": "medium",
            "preferred_effort_reasoning": "low",
        },
    )
    assert patch_resp.status_code == 200
    patched_user = patch_resp.json()["user"]
    assert patched_user["preferred_model_profile"] == "reasoning"
    assert patched_user["preferred_effort_everyday"] == "medium"
    assert patched_user["preferred_effort_reasoning"] == "low"

    # /auth/me reflects updated values (cache invalidated)
    me_after = await client.get("/api/v1/auth/me", headers=headers)
    assert me_after.status_code == 200
    assert me_after.json()["user"]["preferred_model_profile"] == "reasoning"
    assert me_after.json()["user"]["preferred_effort_everyday"] == "medium"
    assert me_after.json()["user"]["preferred_effort_reasoning"] == "low"

    # /auth/refresh reflects updated values
    refresh_cookie = login_resp.cookies.get("wikime_refresh")
    assert refresh_cookie
    refresh_resp = await client.post(
        "/api/v1/auth/refresh",
        cookies={"wikime_refresh": refresh_cookie},
    )
    assert refresh_resp.status_code == 200
    assert refresh_resp.json()["user"]["preferred_model_profile"] == "reasoning"
    assert refresh_resp.json()["user"]["preferred_effort_reasoning"] == "low"


@pytest.mark.asyncio
async def test_chat_effort_normalization_validation_and_forwarding(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)

    # Reject unknown model_profile or effort
    assert (
        await client.post(
            "/api/v1/chat",
            headers=headers,
            json={"query": "hello", "model_profile": "unknown"},
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/chat",
            headers=headers,
            json={"query": "hello", "effort": "ultra"},
        )
    ).status_code == 422

    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Ok."}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]

    # 1. Omitted effort + think_mode=False -> everyday / low
    r1 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Default settings", "temporary": True},
    )
    assert r1.status_code == 200
    assert knowledge_harness.ai_client.chat_calls[-1]["model_profile"] == "everyday"
    assert knowledge_harness.ai_client.chat_calls[-1]["effort"] == "low"
    done1 = _parse_sse(r1.text)[-1][1]
    assert done1["model_profile"] == "everyday"
    assert done1["effort"] == "low"
    assert done1["effective_model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"

    # 2. Omitted effort + think_mode=True -> high
    r2 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Legacy think", "think_mode": True, "temporary": True},
    )
    assert r2.status_code == 200
    assert knowledge_harness.ai_client.chat_calls[-1]["effort"] == "high"
    done2 = _parse_sse(r2.text)[-1][1]
    assert done2["effort"] == "high"

    # 3. Explicit effort wins over think_mode
    r3 = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "Explicit wins",
            "think_mode": True,
            "model_profile": "reasoning",
            "effort": "medium",
            "temporary": True,
        },
    )
    assert r3.status_code == 200
    assert knowledge_harness.ai_client.chat_calls[-1]["model_profile"] == "reasoning"
    assert knowledge_harness.ai_client.chat_calls[-1]["effort"] == "medium"
    done3 = _parse_sse(r3.text)[-1][1]
    assert done3["model_profile"] == "reasoning"
    assert done3["effort"] == "medium"
    assert done3["effective_model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"


@pytest.mark.asyncio
async def test_intent_save_proposal_forwarding_persistence_replay_and_sanitization(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)

    knowledge_harness.ai_client.chat_events = [
        {
            "event": "intent",
            "data": {
                "intent": "save_memory",
                "response_mode": "ingest",
                "show_progress": True,
                "effective_model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            },
        },
        {
            "event": "status",
            "data": {"stage": "preparing", "message": "Preparing save proposal..."},
        },
        {
            "event": "save_proposal",
            "data": {"request_id": "save-req-42", "text": "Preferred language is Python."},
        },
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "retrieval_metadata": {"top_k": 0},
            },
        },
    ]

    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "Remember that my preferred language is Python",
            "client_request_id": "save-turn-1",
            "model_profile": "reasoning",
            "effort": "high",
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert [name for name, _ in events] == [
        "conversation",
        "intent",
        "status",
        "save_proposal",
        "done",
    ]
    assert events[1][1] == {
        "intent": "save_memory",
        "response_mode": "ingest",
        "show_progress": True,
    }
    assert events[3][1] == {
        "request_id": "save-req-42",
        "text": "Preferred language is Python.",
    }
    done_data = events[4][1]
    conv_id = done_data["conversation_id"]
    chat_id = done_data["chat_id"]
    assert chat_id == uuid.UUID(conv_id).hex
    assert done_data["model_profile"] == "reasoning"
    assert done_data["effort"] == "high"
    assert done_data["effective_model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert done_data["intent"] == "save_memory"
    assert done_data["response_mode"] == "ingest"

    # Reload via 32-hex chat_id preserves metadata and save_proposal
    detail_resp = await client.get(f"/api/v1/conversations/{chat_id}", headers=headers)
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["chat_id"] == chat_id
    assistant_msg = detail["messages"][1]
    meta = assistant_msg["retrieval_metadata"]
    assert meta["intent"] == "save_memory"
    assert meta["response_mode"] == "ingest"
    assert meta["model_profile"] == "reasoning"
    assert meta["effort"] == "high"
    assert meta["effective_model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert meta["interaction_kind"] == "save_proposal"
    assert meta["save_proposal"] == {
        "request_id": "save-req-42",
        "text": "Preferred language is Python.",
    }

    # Replay via same client_request_id emits conversation, intent, save_proposal, done
    replay_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "query": "Remember that my preferred language is Python",
            "client_request_id": "save-turn-1",
            "model_profile": "reasoning",
            "effort": "high",
        },
    )
    assert replay_resp.status_code == 200
    replay_events = _parse_sse(replay_resp.text)
    assert [name for name, _ in replay_events] == [
        "conversation",
        "intent",
        "save_proposal",
        "done",
    ]
    assert replay_events[2][1] == {
        "request_id": "save-req-42",
        "text": "Preferred language is Python.",
    }
    assert replay_events[3][1]["replayed"] is True
    assert replay_events[3][1]["intent"] == "save_memory"
    assert len(knowledge_harness.ai_client.chat_calls) == 1

    # Stack traces / internal URLs in status & error messages are sanitized
    knowledge_harness.ai_client.chat_events = [
        {
            "event": "status",
            "data": {
                "stage": "retrieving",
                "message": 'Traceback (most recent call last):\n  File "/app/main.py", line 10',
            },
        },
        {
            "event": "error",
            "data": {
                "code": "AI_SERVICE_UNAVAILABLE",
                "message": "httpx.ConnectError: http://wikime-ai:8001/internal/v1/rag/stream refused",
                "retryable": True,
            },
        },
    ]
    err_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Leak check", "temporary": True},
    )
    assert err_resp.status_code == 200
    err_events = _parse_sse(err_resp.text)
    assert err_events[0][1]["message"] == "Working on your request..."
    assert "Traceback" not in err_events[0][1]["message"]
    assert "wikime-ai" not in err_events[1][1]["message"]
    assert "httpx" not in err_events[1][1]["message"]


@pytest.mark.asyncio
async def test_first_request_chat_start_idempotency_concurrency_and_chat_ref_resolution(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    other = await create_user_with_workspace(db_pool, email="other-chat@wikime.dev")
    other_headers = _auth_headers(knowledge_harness, other)

    # 1. Concurrent duplicate first submissions resolve to ONE conversation
    knowledge_harness.ai_client.stream_delay_seconds = 0.05
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Concurrent safe answer."}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]

    r_a, r_b = await asyncio.gather(
        client.post(
            "/api/v1/chat",
            headers={**headers, "Idempotency-Key": "idem-start-1"},
            json={"query": "First concurrent prompt"},
        ),
        client.post(
            "/api/v1/chat",
            headers={**headers, "Idempotency-Key": "idem-start-1"},
            json={"query": "First concurrent prompt"},
        ),
    )
    statuses = sorted([r_a.status_code, r_b.status_code])
    assert statuses in ([200, 409], [200, 200])
    ok_resp = r_a if r_a.status_code == 200 else r_b
    conflict_resp = r_b if r_a.status_code == 200 else r_a
    if conflict_resp.status_code == 409:
        assert conflict_resp.json()["code"] == "CLIENT_REQUEST_IN_PROGRESS"

    async with db_pool.acquire() as conn:
        conv_count = await conn.fetchval("SELECT COUNT(*) FROM conversations;")
    assert conv_count == 1

    ok_events = _parse_sse(ok_resp.text)
    conv_id = ok_events[0][1]["conversation_id"]
    chat_id = ok_events[0][1]["chat_id"]
    assert chat_id == uuid.UUID(conv_id).hex

    # 2. Retry with identical payload (no conversation_id) replays same conversation
    knowledge_harness.ai_client.stream_delay_seconds = 0.0
    replay_resp = await client.post(
        "/api/v1/chat",
        headers={**headers, "Idempotency-Key": "idem-start-1"},
        json={"query": "First concurrent prompt"},
    )
    assert replay_resp.status_code == 200
    replay_events = _parse_sse(replay_resp.text)
    assert replay_events[0][1]["conversation_id"] == conv_id
    assert replay_events[-1][1]["replayed"] is True

    # 3. Changed payload (query / model_profile / effort) under same key -> 409 IDEMPOTENCY_CONFLICT
    for bad_payload in (
        {"query": "Changed prompt"},
        {"query": "First concurrent prompt", "model_profile": "reasoning"},
        {"query": "First concurrent prompt", "effort": "high"},
    ):
        c_resp = await client.post(
            "/api/v1/chat",
            headers={**headers, "Idempotency-Key": "idem-start-1"},
            json=bad_payload,
        )
        assert c_resp.status_code == 409
        assert c_resp.json()["code"] == "IDEMPOTENCY_CONFLICT"

    # 4. Continue conversation using 32-hex chat_id in ChatRequest.conversation_id
    knowledge_harness.ai_client.chat_events = [
        {"event": "token", "data": {"token": "Follow-up via hex."}},
        {"event": "done", "data": {"finish_reason": "stop"}},
    ]
    cont_resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"conversation_id": chat_id, "query": "Second turn"},
    )
    assert cont_resp.status_code == 200
    assert _parse_sse(cont_resp.text)[-1][1]["conversation_id"] == conv_id

    # 5. Invalid chat_ref -> 422; foreign 32-hex -> 404 without leaking ownership
    assert (
        await client.get("/api/v1/conversations/not-a-valid-ref", headers=headers)
    ).status_code == 422
    assert (
        await client.get(f"/api/v1/conversations/{chat_id.upper()}", headers=headers)
    ).status_code == 422
    assert (
        await client.get(f"/api/v1/conversations/{chat_id}", headers=other_headers)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/conversations/{chat_id}", headers=other_headers)
    ).status_code == 404

    # 6. Delete via 32-hex chat_id works cleanly
    del_resp = await client.delete(f"/api/v1/conversations/{chat_id}", headers=headers)
    assert del_resp.status_code == 200
    assert del_resp.json() == {"id": conv_id, "status": "DELETED"}


@pytest.mark.asyncio
async def test_chat_origin_ingest_association_display_projection_and_confirm_timing(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. Unit tests for project_ingest_display
    assert project_ingest_display("QUEUED") == ("Parsing", "Preparing your review", False, False)
    assert project_ingest_display("EXTRACTING") == ("Parsing", "Preparing your review", False, False)
    assert project_ingest_display("ANALYZING") == ("Parsing", "Preparing your review", False, False)
    assert project_ingest_display("AWAITING_REVIEW") == ("Review", "Ready for your review", True, False)
    assert project_ingest_display("INDEXING") == ("Saving", "Saving…", False, False)
    assert project_ingest_display("INDEXED") == (
        "Done",
        "Done — saved to memory and available for questions",
        False,
        False,
    )
    assert project_ingest_display("FAILED", "PDF corrupted", True) == (
        "Could not finish",
        "PDF corrupted",
        False,
        True,
    )
    assert project_ingest_display("FAILED", None, False) == (
        "Could not finish",
        "Could not finish processing this upload.",
        False,
        False,
    )
    assert project_ingest_display("DISCARDED") == ("Discarded", "Discarded", False, False)

    headers = _auth_headers(knowledge_harness, seeded_user)
    other = await create_user_with_workspace(db_pool, email="other-ing@wikime.dev")
    other_headers = _auth_headers(knowledge_harness, other)

    # 2. Multipart chat_origin=True atomically creates a conversation & timeline entry
    mp_resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        data={"chat_origin": "true"},
        files=[("files", ("architecture.md", b"# Architecture\nService notes.", "text/markdown"))],
    )
    assert mp_resp.status_code == 202
    mp_body = mp_resp.json()
    assert mp_body["display_stage"] == "Parsing"
    assert mp_body["display_message"] == "Preparing your review"
    assert mp_body["can_review"] is False
    assert mp_body["can_retry"] is False
    conv_id = mp_body["conversation_id"]
    chat_id = mp_body["chat_id"]
    ingest_id_1 = uuid.UUID(mp_body["ingest_id"])
    assert conv_id is not None
    assert chat_id == uuid.UUID(conv_id).hex

    # 3. JSON ingest with existing 32-hex chat_id links second draft to same conversation
    json_resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        json={"text": "Second note in same chat.", "conversation_id": chat_id},
    )
    assert json_resp.status_code == 202
    assert json_resp.json()["conversation_id"] == conv_id
    ingest_id_2 = uuid.UUID(json_resp.json()["ingest_id"])

    # Unrelated triage upload does NOT have conversation_id
    triage_resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        json={"text": "Unassociated triage note."},
    )
    assert triage_resp.status_code == 202
    assert triage_resp.json()["conversation_id"] is None
    assert triage_resp.json()["chat_id"] is None

    # Foreign conversation_id returns 404 and cleans up staged file
    foreign_resp = await client.post(
        "/api/v1/ingest",
        headers=other_headers,
        data={"conversation_id": chat_id},
        files=[("files", ("leak.py", b"print('hi')\n", "text/x-python"))],
    )
    assert foreign_resp.status_code == 404
    assert len(list(knowledge_harness.upload_root.rglob("*.py"))) == 0

    # 4. GET /api/v1/ingest?conversation_id=<32-hex> filters strictly
    filtered = await client.get(
        f"/api/v1/ingest?conversation_id={chat_id}&status=all",
        headers=headers,
    )
    assert filtered.status_code == 200
    filtered_ids = {item["ingest_id"] for item in filtered.json()["items"]}
    assert filtered_ids == {str(ingest_id_1), str(ingest_id_2)}

    # 5. Transition draft 1 to AWAITING_REVIEW -> GET /conversations/<32-hex> shows timeline & ingests
    secret_title = "CONFIDENTIAL_SECRET_TITLE_XYZ"
    async with db_pool.acquire() as conn:
        repo = IngestRepository()
        await repo.transition_status(ingest_id=ingest_id_1, to_status="EXTRACTING", conn=conn)
        await repo.transition_status(ingest_id=ingest_id_1, to_status="ANALYZING", conn=conn)
        await repo.save_analysis_result(
            ingest_id=ingest_id_1,
            proposed_title=secret_title,
            proposed_summary="Clean summary",
            proposed_topics=["Arch"],
            proposed_entities=["WikiMe"],
            proposed_claims=["Service notes"],
            conn=conn,
        )

    conv_detail = await client.get(f"/api/v1/conversations/{chat_id}", headers=headers)
    assert conv_detail.status_code == 200
    conv_json = conv_detail.json()
    assert conv_json["title"] == "architecture.md"
    upload_msgs = [
        m
        for m in conv_json["messages"]
        if m["retrieval_metadata"].get("interaction_kind") == "upload"
    ]
    assert len(upload_msgs) == 2
    by_ingest = {item["ingest_id"]: item for item in conv_json["ingests"]}
    assert by_ingest[str(ingest_id_1)]["display_stage"] == "Review"
    assert by_ingest[str(ingest_id_1)]["can_review"] is True
    assert by_ingest[str(ingest_id_2)]["display_stage"] == "Parsing"

    # 6. Confirm draft 1 -> logs redacted confirm_accept_ms and projects Saving
    with caplog.at_level(logging.INFO):
        confirm_resp = await client.post(
            f"/api/v1/ingest/{ingest_id_1}/confirm",
            headers=headers,
            json={"review_revision": 1},
        )
    assert confirm_resp.status_code == 202
    confirm_json = confirm_resp.json()
    assert confirm_json["status"] == "INDEXING"
    assert confirm_json["display_stage"] == "Saving"
    assert confirm_json["display_message"] == "Saving…"
    assert confirm_json["conversation_id"] == conv_id
    assert confirm_json["chat_id"] == chat_id

    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "confirm_accept_ms=" in log_blob
    assert secret_title not in log_blob


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "raw_bytes", "expected_ext", "expected_lang"),
    [
        *[
            (
                f"sample{ext}",
                b"\xef\xbb\xbf# UTF-8 BOM + tabs\r\n\tvalue = '\xf0\x9f\x9a\x80'\r\n",
                ext,
                None,
            )
            for ext in sorted(ALLOWED_EXTENSIONS - {".pdf", ".docx"})
        ],
        ("Dockerfile", b"FROM python:3.12-slim\nRUN echo '\xe2\x9c\x93'\n", "", "dockerfile"),
        ("Makefile", b"test:\n\tpytest -q\n", "", "makefile"),
        ("dockerfile", b"FROM alpine:3.20\n", "", "dockerfile"),
        ("../../Makefile", b"all:\n\techo ok\n", "", "makefile"),
    ],
)
async def test_phase6_allowlisted_files_accepted_with_metadata(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    filename: str,
    raw_bytes: bytes,
    expected_ext: str,
    expected_lang: str | None,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", (filename, raw_bytes, "application/octet-stream"))],
    )
    assert resp.status_code == 202
    ingest_id = uuid.UUID(resp.json()["ingest_id"])

    async with db_pool.acquire() as conn:
        src = await conn.fetchrow(
            "SELECT original_filename, extraction_metadata FROM upload_sources WHERE ingest_id = $1;",
            ingest_id,
        )
    assert src is not None
    meta = json.loads(src["extraction_metadata"])
    assert meta["source_extension"] == expected_ext
    if expected_lang is not None:
        assert meta["language"] == expected_lang
        assert src["original_filename"] in ALLOWED_FILENAMES
    else:
        assert meta.get("language")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "payload", "expected_status", "expected_code"),
    [
        ("evil.py", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", 415, "BINARY_CONTENT_IN_TEXT_FILE"),
        ("photo.txt", b"\xff\xd8\xff\xe0\x00\x10JFIF", 415, "BINARY_CONTENT_IN_TEXT_FILE"),
        ("anim.md", b"GIF89a\x01\x00\x01\x00", 415, "BINARY_CONTENT_IN_TEXT_FILE"),
        ("prog.c", b"\x7fELF\x02\x01\x01\x00", 415, "BINARY_CONTENT_IN_TEXT_FILE"),
        ("win.py", b"MZ\x90\x00\x03\x00\x00\x00", 415, "BINARY_CONTENT_IN_TEXT_FILE"),
        ("archive.py", b"PK\x03\x04\x14\x00\x00\x00", 415, "BINARY_CONTENT_IN_TEXT_FILE"),
        ("ctrl.py", b"x = 'bel'\x07\n", 415, "BINARY_CONTENT_IN_TEXT_FILE"),
        ("bad_utf8.ts", b"const x = '\xff\xfe';\n", 415, "INVALID_TEXT_ENCODING"),
        ("empty.json", b"", 422, "EMPTY_FILE"),
        ("bom_only.yaml", b"\xef\xbb\xbf   \r\n\t ", 422, "EMPTY_FILE"),
        ("Dockerfile", b"   \n\t ", 422, "EMPTY_FILE"),
        ("archive.zip", b"PK\x03\x04", 415, "UNSUPPORTED_FILE_TYPE"),
        (".env", b"SECRET=123\n", 415, "UNSUPPORTED_FILE_TYPE"),
    ],
)
async def test_phase6_invalid_or_binary_uploads_rejected_and_cleaned_up(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    filename: str,
    payload: bytes,
    expected_status: int,
    expected_code: str,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", (filename, payload, "application/octet-stream"))],
    )
    assert resp.status_code == expected_status
    assert resp.json()["code"] == expected_code
    assert list(knowledge_harness.upload_root.rglob("*.*")) == []


@pytest.mark.asyncio
async def test_deterministic_zero_provider_turn_preserves_null_effective_model(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    knowledge_harness.ai_client.chat_events = [
        {
            "event": "intent",
            "data": {
                "intent": "greeting",
                "response_mode": "conversational",
                "show_progress": False,
            },
        },
        {"event": "token", "data": {"token": "Hi! How can I help you today?"}},
        {
            "event": "done",
            "data": {
                "finish_reason": "stop",
                "intent": "greeting",
                "response_mode": "conversational",
                "effective_model": None,
            },
        },
    ]

    resp = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={"query": "Hi", "temporary": False},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    done_data = [d for ev, d in events if ev == "done"][-1]
    assert done_data["intent"] == "greeting"
    assert done_data["effective_model"] is None
