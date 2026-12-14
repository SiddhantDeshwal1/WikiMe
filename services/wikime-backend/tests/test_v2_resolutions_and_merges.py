"""PG 18 integration tests for Phase 5 Stage 5.3 assertion-scoped resolutions, merge lifecycle, and stale-decision recheck."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from app.knowledge.schemas import (
    ConfirmResolutionItem,
    ConflictResolveRequest,
)
from httpx import AsyncClient
from wikime_db.hashing import compute_approx_fingerprint, compute_exact_source_sha256
from wikime_db.repositories import (
    AssertionConflictRepository,
    ConflictRepository,
    IngestRepository,
    KnowledgeEvidenceRepository,
    MemoryRepository,
)

from tests.conftest import KnowledgeTestHarness, create_user_with_workspace


def _auth_headers(harness: KnowledgeTestHarness, user: dict[str, Any]) -> dict[str, str]:
    token = harness.issue_token(
        user_id=user["user_id"],
        email=user["email"],
        org_id=user["org_id"],
        workspace_id=user["workspace_id"],
        role=str(user.get("role", "owner")),
    )
    return {"Authorization": f"Bearer {token}"}


async def _seed_revision_with_assertions(
    conn: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    ingest_id: uuid.UUID | None,
    source_text: str,
    assertion_texts: list[str],
) -> dict[str, Any]:
    evidence_repo = KnowledgeEvidenceRepository()
    rev = await evidence_repo.create_source_revision(
        workspace_id=workspace_id,
        user_id=user_id,
        ingest_id=ingest_id,
        source_kind="pasted_text",
        exact_text=source_text,
        exact_sha256=compute_exact_source_sha256(source_text),
        approx_fingerprint=compute_approx_fingerprint(source_text),
        provenance_quality="exact_original",
        conn=conn,
    )
    await evidence_repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "heading_path": [],
                "char_start": 0,
                "char_end": len(source_text),
                "block_text": source_text,
            }
        ],
        conn=conn,
    )
    t0 = datetime.now(UTC)
    assertions: list[dict[str, Any]] = []
    for idx, text in enumerate(assertion_texts):
        assertion = await evidence_repo.create_assertion(
            source_revision_id=rev["id"],
            workspace_id=workspace_id,
            user_id=user_id,
            assertion_kind="fact",
            assertion_text=text,
            manifest_fingerprint=f"sha256:manifest-{rev['id']}-{idx}",
            verification_status="SUPPORTED",
            now=t0 + timedelta(seconds=idx),
            conn=conn,
        )
        assertions.append(assertion)
    return {"revision": rev, "assertions": assertions}


async def _seed_v2_memory(
    db_pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    org_id: uuid.UUID | None,
    title: str = "Service Config Policy",
    summary: str = "Redis TTL is 300 seconds and Postgres runs on port 5432.",
    assertion_texts: list[str] | None = None,
) -> dict[str, Any]:
    texts = assertion_texts or [
        "Redis TTL is 300 seconds.",
        "Primary PostgreSQL listens on port 5432.",
        "Session eviction uses allkeys-lru.",
    ]
    source_text = " ".join(texts)
    mem_repo = MemoryRepository()
    evidence_repo = KnowledgeEvidenceRepository()
    async with db_pool.acquire() as conn, conn.transaction():
        published = await mem_repo.publish_item_version(
            workspace_id=workspace_id,
            user_id=user_id,
            org_id=org_id,
            title=title,
            summary=summary,
            extracted_text=source_text,
            source_kind="pasted_text",
            normalized_content_hash=compute_approx_fingerprint(source_text),
            topics=["Infrastructure"],
            entities=["Redis", "PostgreSQL"],
            claims=texts,
            conn=conn,
        )
        seeded = await _seed_revision_with_assertions(
            conn,
            workspace_id=workspace_id,
            user_id=user_id,
            ingest_id=None,
            source_text=source_text,
            assertion_texts=texts,
        )
        version_id = published["version"]["id"]
        await evidence_repo.record_memory_version_sources(
            item_version_id=version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            sources=[{"source_revision_id": seeded["revision"]["id"], "source_role": "primary"}],
            conn=conn,
        )
        await evidence_repo.record_memory_version_assertions(
            item_version_id=version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            assertions=[
                {"assertion_id": a["id"], "inclusion_status": "INCLUDED"}
                for a in seeded["assertions"]
            ],
            conn=conn,
        )
    return {
        "item": published["item"],
        "version": published["version"],
        **seeded,
    }


async def _seed_v2_draft(
    db_pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str = "Updated Service Config",
    summary: str = "Redis TTL is 900 seconds.",
    assertion_texts: list[str] | None = None,
) -> dict[str, Any]:
    texts = assertion_texts or ["Redis TTL is 900 seconds."]
    source_text = " ".join(texts)
    ingest_repo = IngestRepository()
    async with db_pool.acquire() as conn, conn.transaction():
        draft = await ingest_repo.create_draft(
            workspace_id=workspace_id,
            user_id=user_id,
            raw_text_input=source_text,
            conn=conn,
        )
        seeded = await _seed_revision_with_assertions(
            conn,
            workspace_id=workspace_id,
            user_id=user_id,
            ingest_id=draft["id"],
            source_text=source_text,
            assertion_texts=texts,
        )
        rev_id = seeded["revision"]["id"]
        await conn.execute(
            "UPDATE ingest_drafts SET source_revision_id = $2 WHERE id = $1;",
            draft["id"],
            rev_id,
        )
        await ingest_repo.transition_status(
            ingest_id=draft["id"],
            to_status="EXTRACTING",
            conn=conn,
        )
        await ingest_repo.transition_status(
            ingest_id=draft["id"],
            to_status="ANALYZING",
            conn=conn,
        )
        saved = await ingest_repo.save_analysis_result(
            ingest_id=draft["id"],
            proposed_title=title,
            proposed_summary=summary,
            proposed_topics=["Infrastructure"],
            proposed_entities=["Redis"],
            proposed_claims=texts,
            analyzed_source_revision_id=rev_id,
            analyzed_manifest_fingerprint="sha256:manifest-draft",
            analyzed_knowledge_revision=1,
            conn=conn,
        )
    return {"draft": saved, **seeded}


@pytest.mark.asyncio
async def test_legacy_memory_scope_default_and_compatibility(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    req = ConflictResolveRequest.model_validate({"action": "KEEP_BOTH"})
    assert req.target_scope == "memory"
    assert req.target_assertion_id is None
    assert req.incoming_assertion_id is None
    assert req.relationship_id is None
    assert req.expected_version_id is None

    item = ConfirmResolutionItem.model_validate(
        {"conflict_id": str(uuid.uuid4()), "action": "REPLACE_EXISTING"}
    )
    assert item.target_scope == "memory"

    headers = _auth_headers(knowledge_harness, seeded_user)
    mem = await _seed_v2_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
    )
    draft_data = await _seed_v2_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    async with db_pool.acquire() as conn:
        conflict = await ConflictRepository().create_conflict(
            ingest_id=draft_data["draft"]["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            existing_item_id=mem["item"]["id"],
            existing_version_id=mem["version"]["id"],
            review_revision=1,
            match_kind="HIGH_SIMILARITY",
            similarity_score=0.91,
            requires_resolution=True,
            conn=conn,
        )

    resp = await client.post(
        f"/api/v1/conflicts/{conflict['id']}/resolve",
        headers=headers,
        json={"action": "KEEP_BOTH"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "RESOLVED"
    assert body["target_scope"] == "memory"
    assert body["relationship_id"] is None
    assert body["superseded_assertion_id"] is None
    assert body["preserved_assertion_ids"] == []


@pytest.mark.asyncio
async def test_assertion_scope_replace_existing_preserves_siblings_and_enforces_validation(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers_a = _auth_headers(knowledge_harness, seeded_user)
    user_b = await create_user_with_workspace(db_pool, email="other-s3@wikime.dev")

    mem_a = await _seed_v2_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
    )
    mem_other = await _seed_v2_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
        title="Other Memory",
        summary="Other summary",
        assertion_texts=["Kafka retention is 7 days."],
    )
    mem_b = await _seed_v2_memory(
        db_pool,
        workspace_id=user_b["workspace_id"],
        user_id=user_b["user_id"],
        org_id=user_b["org_id"],
        title="Tenant B Memory",
        summary="Tenant B summary",
        assertion_texts=["Tenant B secret assertion."],
    )

    draft_data = await _seed_v2_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    a1_id = mem_a["assertions"][0]["id"]
    a2_id = mem_a["assertions"][1]["id"]
    a3_id = mem_a["assertions"][2]["id"]
    b1_id = draft_data["assertions"][0]["id"]

    async with db_pool.acquire() as conn:
        outcome = await AssertionConflictRepository().persist_relationship_outcome(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            incoming_assertion_id=b1_id,
            existing_assertion_id=a1_id,
            relationship_type="CONTRADICTORY",
            explanation="Redis TTL changed from 300s to 900s.",
            requires_resolution=True,
            similarity_score=0.94,
            ingest_id=draft_data["draft"]["id"],
            existing_item_id=mem_a["item"]["id"],
            existing_version_id=mem_a["version"]["id"],
            review_revision=1,
            conn=conn,
        )
        rel_id = outcome["id"]
        conflict_id = outcome["conflict_id"]
        # Also create a bare conflict without claim_comparison assertion IDs to test 422
        bare_conflict = await ConflictRepository().create_conflict(
            ingest_id=draft_data["draft"]["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            existing_item_id=mem_a["item"]["id"],
            existing_version_id=mem_a["version"]["id"],
            review_revision=1,
            match_kind="CONTRADICTION",
            similarity_score=0.9,
            requires_resolution=True,
            conn=conn,
        )

    # 1. Missing target_assertion_id -> 422 TARGET_ASSERTION_REQUIRED
    missing_target = await client.post(
        f"/api/v1/conflicts/{bare_conflict['id']}/resolve",
        headers=headers_a,
        json={"action": "REPLACE_EXISTING", "target_scope": "assertion"},
    )
    assert missing_target.status_code == 422
    assert missing_target.json()["code"] == "TARGET_ASSERTION_REQUIRED"

    # 2. Target assertion belonging to wrong memory or other tenant -> 404 INVALID_SUPERSEDES_TARGET
    for bad_target in (mem_other["assertions"][0]["id"], mem_b["assertions"][0]["id"], uuid.uuid4()):
        bad_resp = await client.post(
            f"/api/v1/conflicts/{conflict_id}/resolve",
            headers=headers_a,
            json={
                "action": "REPLACE_EXISTING",
                "target_scope": "assertion",
                "target_assertion_id": str(bad_target),
                "incoming_assertion_id": str(b1_id),
            },
        )
        assert bad_resp.status_code == 404
        assert bad_resp.json()["code"] == "INVALID_SUPERSEDES_TARGET"

    # 3. Valid assertion-scoped REPLACE_EXISTING supersedes ONLY A1 and preserves A2, A3
    resolve_resp = await client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        headers=headers_a,
        json={
            "action": "REPLACE_EXISTING",
            "target_scope": "assertion",
            "target_assertion_id": str(a1_id),
            "incoming_assertion_id": str(b1_id),
            "relationship_id": str(rel_id),
            "expected_version_id": str(mem_a["version"]["id"]),
            "review_revision": 1,
        },
    )
    assert resolve_resp.status_code == 200
    body = resolve_resp.json()
    assert body["status"] == "RESOLVED"
    assert body["target_scope"] == "assertion"
    assert body["relationship_id"] == str(rel_id)
    assert body["superseded_assertion_id"] == str(a1_id)
    assert str(a1_id) not in body["preserved_assertion_ids"]
    assert str(a2_id) in body["preserved_assertion_ids"]
    assert str(a3_id) in body["preserved_assertion_ids"]

    async with db_pool.acquire() as conn:
        mva_rows = await conn.fetch(
            """
            SELECT assertion_id, inclusion_status, superseded_by_assertion_id, relationship_id
            FROM memory_version_assertions
            WHERE item_version_id = $1;
            """,
            mem_a["version"]["id"],
        )
        by_aid = {r["assertion_id"]: r for r in mva_rows}
        assert by_aid[a1_id]["inclusion_status"] == "SUPERSEDED"
        assert by_aid[a1_id]["superseded_by_assertion_id"] == b1_id
        assert by_aid[a2_id]["inclusion_status"] == "INCLUDED"
        assert by_aid[a3_id]["inclusion_status"] == "INCLUDED"
        assert by_aid[b1_id]["inclusion_status"] == "INCLUDED"

        rel_row = await conn.fetchrow(
            "SELECT * FROM assertion_relationships WHERE id = $1;",
            rel_id,
        )
        assert rel_row is not None
        assert rel_row["resolution_status"] == "RESOLVED"
        assert rel_row["resolution_action"] == "REPLACE_EXISTING"
        assert rel_row["decision_actor_id"] == seeded_user["user_id"]
        assert rel_row["decision_at"] is not None

        conflict_row = await conn.fetchrow("SELECT * FROM conflicts WHERE id = $1;", conflict_id)
        assert conflict_row is not None
        assert conflict_row["resolution_status"] == "RESOLVED"
        assert conflict_row["resolution_action"] == "REPLACE_EXISTING"


@pytest.mark.asyncio
async def test_stale_expected_version_id_returns_409_memory_version_conflict(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    mem = await _seed_v2_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
    )
    v1_id = mem["version"]["id"]
    a1_id = mem["assertions"][0]["id"]
    draft_data = await _seed_v2_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    b1_id = draft_data["assertions"][0]["id"]

    async with db_pool.acquire() as conn:
        outcome = await AssertionConflictRepository().persist_relationship_outcome(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            incoming_assertion_id=b1_id,
            existing_assertion_id=a1_id,
            relationship_type="CONTRADICTORY",
            requires_resolution=True,
            similarity_score=0.92,
            ingest_id=draft_data["draft"]["id"],
            existing_item_id=mem["item"]["id"],
            existing_version_id=v1_id,
            review_revision=1,
            conn=conn,
        )
        # Advance memory to v2 concurrently
        v2_published = await MemoryRepository().publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            org_id=seeded_user["org_id"],
            target_item_id=mem["item"]["id"],
            title="Service Config Policy v2",
            summary="Concurrently updated summary.",
            extracted_text="Concurrent update.",
            conn=conn,
        )
    v2_id = v2_published["version"]["id"]

    stale_resp = await client.post(
        f"/api/v1/conflicts/{outcome['conflict_id']}/resolve",
        headers=headers,
        json={
            "action": "REPLACE_EXISTING",
            "target_scope": "assertion",
            "target_assertion_id": str(a1_id),
            "incoming_assertion_id": str(b1_id),
            "expected_version_id": str(v1_id),
        },
    )
    assert stale_resp.status_code == 409
    assert stale_resp.json()["code"] == "MEMORY_VERSION_CONFLICT"
    assert stale_resp.json()["expected_version_id"] == str(v1_id)
    assert stale_resp.json()["current_version_id"] == str(v2_id)


@pytest.mark.asyncio
async def test_assertion_scope_keep_both_and_discard_new_and_inline_confirm(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    mem = await _seed_v2_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
    )
    a1_id = mem["assertions"][0]["id"]
    a2_id = mem["assertions"][1]["id"]

    # A. Inline confirm with target_scope="assertion" and KEEP_BOTH
    draft_keep = await _seed_v2_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        title="Complementary Draft",
        summary="Staging Redis TTL is 900 seconds.",
        assertion_texts=["Staging Redis TTL is 900 seconds."],
    )
    b_keep_id = draft_keep["assertions"][0]["id"]
    async with db_pool.acquire() as conn:
        rel_keep = await AssertionConflictRepository().persist_relationship_outcome(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            incoming_assertion_id=b_keep_id,
            existing_assertion_id=a1_id,
            relationship_type="COMPLEMENTARY",
            requires_resolution=True,
            similarity_score=0.88,
            ingest_id=draft_keep["draft"]["id"],
            existing_item_id=mem["item"]["id"],
            existing_version_id=mem["version"]["id"],
            review_revision=1,
            conn=conn,
        )

    confirm_resp = await client.post(
        f"/api/v1/ingest/{draft_keep['draft']['id']}/confirm",
        headers=headers,
        json={
            "review_revision": 1,
            "resolutions": [
                {
                    "conflict_id": str(rel_keep["conflict_id"]),
                    "action": "KEEP_BOTH",
                    "target_scope": "assertion",
                    "target_assertion_id": str(a1_id),
                    "incoming_assertion_id": str(b_keep_id),
                    "relationship_id": str(rel_keep["id"]),
                    "expected_version_id": str(mem["version"]["id"]),
                }
            ],
        },
    )
    assert confirm_resp.status_code == 202
    assert confirm_resp.json()["status"] == "INDEXING"

    async with db_pool.acquire() as conn:
        rel_keep_row = await conn.fetchrow(
            "SELECT * FROM assertion_relationships WHERE id = $1;",
            rel_keep["id"],
        )
        assert rel_keep_row is not None
        assert rel_keep_row["resolution_status"] == "RESOLVED"
        assert rel_keep_row["resolution_action"] == "KEEP_BOTH"
        assert rel_keep_row["decision_actor_id"] == seeded_user["user_id"]
        assert rel_keep_row["decision_at"] is not None

        mva_rows = await conn.fetch(
            "SELECT assertion_id, inclusion_status FROM memory_version_assertions WHERE item_version_id = $1;",
            mem["version"]["id"],
        )
        assert {r["assertion_id"]: r["inclusion_status"] for r in mva_rows}[a1_id] == "INCLUDED"
        assert {r["assertion_id"]: r["inclusion_status"] for r in mva_rows}[a2_id] == "INCLUDED"

    # B. DISCARD_NEW in assertion scope updates relationship to DISCARDED and discards draft
    draft_discard = await _seed_v2_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        title="Discarded Draft",
        summary="Redis TTL is 10 seconds.",
        assertion_texts=["Redis TTL is 10 seconds."],
    )
    b_disc_id = draft_discard["assertions"][0]["id"]
    async with db_pool.acquire() as conn:
        rel_disc = await AssertionConflictRepository().persist_relationship_outcome(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            incoming_assertion_id=b_disc_id,
            existing_assertion_id=a1_id,
            relationship_type="CONTRADICTORY",
            requires_resolution=True,
            similarity_score=0.95,
            ingest_id=draft_discard["draft"]["id"],
            existing_item_id=mem["item"]["id"],
            existing_version_id=mem["version"]["id"],
            review_revision=1,
            conn=conn,
        )

    disc_resp = await client.post(
        f"/api/v1/conflicts/{rel_disc['conflict_id']}/resolve",
        headers=headers,
        json={
            "action": "DISCARD_NEW",
            "target_scope": "assertion",
            "relationship_id": str(rel_disc["id"]),
        },
    )
    assert disc_resp.status_code == 200
    disc_body = disc_resp.json()
    assert disc_body["target_scope"] == "assertion"
    assert disc_body["relationship_id"] == str(rel_disc["id"])
    assert disc_body["draft"]["status"] == "DISCARDED"

    async with db_pool.acquire() as conn:
        rel_disc_row = await conn.fetchrow(
            "SELECT * FROM assertion_relationships WHERE id = $1;",
            rel_disc["id"],
        )
        assert rel_disc_row is not None
        assert rel_disc_row["resolution_status"] == "DISCARDED"
        assert rel_disc_row["resolution_action"] == "DISCARD_NEW"
        assert rel_disc_row["decision_actor_id"] == seeded_user["user_id"]
        assert rel_disc_row["decision_at"] is not None


@pytest.mark.asyncio
async def test_merge_preserves_both_sources_supersedes_stale_decisions_and_blocks_stale_publish(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    mem = await _seed_v2_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
    )
    existing_item_id = mem["item"]["id"]
    existing_ver_id = mem["version"]["id"]
    existing_rev_id = mem["revision"]["id"]
    a1_id = mem["assertions"][0]["id"]
    a2_id = mem["assertions"][1]["id"]

    draft_data = await _seed_v2_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        title="Incoming Config Update",
        summary="Redis TTL is 900 seconds and Postgres runs on port 5433.",
        assertion_texts=[
            "Redis TTL is 900 seconds.",
            "Primary PostgreSQL listens on port 5433.",
        ],
    )
    ingest_id = draft_data["draft"]["id"]
    incoming_rev_id = draft_data["revision"]["id"]
    b1_id = draft_data["assertions"][0]["id"]
    b2_id = draft_data["assertions"][1]["id"]

    async with db_pool.acquire() as conn:
        # 1. Explicit resolved user decision on pair (b1, a1)
        resolved_pair = await AssertionConflictRepository().persist_relationship_outcome(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            incoming_assertion_id=b1_id,
            existing_assertion_id=a1_id,
            relationship_type="TEMPORAL_CHANGE",
            requires_resolution=True,
            similarity_score=0.90,
            ingest_id=ingest_id,
            existing_item_id=existing_item_id,
            existing_version_id=existing_ver_id,
            review_revision=1,
            conn=conn,
        )
        # 2. Pending disagreement on pair (b2, a2)
        pending_pair = await AssertionConflictRepository().persist_relationship_outcome(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            incoming_assertion_id=b2_id,
            existing_assertion_id=a2_id,
            relationship_type="CONTRADICTORY",
            requires_resolution=True,
            similarity_score=0.94,
            ingest_id=ingest_id,
            existing_item_id=existing_item_id,
            existing_version_id=existing_ver_id,
            review_revision=1,
            conn=conn,
        )

    keep_resp = await client.post(
        f"/api/v1/conflicts/{resolved_pair['conflict_id']}/resolve",
        headers=headers,
        json={
            "action": "KEEP_BOTH",
            "target_scope": "assertion",
            "relationship_id": str(resolved_pair["id"]),
            "review_revision": 1,
        },
    )
    assert keep_resp.status_code == 200

    # Trigger MERGE on pending_pair's conflict
    merge_resp = await client.post(
        f"/api/v1/conflicts/{pending_pair['conflict_id']}/resolve",
        headers=headers,
        json={"action": "MERGE", "review_revision": 1},
    )
    assert merge_resp.status_code == 200
    merge_body = merge_resp.json()
    merged_draft = merge_body["draft"]
    assert merged_draft["status"] == "AWAITING_REVIEW"
    assert merged_draft["review_revision"] == 2
    assert merged_draft["analysis_status"] == "STALE"
    merged_rev_id = uuid.UUID(merged_draft["source_revision_id"])
    assert merged_rev_id != incoming_rev_id

    # Existing memory remains active & untouched at old version
    mem_detail = await client.get(f"/api/v1/memories/{existing_item_id}", headers=headers)
    assert mem_detail.status_code == 200
    assert mem_detail.json()["current_version_id"] == str(existing_ver_id)
    assert mem_detail.json()["lifecycle_status"] == "INDEXED"

    # Search still finds the existing memory at old version
    search_resp = await client.get("/api/v1/search?q=Service+Config+Policy", headers=headers)
    assert search_resp.status_code == 200
    assert any(r["item_id"] == str(existing_item_id) for r in search_resp.json()["results"])

    async with db_pool.acquire() as conn:
        merged_ver_id = uuid.UUID(merged_draft["item_version_id"])
        ver_row = await conn.fetchrow(
            "SELECT status, model_metadata, created_from_version_id FROM item_versions WHERE id = $1;",
            merged_ver_id,
        )
        assert ver_row is not None
        assert ver_row["status"] == "AWAITING_REVIEW"
        assert ver_row["created_from_version_id"] == existing_ver_id

        mvs_rows = await conn.fetch(
            "SELECT source_revision_id, source_role FROM memory_version_sources WHERE item_version_id = $1;",
            merged_ver_id,
        )
        mvs_rev_ids = {r["source_revision_id"] for r in mvs_rows}
        assert existing_rev_id in mvs_rev_ids
        assert incoming_rev_id in mvs_rev_ids
        assert merged_rev_id in mvs_rev_ids

        merged_ksr = await conn.fetchrow(
            "SELECT provenance_quality, predecessor_revision_id, metadata FROM knowledge_source_revisions WHERE id = $1;",
            merged_rev_id,
        )
        assert merged_ksr is not None
        assert merged_ksr["provenance_quality"] == "user_correction"
        assert merged_ksr["predecessor_revision_id"] == incoming_rev_id

        # Resolved decision stayed RESOLVED; stale PENDING relationship on incoming revision is SUPERSEDED_BY_EDIT
        resolved_rel_row = await conn.fetchrow(
            "SELECT resolution_status FROM assertion_relationships WHERE id = $1;",
            resolved_pair["id"],
        )
        assert resolved_rel_row is not None
        assert resolved_rel_row["resolution_status"] == "RESOLVED"

        pending_rel_row = await conn.fetchrow(
            "SELECT resolution_status FROM assertion_relationships WHERE id = $1;",
            pending_pair["id"],
        )
        assert pending_rel_row is not None
        assert pending_rel_row["resolution_status"] == "SUPERSEDED_BY_EDIT"

    # Stale confirm at old revision -> 409 REVIEW_REVISION_CONFLICT
    stale_rev_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers=headers,
        json={"review_revision": 1},
    )
    assert stale_rev_confirm.status_code == 409
    assert stale_rev_confirm.json()["code"] == "REVIEW_REVISION_CONFLICT"

    # Confirm at rev 2 before re-analysis -> 409 ANALYSIS_STALE
    stale_analysis_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers=headers,
        json={"review_revision": 2},
    )
    assert stale_analysis_confirm.status_code == 409
    assert stale_analysis_confirm.json()["code"] == "ANALYSIS_STALE"

    # Once re-analyzed on the merged source revision, confirm at rev 2 succeeds -> 202 INDEXING
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET analyzed_source_revision_id = source_revision_id,
                analyzed_at = NOW()
            WHERE id = $1;
            """,
            ingest_id,
        )

    ok_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers=headers,
        json={"review_revision": 2},
    )
    assert ok_confirm.status_code == 202
    assert ok_confirm.json()["status"] == "INDEXING"


