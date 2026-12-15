"""PostgreSQL integration tests for V1_044 A1 canonical item tags, vector sync jobs, and member access cutoff."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import (
    close_pool,
    compute_exact_source_sha256,
    create_pool,
)
from wikime_db.repositories import (
    IngestRepository,
    KnowledgeEvidenceRepository,
    KnowledgeTagSyncRepository,
)
from wikime_db.tags import InvalidTagError

ALL_MANAGED_TABLES = (
    "schema_migrations",
    "knowledge_vector_sync_jobs",
    "knowledge_item_tags",
    "knowledge_chunk_identifiers",
    "knowledge_chunks",
    "knowledge_index_builds",
    "memory_version_assertions",
    "assertion_relationships",
    "assertion_evidence",
    "knowledge_assertions",
    "knowledge_blocks",
    "memory_version_sources",
    "knowledge_source_revisions",
    "ai_token_usage_events",
    "daily_ai_token_usage",
    "api_idempotency_keys",
    "conversation_messages",
    "conversations",
    "conflicts",
    "knowledge_jobs",
    "memory_chunks",
    "upload_sources",
    "ingest_drafts",
    "item_versions",
    "email_webhook_inbox",
    "email_outbox",
    "auth_exchange_codes",
    "oauth_states",
    "oauth_identities",
    "signup_challenges",
    "audit_logs",
    "items",
    "refresh_sessions",
    "workspace_members",
    "user_credentials",
    "users",
    "workspaces",
    "organizations",
)


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for tag sync repository tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL tag sync tests.")
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def clean_pg_url() -> str:
    """Provide a reachable PostgreSQL URL with a clean schema before and after each test."""
    postgres_url = _get_test_postgres_url()
    try:
        conn = await asyncpg.connect(postgres_url, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        if os.getenv("CI"):
            pytest.fail(f"Unable to connect to PostgreSQL in CI: {exc}")
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    try:
        await _drop_all_managed_tables(conn)
    finally:
        await conn.close()

    try:
        yield postgres_url
    finally:
        cleanup = await asyncpg.connect(postgres_url, timeout=5.0)
        try:
            await _drop_all_managed_tables(cleanup)
        finally:
            await cleanup.close()


@pytest_asyncio.fixture
async def db_pool(clean_pg_url: str) -> asyncpg.Pool:
    """Provide a migrated asyncpg pool on a clean schema."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    pool = await create_pool(clean_pg_url, min_size=2, max_size=6)
    try:
        yield pool
    finally:
        await close_pool(pool)


async def _seed_tenant(
    pool: asyncpg.Pool,
    *,
    email: str = "tags@wikime.dev",
    org_name: str = "TagOrg",
) -> dict[str, uuid.UUID]:
    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            org_name,
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Personal') RETURNING id;",
            org_id,
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, 'Tag Tester', CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            email,
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )
    return {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}


