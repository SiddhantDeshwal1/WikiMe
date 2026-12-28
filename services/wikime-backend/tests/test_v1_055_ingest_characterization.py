"""Characterization tests for IngestService & MemorySearchService contracts (V1_055 Phase 2)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from wikime_db.repositories import ConflictRepository

import app.chat.router as chat_router
import app.knowledge.service as knowledge_service
from app.ai_client import AiServiceError
from app.knowledge.service import (
    IngestService,
    MemorySearchService,
    close_qdrant_store,
    get_qdrant_store,
)
from tests.conftest import KnowledgeTestHarness


def _auth_headers(harness: KnowledgeTestHarness, user: dict[str, Any]) -> dict[str, str]:
    token = harness.issue_token(
        user_id=user["user_id"],
        email=user["email"],
        org_id=user["org_id"],
        workspace_id=user["workspace_id"],
    )
    return {"Authorization": f"Bearer {token}"}


def test_knowledge_service_facade_exports_and_private_reexports() -> None:
    """Protect names imported directly by tests, chat/router.py, and cross-service tests."""
    assert hasattr(knowledge_service, "_QDRANT_SINGLETON")
    assert hasattr(knowledge_service, "_draft_to_dto")
    assert knowledge_service.get_qdrant_store is get_qdrant_store
    assert knowledge_service.close_qdrant_store is close_qdrant_store
    assert knowledge_service.IngestService is IngestService
    assert knowledge_service.MemorySearchService is MemorySearchService
    assert hasattr(chat_router, "_draft_to_dto")


@pytest.mark.asyncio
async def test_ingest_filter_retry_discard_and_search_error_codes(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """Pin exact status codes and error codes for filter, retry, discard, and search edge cases."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    missing_id = str(uuid.uuid4())

    bad_status = await client.get("/api/v1/ingest?status=bogus", headers=headers)
    assert bad_status.status_code == 400
    assert bad_status.json()["code"] == "INVALID_STATUS_FILTER"

    bad_search = await client.get("/api/v1/search?q=atlas&category=bogus", headers=headers)
    assert bad_search.status_code == 400
    assert bad_search.json()["code"] == "INVALID_SEARCH_CATEGORY"

    missing_retry = await client.post(f"/api/v1/ingest/{missing_id}/retry", headers=headers)
    assert missing_retry.status_code == 404
    assert missing_retry.json()["code"] == "INGEST_NOT_FOUND"

    # Create a draft in AWAITING_REVIEW and verify retry fails with 409 INVALID_DRAFT_STATUS.
    create_resp = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": f"idem-{uuid.uuid4().hex}"},
        json={"text": "Atlas uses HNSW indexing."},
    )
    assert create_resp.status_code == 202
    ingest_id = create_resp.json()["ingest_id"]

    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE ingest_drafts SET status = 'AWAITING_REVIEW', proposed_title = 'Atlas', proposed_summary = 'Summary' WHERE id = $1;",
            uuid.UUID(ingest_id),
        )

    bad_retry = await client.post(f"/api/v1/ingest/{ingest_id}/retry", headers=headers)
    assert bad_retry.status_code == 409
    assert bad_retry.json()["code"] == "INVALID_DRAFT_STATUS"

    stale_discard = await client.post(
        f"/api/v1/ingest/{ingest_id}/discard",
        headers=headers,
        json={"review_revision": 999},
    )
    assert stale_discard.status_code == 409
    assert stale_discard.json()["code"] == "REVIEW_REVISION_CONFLICT"