@pytest.mark.asyncio
async def test_patch_draft_summary_edit_supersedes_pending_assertion_decisions(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    mem = await _seed_v2_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
    )
    draft_data = await _seed_v2_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    async with db_pool.acquire() as conn:
        outcome = await AssertionConflictRepository().persist_relationship_outcome(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            incoming_assertion_id=draft_data["assertions"][0]["id"],
            existing_assertion_id=mem["assertions"][0]["id"],
            relationship_type="CONTRADICTORY",
            requires_resolution=True,
            similarity_score=0.91,
            ingest_id=draft_data["draft"]["id"],
            existing_item_id=mem["item"]["id"],
            existing_version_id=mem["version"]["id"],
            review_revision=1,
            conn=conn,
        )

    patch_resp = await client.patch(
        f"/api/v1/ingest/{draft_data['draft']['id']}",
        headers=headers,
        json={
            "review_revision": 1,
            "summary": "Edited presentation summary triggering recheck.",
        },
    )
    assert patch_resp.status_code == 200
    patch_body = patch_resp.json()
    assert patch_body["status"] == "AWAITING_REVIEW"
    assert patch_body["review_revision"] == 2

    async with db_pool.acquire() as conn:
        rel_row = await conn.fetchrow(
            "SELECT resolution_status FROM assertion_relationships WHERE id = $1;",
            outcome["id"],
        )
        assert rel_row is not None
        assert rel_row["resolution_status"] == "SUPERSEDED_BY_EDIT"

        conflict_row = await conn.fetchrow(
            "SELECT resolution_status FROM conflicts WHERE id = $1;",
            outcome["conflict_id"],
        )
        assert conflict_row is not None
        assert conflict_row["resolution_status"] == "SUPERSEDED_BY_EDIT"