async def _seed_active_indexed_item(
    pool: asyncpg.Pool,
    evidence_repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    chunk_text: str,
    identifier: str | None = None,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]

    rev = await evidence_repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=chunk_text,
        exact_sha256=compute_exact_source_sha256(chunk_text),
    )
    blocks = await evidence_repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=[
            {
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(chunk_text),
                "block_text": chunk_text,
            }
        ],
    )
    assertion = await evidence_repo.create_assertion(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        assertion_kind="fact",
        assertion_text=f"Fact for {title}",
        verification_status="SUPPORTED",
        manifest_fingerprint=f"fp:{rev['id']}",
    )
    await evidence_repo.add_assertion_evidence(
        assertion_id=assertion["id"],
        source_revision_id=rev["id"],
        block_id=blocks[0]["id"],
        workspace_id=ws_id,
        user_id=uid,
        char_start=0,
        char_end=min(len(chunk_text), 12),
        quotation=chunk_text[: min(len(chunk_text), 12)],
    )
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=chunk_text,
        source_revision_id=rev["id"],
    )

    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = $2,
                analyzed_source_revision_id = $3
            WHERE id = $1;
            """,
            draft["id"],
            title,
            rev["id"],
        )
        item_id = await conn.fetchval(
            """
            INSERT INTO items (
                user_id, org_id, workspace_id, title, summary,
                status, source_kind, lifecycle_status
            )
            VALUES ($1, $2, $3, $4, 'Summary', 'pending', 'pasted_text', 'INDEXING')
            RETURNING id;
            """,
            uid,
            oid,
            ws_id,
            title,
        )
        version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, 1, $4, 'Summary', $5, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            title,
            chunk_text,
        )

    await evidence_repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )
    build = await evidence_repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(
            f"{item_id}:{version_id}".encode()
        ).hexdigest(),
        expected_chunk_count=1,
    )
    chunks = await evidence_repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": rev["id"],
                "chunk_index": 0,
                "section_heading_path": [],
                "exact_text": chunk_text,
                "contextual_prefix": "",
                "retrieval_text": chunk_text,
            }
        ],
    )
    if identifier:
        pos = chunk_text.find(identifier)
        start = max(0, pos)
        end = start + len(identifier)
        await evidence_repo.insert_chunk_identifiers(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            identifiers=[
                {
                    "chunk_id": chunks[0]["id"],
                    "source_revision_id": rev["id"],
                    "exact_identifier": identifier,
                    "folded_identifier": identifier.casefold(),
                    "char_start": start,
                    "char_end": end,
                }
            ],
        )

    await evidence_repo.transition_build_state(
        build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    await evidence_repo.transition_build_state(
        build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )
    ws_rev = await evidence_repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    activated = await evidence_repo.atomic_activate_version_and_build(
        ingest_id=draft["id"],
        build_id=build["id"],
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=rev["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        assertion_decisions=[{"assertion_id": assertion["id"], "inclusion_status": "INCLUDED"}],
        title=title,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build": activated["build"],
        "chunk": chunks[0],
        "source_revision": rev,
    }


@pytest.mark.asyncio
async def test_set_and_get_item_tags_normalization_noop_and_validation(
    db_pool: asyncpg.Pool,
) -> None:
    tenant = await _seed_tenant(db_pool)
    other = await _seed_tenant(db_pool, email="other@wikime.dev", org_name="OtherOrg")
    evidence_repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tag_repo = KnowledgeTagSyncRepository(db_pool)

    seeded = await _seed_active_indexed_item(
        db_pool,
        evidence_repo,
        ingest_repo,
        tenant=tenant,
        title="Tagged Item",
        chunk_text="Canonical tag persistence verification.",
    )
    item_id = seeded["item_id"]
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    # Untagged item defaults to [] at revision 0
    initial = await tag_repo.get_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id)
    assert initial == {"item_id": item_id, "tags": [], "tag_revision": 0}

    # Setting empty tags when untagged is a no-op (no row, no job)
    noop_empty = await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["   ", ""]
    )
    assert noop_empty == {
        "item_id": item_id,
        "tags": [],
        "tag_revision": 0,
        "changed": False,
    }
    assert await tag_repo.get_vector_sync_job(item_id=item_id) is None

    # First edit normalizes (NFKC, whitespace, casefold, dedup, sort) and enqueues sync job
    first = await tag_repo.set_item_tags(
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        tags=["  Platform\tOps ", "Finance", "finance", ""],
    )
    assert first == {
        "item_id": item_id,
        "tags": ["finance", "platform ops"],
        "tag_revision": 1,
        "changed": True,
    }
    fetched = await tag_repo.get_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id)
    assert fetched == {
        "item_id": item_id,
        "tags": ["finance", "platform ops"],
        "tag_revision": 1,
    }
    job = await tag_repo.get_vector_sync_job(item_id=item_id)
    assert job is not None
    assert job["state"] == "PENDING"
    assert job["target_revision"] == 1
    assert job["applied_revision"] == 0

    # Unchanged normalized tag set is a no-op (does not bump revision)
    same = await tag_repo.set_item_tags(
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        tags=["FINANCE", "platform   ops"],
    )
    assert same == {
        "item_id": item_id,
        "tags": ["finance", "platform ops"],
        "tag_revision": 1,
        "changed": False,
    }

    # Subsequent change bumps tag_revision and target_revision
    second = await tag_repo.set_item_tags(
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        tags=["security"],
    )
    assert second == {
        "item_id": item_id,
        "tags": ["security"],
        "tag_revision": 2,
        "changed": True,
    }
    job_v2 = await tag_repo.get_vector_sync_job(item_id=item_id)
    assert job_v2 is not None
    assert job_v2["target_revision"] == 2

    # Validation errors raise InvalidTagError
    with pytest.raises(InvalidTagError):
        await tag_repo.set_item_tags(
            workspace_id=ws_id,
            user_id=uid,
            item_id=item_id,
            tags=[f"tag-{i}" for i in range(33)],
        )
    with pytest.raises(InvalidTagError):
        await tag_repo.set_item_tags(
            workspace_id=ws_id,
            user_id=uid,
            item_id=item_id,
            tags=["x" * 65],
        )
    with pytest.raises(InvalidTagError):
        await tag_repo.set_item_tags(
            workspace_id=ws_id,
            user_id=uid,
            item_id=item_id,
            tags=["bad\x00tag"],
        )

    # Foreign tenant cannot read or edit
    assert (
        await tag_repo.get_item_tags(
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            item_id=item_id,
        )
        is None
    )
    with pytest.raises(LookupError):
        await tag_repo.set_item_tags(
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            item_id=item_id,
            tags=["stolen"],
        )

    # Soft-deleted item cannot be read or edited
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            item_id,
        )
    assert await tag_repo.get_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id) is None
    with pytest.raises(LookupError):
        await tag_repo.set_item_tags(
            workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["after-delete"]
        )


@pytest.mark.asyncio
async def test_vector_sync_job_claim_complete_requeue_lost_and_fail_backoff(
    db_pool: asyncpg.Pool,
) -> None:
    tenant = await _seed_tenant(db_pool)
    evidence_repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tag_repo = KnowledgeTagSyncRepository(db_pool)

    item_a = (
        await _seed_active_indexed_item(
            db_pool,
            evidence_repo,
            ingest_repo,
            tenant=tenant,
            title="Item A",
            chunk_text="Item A content.",
        )
    )["item_id"]
    item_b = (
        await _seed_active_indexed_item(
            db_pool,
            evidence_repo,
            ingest_repo,
            tenant=tenant,
            title="Item B",
            chunk_text="Item B content.",
        )
    )["item_id"]

    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    await tag_repo.set_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_a, tags=["alpha"])
    await tag_repo.set_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_b, tags=["beta"])

    # Worker 1 claims 1 job; worker 2 skips locked/running job and claims the remaining one
    claimed_1 = await tag_repo.claim_vector_sync_jobs(worker_id="worker-1", limit=1)
    claimed_2 = await tag_repo.claim_vector_sync_jobs(worker_id="worker-2", limit=5)
    assert len(claimed_1) == 1
    assert len(claimed_2) == 1
    assert claimed_1[0]["item_id"] != claimed_2[0]["item_id"]
    assert claimed_1[0]["attempts"] == 1
    assert claimed_2[0]["attempts"] == 1
    assert await tag_repo.claim_vector_sync_jobs(worker_id="worker-3", limit=5) == []

    first_item = claimed_1[0]["item_id"]
    second_item = claimed_2[0]["item_id"]

    # Wrong worker loses lease on complete/fail
    assert (
        await tag_repo.complete_vector_sync_job(
            item_id=first_item, worker_id="wrong-worker", applied_revision=1
        )
        == "LOST"
    )
    assert (
        await tag_repo.fail_vector_sync_job(
            item_id=first_item, worker_id="wrong-worker", error="nope"
        )
        == "LOST"
    )

    # Concurrent tag edit while RUNNING bumps target_revision without dropping RUNNING lease
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=first_item, tags=["alpha", "updated"]
    )
    running_job = await tag_repo.get_vector_sync_job(item_id=first_item)
    assert running_job is not None
    assert running_job["state"] == "RUNNING"
    assert running_job["target_revision"] == 2

    # Completing with stale applied_revision=1 returns REQUEUED at target_revision=2
    outcome_requeue = await tag_repo.complete_vector_sync_job(
        item_id=first_item, worker_id="worker-1", applied_revision=1
    )
    assert outcome_requeue == "REQUEUED"
    requeued_job = await tag_repo.get_vector_sync_job(item_id=first_item)
    assert requeued_job is not None
    assert requeued_job["state"] == "PENDING"
    assert requeued_job["applied_revision"] == 1
    assert requeued_job["target_revision"] == 2
    assert requeued_job["attempts"] == 0

    # Re-claiming and completing at current revision returns DONE
    reclaimed = await tag_repo.claim_vector_sync_jobs(worker_id="worker-1", limit=5)
    assert [j["item_id"] for j in reclaimed] == [first_item]
    assert (
        await tag_repo.complete_vector_sync_job(
            item_id=first_item, worker_id="worker-1", applied_revision=2
        )
        == "DONE"
    )
    done_job = await tag_repo.get_vector_sync_job(item_id=first_item)
    assert done_job is not None
    assert done_job["state"] == "DONE"
    assert done_job["applied_revision"] == 2
    assert done_job["completed_at"] is not None

    # Failing second_item with max_attempts=2 triggers RETRY with future next_attempt_at, then FAILED
    fail_1 = await tag_repo.fail_vector_sync_job(
        item_id=second_item,
        worker_id="worker-2",
        error="qdrant timeout",
        max_attempts=2,
    )
    assert fail_1 == "RETRY"
    retry_job = await tag_repo.get_vector_sync_job(item_id=second_item)
    assert retry_job is not None
    assert retry_job["state"] == "PENDING"
    assert retry_job["attempts"] == 1
    assert retry_job["last_error"] == "qdrant timeout"
    assert retry_job["next_attempt_at"] > datetime.now(UTC)

    # Not due yet while in backoff
    assert await tag_repo.claim_vector_sync_jobs(worker_id="worker-2", limit=5) == []

    # Advance next_attempt_at to make due, re-claim (attempts=2), and fail -> FAILED
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE knowledge_vector_sync_jobs
            SET next_attempt_at = CURRENT_TIMESTAMP - interval '1 second'
            WHERE item_id = $1;
            """,
            second_item,
        )
    due_again = await tag_repo.claim_vector_sync_jobs(
        worker_id="worker-2", limit=5, max_attempts=2
    )
    assert len(due_again) == 1
    assert due_again[0]["attempts"] == 2

    fail_2 = await tag_repo.fail_vector_sync_job(
        item_id=second_item,
        worker_id="worker-2",
        error="qdrant still down",
        max_attempts=2,
    )
    assert fail_2 == "FAILED"
    failed_job = await tag_repo.get_vector_sync_job(item_id=second_item)
    assert failed_job is not None
    assert failed_job["state"] == "FAILED"
    assert failed_job["locked_by"] is None
    assert failed_job["last_error"] == "qdrant still down"

    # Expired RUNNING lease with attempts >= max_attempts is marked FAILED on next claim sweep
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=first_item, tags=["alpha", "v3"]
    )
    claimed_v3 = await tag_repo.claim_vector_sync_jobs(
        worker_id="worker-crash", limit=5, max_attempts=1
    )
    assert len(claimed_v3) == 1
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE knowledge_vector_sync_jobs
            SET locked_until = $2
            WHERE item_id = $1;
            """,
            first_item,
            datetime.now(UTC) - timedelta(seconds=5),
        )
    assert (
        await tag_repo.claim_vector_sync_jobs(
            worker_id="worker-recovery", limit=5, max_attempts=1
        )
        == []
    )
    exhausted = await tag_repo.get_vector_sync_job(item_id=first_item)
    assert exhausted is not None
    assert exhausted["state"] == "FAILED"


@pytest.mark.asyncio
async def test_workspace_membership_revocation_cuts_off_active_retrieval_and_tags(
    db_pool: asyncpg.Pool,
) -> None:
    tenant = await _seed_tenant(db_pool)
    evidence_repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tag_repo = KnowledgeTagSyncRepository(db_pool)

    seeded = await _seed_active_indexed_item(
        db_pool,
        evidence_repo,
        ingest_repo,
        tenant=tenant,
        title="Confidential Architecture",
        chunk_text="Service mesh token TOK_ALPHA_99 routes internal telemetry.",
        identifier="TOK_ALPHA_99",
    )
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    item_id = seeded["item_id"]
    version_id = seeded["version_id"]
    chunk_id = seeded["chunk"]["id"]

    await tag_repo.set_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["security"])

    # While member exists, all active retrieval paths & tag operations succeed
    assert (
        len(
            await evidence_repo.search_active_chunks_fts(
                workspace_id=ws_id, user_id=uid, query_text="TOK_ALPHA_99"
            )
        )
        == 1
    )
    assert (
        len(
            await evidence_repo.search_exact_identifiers(
                workspace_id=ws_id, user_id=uid, terms=["TOK_ALPHA_99"]
            )
        )
        == 1
    )
    assert (
        len(
            await evidence_repo.search_child_chunks_for_versions(
                workspace_id=ws_id,
                user_id=uid,
                item_version_ids=[version_id],
                query_text="telemetry",
            )
        )
        == 1
    )
    assert (
        len(
            await evidence_repo.verify_v2_chunks(
                workspace_id=ws_id, user_id=uid, chunk_ids=[chunk_id]
            )
        )
        == 1
    )
    assert await tag_repo.get_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id) is not None

    # Revoke workspace membership -> immediate cutoff across every _V2_ACTIVE_CHUNK_WHERE path
    async with db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM workspace_members WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            uid,
        )

    assert (
        await evidence_repo.search_active_chunks_fts(
            workspace_id=ws_id, user_id=uid, query_text="TOK_ALPHA_99"
        )
        == []
    )
    assert (
        await evidence_repo.search_exact_identifiers(
            workspace_id=ws_id, user_id=uid, terms=["TOK_ALPHA_99"]
        )
        == []
    )
    assert (
        await evidence_repo.search_child_chunks_for_versions(
            workspace_id=ws_id,
            user_id=uid,
            item_version_ids=[version_id],
            query_text="telemetry",
        )
        == []
    )
    assert (
        await evidence_repo.verify_v2_chunks(
            workspace_id=ws_id, user_id=uid, chunk_ids=[chunk_id]
        )
        == []
    )
    assert await tag_repo.get_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id) is None
    with pytest.raises(LookupError):
        await tag_repo.set_item_tags(
            workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["still-denied"]
        )


@pytest.mark.asyncio
async def test_pg_required_tags_filtering_across_fts_identifiers_and_verify(
    db_pool: asyncpg.Pool,
) -> None:
    tenant = await _seed_tenant(db_pool)
    evidence_repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tag_repo = KnowledgeTagSyncRepository(db_pool)

    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    item_ab = await _seed_active_indexed_item(
        db_pool,
        evidence_repo,
        ingest_repo,
        tenant=tenant,
        title="Item Infra K8s",
        chunk_text="Cluster mesh token K8S_MESH_TOKEN for ingress control.",
        identifier="K8S_MESH_TOKEN",
    )
    item_a = await _seed_active_indexed_item(
        db_pool,
        evidence_repo,
        ingest_repo,
        tenant=tenant,
        title="Item Infra Only",
        chunk_text="Cluster mesh token K8S_MESH_TOKEN for baremetal nodes.",
        identifier="K8S_MESH_TOKEN",
    )
    item_none = await _seed_active_indexed_item(
        db_pool,
        evidence_repo,
        ingest_repo,
        tenant=tenant,
        title="Item Untagged",
        chunk_text="Cluster mesh token K8S_MESH_TOKEN untagged reference.",
        identifier="K8S_MESH_TOKEN",
    )

    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_ab["item_id"], tags=["infra", "k8s"]
    )
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_a["item_id"], tags=["infra"]
    )

    all_chunk_ids = [
        item_ab["chunk"]["id"],
        item_a["chunk"]["id"],
        item_none["chunk"]["id"],
    ]

    # Unfiltered returns all 3
    assert {
        r["item_id"]
        for r in await evidence_repo.search_active_chunks_fts(
            workspace_id=ws_id, user_id=uid, query_text="K8S_MESH_TOKEN"
        )
    } == {item_ab["item_id"], item_a["item_id"], item_none["item_id"]}
    assert {
        r["item_id"]
        for r in await evidence_repo.search_exact_identifiers(
            workspace_id=ws_id, user_id=uid, terms=["K8S_MESH_TOKEN"]
        )
    } == {item_ab["item_id"], item_a["item_id"], item_none["item_id"]}
    assert {
        r["item_id"]
        for r in await evidence_repo.verify_v2_chunks(
            workspace_id=ws_id, user_id=uid, chunk_ids=all_chunk_ids
        )
    } == {item_ab["item_id"], item_a["item_id"], item_none["item_id"]}

    # Single tag returns both tagged items, excludes untagged
    assert {
        r["item_id"]
        for r in await evidence_repo.search_active_chunks_fts(
            workspace_id=ws_id,
            user_id=uid,
            query_text="K8S_MESH_TOKEN",
            required_tags=["infra"],
        )
    } == {item_ab["item_id"], item_a["item_id"]}
    assert {
        r["item_id"]
        for r in await evidence_repo.search_exact_identifiers(
            workspace_id=ws_id,
            user_id=uid,
            terms=["K8S_MESH_TOKEN"],
            required_tags=["infra"],
        )
    } == {item_ab["item_id"], item_a["item_id"]}
    assert {
        r["item_id"]
        for r in await evidence_repo.verify_v2_chunks(
            workspace_id=ws_id,
            user_id=uid,
            chunk_ids=all_chunk_ids,
            required_tags=["infra"],
        )
    } == {item_ab["item_id"], item_a["item_id"]}

    # Multi-tag AND semantics + input normalization
    assert {
        r["item_id"]
        for r in await evidence_repo.search_active_chunks_fts(
            workspace_id=ws_id,
            user_id=uid,
            query_text="K8S_MESH_TOKEN",
            required_tags=["  INFRA ", "K8S"],
        )
    } == {item_ab["item_id"]}
    assert {
        r["item_id"]
        for r in await evidence_repo.search_exact_identifiers(
            workspace_id=ws_id,
            user_id=uid,
            terms=["K8S_MESH_TOKEN"],
            required_tags=["infra", "k8s"],
        )
    } == {item_ab["item_id"]}
    assert {
        r["item_id"]
        for r in await evidence_repo.verify_v2_chunks(
            workspace_id=ws_id,
            user_id=uid,
            chunk_ids=all_chunk_ids,
            required_tags=["infra", "k8s"],
        )
    } == {item_ab["item_id"]}

    # Non-matching tag returns empty
    assert (
        await evidence_repo.search_active_chunks_fts(
            workspace_id=ws_id,
            user_id=uid,
            query_text="K8S_MESH_TOKEN",
            required_tags=["finance"],
        )
        == []
    )
    assert (
        await evidence_repo.search_exact_identifiers(
            workspace_id=ws_id,
            user_id=uid,
            terms=["K8S_MESH_TOKEN"],
            required_tags=["finance"],
        )
        == []
    )
    assert (
        await evidence_repo.verify_v2_chunks(
            workspace_id=ws_id,
            user_id=uid,
            chunk_ids=all_chunk_ids,
            required_tags=["finance"],
        )
        == []
    )
