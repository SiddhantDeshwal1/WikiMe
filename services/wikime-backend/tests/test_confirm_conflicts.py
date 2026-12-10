"""Integration tests for V1_029 confirm, conflict resolution strategies, and pre-publish recheck."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from app.knowledge.storage import normalize_text_hash
from httpx import AsyncClient
from wikime_db.repositories import (
    ConflictRepository,
    IngestRepository,
    MemoryRepository,
)

from tests.conftest import KnowledgeTestHarness


async def _seed_awaiting_review_draft(
    db_pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str = "New Draft",
    summary: str = "New summary",
    raw_text: str = "New draft text",
    analyzed_at: datetime | None = None,
) -> dict[str, Any]:
    ingest_repo = IngestRepository()
    async with db_pool.acquire() as conn:
        draft = await ingest_repo.create_draft(
            workspace_id=workspace_id,
            user_id=user_id,
            raw_text_input=raw_text,
            conn=conn,
        )
        await ingest_repo.transition_status(ingest_id=draft["id"], to_status="EXTRACTING", conn=conn)
        await ingest_repo.transition_status(ingest_id=draft["id"], to_status="ANALYZING", conn=conn)
        saved = await ingest_repo.save_analysis_result(
            ingest_id=draft["id"],
            proposed_title=title,
            proposed_summary=summary,
            proposed_topics=["TopicA"],
            proposed_entities=["EntityA"],
            proposed_claims=["New claim"],
            now=analyzed_at,
            conn=conn,
        )
        return saved


@pytest.mark.asyncio
async def test_confirm_stale_revision_unresolved_conflicts_and_idempotent_publish(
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

    draft = await _seed_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    ingest_id = draft["id"]

    # Seed existing item + mandatory conflict
    async with db_pool.acquire() as conn:
        existing = await MemoryRepository().publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Existing Item",
            summary="Existing summary",
            extracted_text="Existing text",
            conn=conn,
        )
        conflict = await ConflictRepository().create_conflict(
            ingest_id=ingest_id,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            existing_item_id=existing["item"]["id"],
            existing_version_id=existing["version"]["id"],
            review_revision=1,
            match_kind="HIGH_SIMILARITY",
            similarity_score=0.93,
            requires_resolution=True,
            conn=conn,
        )

    # 1. Stale review_revision -> 409 with latest_draft
    stale = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers=headers,
        json={"review_revision": 99},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "REVIEW_REVISION_CONFLICT"
    assert stale.json()["latest_draft"]["review_revision"] == 1

    # 2. Confirm without resolving mandatory conflict -> 409 UNRESOLVED_CONFLICTS
    unresolved = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers=headers,
        json={"review_revision": 1},
    )
    assert unresolved.status_code == 409
    assert unresolved.json()["code"] == "UNRESOLVED_CONFLICTS"

    # 3. Resolve with REPLACE_EXISTING via inline resolution + Idempotency-Key -> 202 INDEXING
    confirm_payload = {
        "review_revision": 1,
        "resolutions": [
            {"conflict_id": str(conflict["id"]), "action": "REPLACE_EXISTING"}
        ],
    }
    confirm_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers={**headers, "Idempotency-Key": "confirm-1"},
        json=confirm_payload,
    )
    assert confirm_resp.status_code == 202
    assert confirm_resp.json()["status"] == "INDEXING"
    assert confirm_resp.json()["item_id"] is not None
    assert confirm_resp.json()["item_version_id"] is not None

    # Replay same Idempotency-Key returns same 202 without duplicate PUBLISH_MEMORY job
    replay_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers={**headers, "Idempotency-Key": "confirm-1"},
        json=confirm_payload,
    )
    assert replay_resp.status_code == 202
    assert replay_resp.json()["item_version_id"] == confirm_resp.json()["item_version_id"]

    async with db_pool.acquire() as conn:
        jobs = await conn.fetch(
            "SELECT job_type, payload FROM knowledge_jobs WHERE ingest_id = $1 AND job_type = 'PUBLISH_MEMORY';",
            ingest_id,
        )
        assert len(jobs) == 1
        assert str(existing["item"]["id"]) in jobs[0]["payload"]


@pytest.mark.asyncio
async def test_conflict_resolution_merge_keep_both_and_discard_new(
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
        existing = await MemoryRepository().publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Existing Note",
            summary="Existing summary",
            extracted_text="Existing body",
            conn=conn,
        )

    # A. MERGE flow: resolve via POST /conflicts/{id}/resolve -> returns AWAITING_REVIEW rev 2, then confirm
    draft_a = await _seed_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        title="Incoming Note",
        summary="Incoming summary",
    )
    async with db_pool.acquire() as conn:
        conflict_a = await ConflictRepository().create_conflict(
            ingest_id=draft_a["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            existing_item_id=existing["item"]["id"],
            existing_version_id=existing["version"]["id"],
            review_revision=1,
            match_kind="CONTRADICTION",
            similarity_score=0.95,
            requires_resolution=True,
            conn=conn,
        )

    list_resp = await client.get("/api/v1/conflicts", headers=headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()["conflicts"]) == 1

    merge_resp = await client.post(
        f"/api/v1/conflicts/{conflict_a['id']}/resolve",
        headers=headers,
        json={"action": "MERGE", "review_revision": 1},
    )
    assert merge_resp.status_code == 200
    merge_body = merge_resp.json()
    assert merge_body["status"] == "RESOLVED"
    assert merge_body["draft"]["status"] == "AWAITING_REVIEW"
    assert merge_body["draft"]["review_revision"] == 2
    assert merge_body["draft"]["title"] == "Merged Memory Title"
    assert len(knowledge_harness.ai_client.merge_calls) == 1

    # Idempotent repeat of same action returns 200 cleanly
    merge_repeat = await client.post(
        f"/api/v1/conflicts/{conflict_a['id']}/resolve",
        headers=headers,
        json={"action": "MERGE"},
    )
    assert merge_repeat.status_code == 200

    # User reviews merged draft and confirms at review_revision=2 -> 202 INDEXING
    confirm_merged = await client.post(
        f"/api/v1/ingest/{draft_a['id']}/confirm",
        headers=headers,
        json={"review_revision": 2},
    )
    assert confirm_merged.status_code == 202
    assert confirm_merged.json()["status"] == "INDEXING"

    # B. DISCARD_NEW via confirm -> 200 DISCARDED
    draft_b = await _seed_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    async with db_pool.acquire() as conn:
        conflict_b = await ConflictRepository().create_conflict(
            ingest_id=draft_b["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            existing_item_id=existing["item"]["id"],
            existing_version_id=existing["version"]["id"],
            review_revision=1,
            match_kind="EXACT_HASH_DUPLICATE",
            similarity_score=1.0,
            requires_resolution=True,
            conn=conn,
        )

    discard_confirm = await client.post(
        f"/api/v1/ingest/{draft_b['id']}/confirm",
        headers=headers,
        json={
            "review_revision": 1,
            "resolutions": [{"conflict_id": str(conflict_b["id"]), "action": "DISCARD_NEW"}],
        },
    )
    assert discard_confirm.status_code == 200
    assert discard_confirm.json()["status"] == "DISCARDED"


@pytest.mark.asyncio
async def test_confirm_pre_publish_recheck_flags_concurrently_indexed_conflict(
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

    t0 = datetime.now(UTC) - timedelta(minutes=5)
    raw_text = "Unique knowledge payload published concurrently"
    draft = await _seed_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        raw_text=raw_text,
        analyzed_at=t0,
    )

    # Another identical memory gets indexed AFTER analyzed_at
    async with db_pool.acquire() as conn:
        concurrent_item = await MemoryRepository().publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Concurrent Duplicate",
            summary="Same summary",
            extracted_text=raw_text,
            normalized_content_hash=normalize_text_hash(raw_text),
            now=t0 + timedelta(minutes=2),
            conn=conn,
        )

    # Confirm must detect the concurrent duplicate under advisory lock, bump revision, and return 409!
    resp = await client.post(
        f"/api/v1/ingest/{draft['id']}/confirm",
        headers=headers,
        json={"review_revision": 1},
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "PUBLISH_CONFLICT_DETECTED"
    assert body["latest_draft"]["status"] == "AWAITING_REVIEW"
    assert body["latest_draft"]["review_revision"] == 2
    assert len(body["latest_draft"]["conflicts"]) == 1
    assert body["latest_draft"]["conflicts"][0]["match_kind"] == "EXACT_HASH_DUPLICATE"
    assert body["latest_draft"]["conflicts"][0]["existing_item_id"] == str(
        concurrent_item["item"]["id"]
    )

    # Resolve with KEEP_BOTH at rev 2 and confirm -> 202 INDEXING
    cid = body["latest_draft"]["conflicts"][0]["conflict_id"]
    ok_resp = await client.post(
        f"/api/v1/ingest/{draft['id']}/confirm",
        headers=headers,
        json={
            "review_revision": 2,
            "resolutions": [{"conflict_id": cid, "action": "KEEP_BOTH"}],
        },
    )
    assert ok_resp.status_code == 202
    assert ok_resp.json()["status"] == "INDEXING"