@pytest.mark.asyncio
async def test_submit_ingest_idempotency_conflict_and_concurrent_submission(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """Pin idempotency conflict (different payload) and concurrent identical submissions."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    key = f"idem-race-{uuid.uuid4().hex}"

    # Concurrent identical requests share one draft (either 202 replay or 409 in-progress).
    r1, r2 = await asyncio.gather(
        client.post(
            "/api/v1/ingest",
            headers={**headers, "Idempotency-Key": key},
            json={"text": "Concurrent note payload."},
        ),
        client.post(
            "/api/v1/ingest",
            headers={**headers, "Idempotency-Key": key},
            json={"text": "Concurrent note payload."},
        ),
    )
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses[0] == 202
    assert statuses[1] in {202, 409}
    if statuses[1] == 409:
        loser = r1 if r1.status_code == 409 else r2
        assert loser.json()["code"] == "IDEMPOTENCY_IN_PROGRESS"
    else:
        assert r1.json()["ingest_id"] == r2.json()["ingest_id"]

    # Same key with different payload must return 409 IDEMPOTENCY_KEY_CONFLICT.
    conflict = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": key},
        json={"text": "Completely different payload."},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"


@pytest.mark.asyncio
async def test_patch_swallows_recheck_outage_and_confirm_propagates_and_releases_key(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """patch_draft swallows AI recheck outage; confirm_draft propagates it and releases idempotency key."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    create_resp = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": f"idem-{uuid.uuid4().hex}"},
        json={"text": "WikiMe outage contract note."},
    )
    assert create_resp.status_code == 202
    ingest_id = create_resp.json()["ingest_id"]

    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = 'Outage Test',
                proposed_summary = 'Initial summary',
                review_revision = 1
            WHERE id = $1;
            """,
            uuid.UUID(ingest_id),
        )

    async def _boom(**kwargs: Any) -> dict[str, Any]:
        raise AiServiceError("down", status_code=503, code="AI_SERVICE_UNAVAILABLE")

    monkeypatch.setattr(knowledge_harness.ai_client, "recheck_ingest", _boom)

    patched = await client.patch(
        f"/api/v1/ingest/{ingest_id}",
        headers=headers,
        json={"review_revision": 1, "summary": "Updated summary"},
    )
    assert patched.status_code == 200
    next_rev = patched.json()["review_revision"]

    confirm_key = f"idem-confirm-{uuid.uuid4().hex}"
    failed_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers={**headers, "Idempotency-Key": confirm_key},
        json={"review_revision": next_rev},
    )
    assert failed_confirm.status_code == 503
    assert failed_confirm.json()["code"] == "AI_SERVICE_UNAVAILABLE"

    # Reservation was released on error, so retrying with the SAME key succeeds once AI recovers.
    async def _ok(**kwargs: Any) -> dict[str, Any]:
        return {"conflicts": []}

    monkeypatch.setattr(knowledge_harness.ai_client, "recheck_ingest", _ok)
    retry_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers={**headers, "Idempotency-Key": confirm_key},
        json={"review_revision": next_rev},
    )
    assert retry_confirm.status_code == 202


@pytest.mark.asyncio
async def test_confirm_analysis_stale_and_resolve_conflict_non_pending_and_merge_failure(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin 409 ANALYSIS_STALE, 409 CONFLICT_NOT_PENDING, and 502 MERGE_DRAFT_FAILED."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    ws_id = seeded_user["workspace_id"]
    uid = seeded_user["user_id"]

    # ANALYSIS_STALE when workspace knowledge_revision moved past analysis_knowledge_revision.
    create_resp = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": f"idem-{uuid.uuid4().hex}"},
        json={"text": "Stale analysis test."},
    )
    ingest_id = create_resp.json()["ingest_id"]
    async with db_pool.acquire() as conn:
        stale_rev_id = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, source_kind, exact_text, exact_sha256
            )
            VALUES ($1, $2, 'pasted_text', 'Old text', 'sha-old-rev')
            RETURNING id;
            """,
            ws_id,
            uid,
        )
        new_rev_id = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, source_kind, exact_text, exact_sha256
            )
            VALUES ($1, $2, 'pasted_text', 'New text', 'sha-new-rev')
            RETURNING id;
            """,
            ws_id,
            uid,
        )
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = 'Stale Draft',
                proposed_summary = 'Summary',
                review_revision = 1,
                source_revision_id = $2,
                analyzed_source_revision_id = $3
            WHERE id = $1;
            """,
            uuid.UUID(ingest_id),
            new_rev_id,
            stale_rev_id,
        )
    stale_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers={**headers, "Idempotency-Key": f"idem-{uuid.uuid4().hex}"},
        json={"review_revision": 1},
    )
    assert stale_confirm.status_code == 409
    assert stale_confirm.json()["code"] == "ANALYSIS_STALE"

    # Seed existing memory + pending conflict to test MERGE returning None -> 502 MERGE_DRAFT_FAILED,
    # then resolving to KEEP_BOTH and verifying repeat resolve with new key -> 409 CONFLICT_NOT_PENDING.
    async with db_pool.acquire() as conn, conn.transaction():
        existing_item_id = await conn.fetchval(
            """
            INSERT INTO items (
                workspace_id, user_id, title, summary, source_kind, lifecycle_status
            )
            VALUES ($1, $2, 'Existing Atlas', 'Existing summary', 'pasted_text', 'INDEXED')
            RETURNING id;
            """,
            ws_id,
            uid,
        )
        existing_ver_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number, title,
                summary, extracted_text, normalized_content_hash
            )
            VALUES ($1, $2, $3, 1, 'Existing Atlas', 'Existing summary', 'Existing text', 'hash-existing-1')
            RETURNING id;
            """,
            existing_item_id,
            ws_id,
            uid,
        )
        await conn.execute(
            "UPDATE items SET current_version_id = $1 WHERE id = $2;",
            existing_ver_id,
            existing_item_id,
        )
    conflict_repo = ConflictRepository(db_pool)
    conflict = await conflict_repo.create_conflict(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=uuid.UUID(ingest_id),
        existing_item_id=existing_item_id,
        existing_version_id=existing_ver_id,
        similarity_score=0.95,
        match_kind="contradiction",
        requires_resolution=True,
    )

    # Baseline quirk (V1_055): dict(None) raises TypeError at service.py:2524 before _MergeStrategy's 502 guard.
    async def _return_none(**kwargs: Any) -> Any:
        return None

    monkeypatch.setattr(knowledge_harness.ai_client, "generate_merge_draft", _return_none)
    with pytest.raises(TypeError):
        await client.post(
            f"/api/v1/conflicts/{conflict['id']}/resolve",
            headers={**headers, "Idempotency-Key": f"idem-merge-{uuid.uuid4().hex}"},
            json={"action": "MERGE", "review_revision": 1},
        )

    # Baseline quirk (V1_055): _prepare_merge_payload does not wrap AiServiceError into ApiError;
    # it propagates while resolve_conflict releases the idempotency reservation.
    async def _merge_down(**kwargs: Any) -> Any:
        raise AiServiceError("merge down", status_code=503, code="AI_SERVICE_UNAVAILABLE")

    monkeypatch.setattr(knowledge_harness.ai_client, "generate_merge_draft", _merge_down)
    merge_key = f"idem-merge-outage-{uuid.uuid4().hex}"
    with pytest.raises(AiServiceError):
        await client.post(
            f"/api/v1/conflicts/{conflict['id']}/resolve",
            headers={**headers, "Idempotency-Key": merge_key},
            json={"action": "MERGE", "review_revision": 1},
        )
    # Reusing the same key succeeds because resolve_conflict released the reservation on BaseException.
    resolved = await client.post(
        f"/api/v1/conflicts/{conflict['id']}/resolve",
        headers={**headers, "Idempotency-Key": merge_key},
        json={"action": "KEEP_BOTH", "review_revision": 1},
    )
    assert resolved.status_code == 200
    next_rev = resolved.json()["draft"]["review_revision"]

    # Repeating the SAME action returns 200 idempotently; switching action returns 409 CONFLICT_NOT_PENDING.
    same_action = await client.post(
        f"/api/v1/conflicts/{conflict['id']}/resolve",
        headers={**headers, "Idempotency-Key": f"idem-same-{uuid.uuid4().hex}"},
        json={"action": "KEEP_BOTH", "review_revision": next_rev},
    )
    assert same_action.status_code == 200

    diff_action = await client.post(
        f"/api/v1/conflicts/{conflict['id']}/resolve",
        headers={**headers, "Idempotency-Key": f"idem-diff-{uuid.uuid4().hex}"},
        json={"action": "DISCARD_NEW", "review_revision": next_rev},
    )
    assert diff_action.status_code == 409
    assert diff_action.json()["code"] == "CONFLICT_NOT_PENDING"


@pytest.mark.asyncio
async def test_decide_draft_unit_validation_and_not_found(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    """Pin 422 INVALID_CORRECTION_TEXT and 404 UNIT_NOT_FOUND."""
    headers = _auth_headers(knowledge_harness, seeded_user)
    create_resp = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": f"idem-{uuid.uuid4().hex}"},
        json={"text": "Unit decision test."},
    )
    ingest_id = create_resp.json()["ingest_id"]
    missing_unit = str(uuid.uuid4())

    bad_edit = await client.post(
        f"/api/v1/ingest/{ingest_id}/units/{missing_unit}/decision",
        headers=headers,
        json={"action": "edit_correction", "corrected_text": "   ", "review_revision": 1},
    )
    assert bad_edit.status_code == 422
    assert bad_edit.json()["code"] == "INVALID_CORRECTION_TEXT"

    not_found = await client.post(
        f"/api/v1/ingest/{ingest_id}/units/{missing_unit}/decision",
        headers=headers,
        json={"action": "confirm", "review_revision": 1},
    )
    assert not_found.status_code == 404
    assert not_found.json()["code"] == "UNIT_NOT_FOUND"
