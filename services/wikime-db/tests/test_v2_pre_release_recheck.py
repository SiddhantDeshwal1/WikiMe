"""PostgreSQL 18 integration tests for Phase 10 Stage 10.3 pre-release evidence recheck."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import close_pool, compute_exact_source_sha256, create_pool
from wikime_db.pool import acquire_workspace_lock
from wikime_db.repositories import IngestRepository, KnowledgeEvidenceRepository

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
            pytest.fail("POSTGRES_URL must be set in CI for repository tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL repository tests.")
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
    email: str = "phase10@wikime.dev",
    org_name: str = "WikiMe",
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
            VALUES ($1, 'Phase 10 Tester', CURRENT_TIMESTAMP)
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


async def _create_source(
    repo: KnowledgeEvidenceRepository,
    *,
    tenant: dict[str, uuid.UUID],
    text: str,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
        metadata={},
    )
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=[
            {
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(text),
                "block_text": text,
            }
        ],
    )
    return {"source_revision": rev, "blocks": blocks}


async def _publish_item_version(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    source: dict[str, Any],
    existing_item_id: uuid.UUID | None = None,
    prior_version_id: uuid.UUID | None = None,
    prior_build_id: uuid.UUID | None = None,
    version_number: int = 1,
    now: datetime | None = None,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]
    rev = source["source_revision"]
    block_id = source["blocks"][0]["id"]

    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=rev["exact_text"],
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
        if existing_item_id is None:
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
        else:
            item_id = existing_item_id

        version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status, created_from_version_id
            )
            VALUES ($1, $2, $3, $4, $5, 'Summary', $6, 'INDEXING', $7)
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            version_number,
            title,
            rev["exact_text"],
            prior_version_id,
        )

    await repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )

    build = await repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(
            f"{item_id}:{version_id}:{uuid.uuid4()}".encode()
        ).hexdigest(),
        expected_chunk_count=1,
    )
    chunks = await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": rev["id"],
                "chunk_index": 0,
                "parent_block_id": block_id,
                "section_heading_path": [],
                "source_spans": [{"start": 0, "end": len(rev["exact_text"])}],
                "exact_text": rev["exact_text"],
                "contextual_prefix": "",
                "retrieval_text": rev["exact_text"],
            }
        ],
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="BUILDING",
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="VALIDATED",
    )

    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    activated = await repo.atomic_activate_version_and_build(
        ingest_id=draft["id"],
        build_id=build["id"],
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=rev["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        expected_prior_version_id=prior_version_id,
        expected_prior_build_id=prior_build_id,
        title=title,
        summary="Summary",
        now=now,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build": activated["build"],
        "chunks": chunks,
        "source_revision": rev,
        "knowledge_revision": activated["knowledge_revision"],
    }


@pytest.mark.asyncio
async def test_recheck_valid_active_refs_and_lock_free(
    db_pool: asyncpg.Pool,
) -> None:
    """Valid active refs with matching knowledge revision return valid=True and never block on locks."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="valid_recheck@wikime.dev", org_name="ValidOrg")

    src = await _create_source(repo, tenant=tenant, text="Production runbook v1.")
    pub = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Runbook",
        source=src,
    )

    ref = {
        "source_revision_id": pub["source_revision"]["id"],
        "item_id": pub["item_id"],
        "item_version_id": pub["version_id"],
        "build_id": pub["build"]["id"],
        "chunk_id": pub["chunks"][0]["id"],
        "is_historical": False,
    }

    # Hold the workspace advisory lock on another connection to prove recheck_evidence_revisions
    # does not acquire advisory locks or block behind writers.
    async with db_pool.acquire() as lock_conn, lock_conn.transaction():
        await acquire_workspace_lock(lock_conn, tenant["workspace_id"], tenant["user_id"])
        result = await repo.recheck_evidence_revisions(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            evidence_refs=[ref],
            expected_knowledge_revision=pub["knowledge_revision"],
        )

    assert result["valid"] is True
    assert result["stale_reasons"] == []
    assert result["workspace_knowledge_revision"] == pub["knowledge_revision"]
    assert isinstance(result["checked_at"], str)
    datetime.fromisoformat(result["checked_at"])


@pytest.mark.asyncio
async def test_recheck_catches_concurrent_publication_and_revision_drift(
    db_pool: asyncpg.Pool,
) -> None:
    """Concurrent edit/publication updating version, build, or workspace revision fails recheck."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="drift@wikime.dev", org_name="DriftOrg")

    src_v1 = await _create_source(repo, tenant=tenant, text="API timeout is 30 seconds.")
    pub_v1 = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="API Config",
        source=src_v1,
    )

    # Snapshot refs before concurrent v2 publication.
    stale_ref = {
        "source_revision_id": pub_v1["source_revision"]["id"],
        "item_id": pub_v1["item_id"],
        "item_version_id": pub_v1["version_id"],
        "build_id": pub_v1["build"]["id"],
        "chunk_id": pub_v1["chunks"][0]["id"],
        "is_historical": False,
    }
    captured_rev = pub_v1["knowledge_revision"]

    # Publish v2 updating current_version_id, active_knowledge_build_id, and workspace revision.
    src_v2 = await _create_source(repo, tenant=tenant, text="API timeout is 60 seconds.")
    pub_v2 = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="API Config",
        source=src_v2,
        existing_item_id=pub_v1["item_id"],
        prior_version_id=pub_v1["version_id"],
        prior_build_id=pub_v1["build"]["id"],
        version_number=2,
    )

    res = await repo.recheck_evidence_revisions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        evidence_refs=[stale_ref],
        expected_knowledge_revision=captured_rev,
    )

    assert res["valid"] is False
    assert res["workspace_knowledge_revision"] == pub_v2["knowledge_revision"]
    reasons = {entry["reason"] for entry in res["stale_reasons"]}
    assert "WORKSPACE_REVISION_CHANGED" in reasons
    assert "ITEM_VERSION_CHANGED" in reasons
    assert "BUILD_CHANGED" in reasons
    assert "CHUNK_UNAVAILABLE" in reasons

    # Even if caller didn't check expected_knowledge_revision, outdated version/build/chunk fails.
    res_no_ws_rev = await repo.recheck_evidence_revisions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        evidence_refs=[stale_ref],
        expected_knowledge_revision=None,
    )
    assert res_no_ws_rev["valid"] is False
    reasons_no_ws_rev = {entry["reason"] for entry in res_no_ws_rev["stale_reasons"]}
    assert "ITEM_VERSION_CHANGED" in reasons_no_ws_rev
    assert "BUILD_CHANGED" in reasons_no_ws_rev
    assert "CHUNK_UNAVAILABLE" in reasons_no_ws_rev

    # Unrelated workspace revision bump alone also invalidates expected_knowledge_revision.
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE workspaces SET knowledge_revision = knowledge_revision + 1 WHERE id = $1;",
            tenant["workspace_id"],
        )
    v2_ref = {
        "source_revision_id": pub_v2["source_revision"]["id"],
        "item_id": pub_v2["item_id"],
        "item_version_id": pub_v2["version_id"],
        "build_id": pub_v2["build"]["id"],
        "chunk_id": pub_v2["chunks"][0]["id"],
        "is_historical": False,
    }
    res_ws_only = await repo.recheck_evidence_revisions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        evidence_refs=[v2_ref],
        expected_knowledge_revision=pub_v2["knowledge_revision"],
    )
    assert res_ws_only["valid"] is False
    assert res_ws_only["stale_reasons"] == [
        {
            "reason": "WORKSPACE_REVISION_CHANGED",
            "expected": pub_v2["knowledge_revision"],
            "actual": pub_v2["knowledge_revision"] + 1,
        }
    ]


@pytest.mark.asyncio
async def test_recheck_catches_deleted_source_or_item_for_current_and_historical(
    db_pool: asyncpg.Pool,
) -> None:
    """Soft-deleted source revision or deleted item invalidates both current and historical refs."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="del@wikime.dev", org_name="DelOrg")

    src_a = await _create_source(repo, tenant=tenant, text="Source A fact.")
    pub_a = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Item A",
        source=src_a,
    )
    src_b = await _create_source(repo, tenant=tenant, text="Source B fact.")
    pub_b = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Item B",
        source=src_b,
    )

    # 1) Soft-delete source A mid-generation.
    await repo.mark_source_revision_deleted(
        source_revision_id=pub_a["source_revision"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=tenant["workspace_id"])

    for is_historical in (False, True):
        res_src_deleted = await repo.recheck_evidence_revisions(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            evidence_refs=[
                {
                    "source_revision_id": pub_a["source_revision"]["id"],
                    "item_id": pub_a["item_id"],
                    "item_version_id": pub_a["version_id"],
                    "is_historical": is_historical,
                }
            ],
            expected_knowledge_revision=ws_rev,
        )
        assert res_src_deleted["valid"] is False
        reasons = {entry["reason"] for entry in res_src_deleted["stale_reasons"]}
        assert "SOURCE_UNAVAILABLE" in reasons

    # 2) Soft-delete item B mid-generation (without deleting source B row directly).
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE items
            SET deleted_at = CURRENT_TIMESTAMP,
                lifecycle_status = 'DELETED'
            WHERE id = $1;
            """,
            pub_b["item_id"],
        )

    for is_historical in (False, True):
        res_item_deleted = await repo.recheck_evidence_revisions(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            evidence_refs=[
                {
                    "source_revision_id": pub_b["source_revision"]["id"],
                    "item_id": pub_b["item_id"],
                    "item_version_id": pub_b["version_id"],
                    "chunk_id": pub_b["chunks"][0]["id"],
                    "is_historical": is_historical,
                }
            ],
            expected_knowledge_revision=ws_rev,
        )
        assert res_item_deleted["valid"] is False
        reasons = {entry["reason"] for entry in res_item_deleted["stale_reasons"]}
        assert "ITEM_UNAVAILABLE" in reasons
        assert "CHUNK_UNAVAILABLE" in reasons


@pytest.mark.asyncio
async def test_recheck_allows_historical_superseded_non_deleted_revision(
    db_pool: asyncpg.Pool,
) -> None:
    """Explicit historical ref on superseded non-deleted item_version remains valid unless deleted."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="hist@wikime.dev", org_name="HistOrg")

    src_v1 = await _create_source(repo, tenant=tenant, text="In 2024 the team used Python 3.11.")
    pub_v1 = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Runtime Policy",
        source=src_v1,
    )

    src_v2 = await _create_source(repo, tenant=tenant, text="In 2025 the team upgraded to Python 3.12.")
    pub_v2 = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Runtime Policy",
        source=src_v2,
        existing_item_id=pub_v1["item_id"],
        prior_version_id=pub_v1["version_id"],
        prior_build_id=pub_v1["build"]["id"],
        version_number=2,
    )

    historical_ref = {
        "source_revision_id": pub_v1["source_revision"]["id"],
        "item_id": pub_v1["item_id"],
        "item_version_id": pub_v1["version_id"],
        "is_historical": True,
    }

    # Historical check at current workspace revision passes despite v1 being superseded.
    res_hist = await repo.recheck_evidence_revisions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        evidence_refs=[historical_ref],
        expected_knowledge_revision=pub_v2["knowledge_revision"],
    )
    assert res_hist["valid"] is True
    assert res_hist["stale_reasons"] == []
    assert res_hist["workspace_knowledge_revision"] == pub_v2["knowledge_revision"]

    # Same ref treated as non-historical must fail because v1 is no longer current_version_id.
    res_non_hist = await repo.recheck_evidence_revisions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        evidence_refs=[{**historical_ref, "is_historical": False}],
        expected_knowledge_revision=pub_v2["knowledge_revision"],
    )
    assert res_non_hist["valid"] is False
    assert any(r["reason"] == "ITEM_VERSION_CHANGED" for r in res_non_hist["stale_reasons"])

    # If the historical source revision is subsequently deleted, historical recheck fails.
    await repo.mark_source_revision_deleted(
        source_revision_id=pub_v1["source_revision"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    res_hist_deleted = await repo.recheck_evidence_revisions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        evidence_refs=[historical_ref],
        expected_knowledge_revision=pub_v2["knowledge_revision"],
    )
    assert res_hist_deleted["valid"] is False
    assert res_hist_deleted["stale_reasons"] == [
        {
            "reason": "WORKSPACE_REVISION_CHANGED",
            "expected": pub_v2["knowledge_revision"],
            "actual": pub_v2["knowledge_revision"] + 1,
        },
        {
            "reason": "SOURCE_UNAVAILABLE",
            "source_revision_id": str(pub_v1["source_revision"]["id"]),
        },
    ]

    # Even with matching workspace revision, the deleted historical source fails recheck.
    res_hist_deleted_curr_rev = await repo.recheck_evidence_revisions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        evidence_refs=[historical_ref],
        expected_knowledge_revision=pub_v2["knowledge_revision"] + 1,
    )
    assert res_hist_deleted_curr_rev["valid"] is False
    assert res_hist_deleted_curr_rev["stale_reasons"] == [
        {
            "reason": "SOURCE_UNAVAILABLE",
            "source_revision_id": str(pub_v1["source_revision"]["id"]),
        }
    ]


@pytest.mark.asyncio
async def test_recheck_rejects_cross_tenant_and_cross_user_refs(
    db_pool: asyncpg.Pool,
) -> None:
    """Cross-tenant and cross-user evidence references are rejected cleanly as stale_reasons."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="tenant_a@wikime.dev", org_name="OrgA")
    tenant_b = await _seed_tenant(db_pool, email="tenant_b@wikime.dev", org_name="OrgB")

    # Seed a second user in tenant_a's workspace to verify user-level isolation too.
    async with db_pool.acquire() as conn, conn.transaction():
        other_user_in_a = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('other_in_a@wikime.dev', 'Other User', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'member');",
            tenant_a["workspace_id"],
            other_user_in_a,
        )

    src_b = await _create_source(repo, tenant=tenant_b, text="Tenant B confidential note.")
    pub_b = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Tenant B Secret",
        source=src_b,
    )

    ws_a_rev = await repo.get_workspace_knowledge_revision(workspace_id=tenant_a["workspace_id"])

    cross_tenant_ref = {
        "source_revision_id": pub_b["source_revision"]["id"],
        "item_id": pub_b["item_id"],
        "item_version_id": pub_b["version_id"],
        "build_id": pub_b["build"]["id"],
        "chunk_id": pub_b["chunks"][0]["id"],
        "is_historical": False,
    }

    res_cross_tenant = await repo.recheck_evidence_revisions(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        evidence_refs=[cross_tenant_ref],
        expected_knowledge_revision=ws_a_rev,
    )
    assert res_cross_tenant["valid"] is False
    reasons_ct = {entry["reason"] for entry in res_cross_tenant["stale_reasons"]}
    assert reasons_ct == {"SOURCE_UNAVAILABLE", "ITEM_UNAVAILABLE", "CHUNK_UNAVAILABLE"}

    res_cross_tenant_hist = await repo.recheck_evidence_revisions(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        evidence_refs=[{**cross_tenant_ref, "is_historical": True}],
        expected_knowledge_revision=ws_a_rev,
    )
    assert res_cross_tenant_hist["valid"] is False
    reasons_ct_hist = {entry["reason"] for entry in res_cross_tenant_hist["stale_reasons"]}
    assert reasons_ct_hist == {
        "SOURCE_UNAVAILABLE",
        "ITEM_UNAVAILABLE",
        "ITEM_VERSION_UNAVAILABLE",
        "CHUNK_UNAVAILABLE",
    }

    # Same workspace, different user_id -> also rejected.
    src_a = await _create_source(repo, tenant=tenant_a, text="Tenant A owner private note.")
    pub_a = await _publish_item_version(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Owner Note",
        source=src_a,
    )
    ws_a_rev_after = await repo.get_workspace_knowledge_revision(
        workspace_id=tenant_a["workspace_id"]
    )
    res_cross_user = await repo.recheck_evidence_revisions(
        workspace_id=tenant_a["workspace_id"],
        user_id=other_user_in_a,
        evidence_refs=[
            {
                "source_revision_id": pub_a["source_revision"]["id"],
                "item_id": pub_a["item_id"],
                "item_version_id": pub_a["version_id"],
                "build_id": pub_a["build"]["id"],
                "chunk_id": pub_a["chunks"][0]["id"],
                "is_historical": False,
            }
        ],
        expected_knowledge_revision=ws_a_rev_after,
    )
    assert res_cross_user["valid"] is False
    assert {entry["reason"] for entry in res_cross_user["stale_reasons"]} == {
        "SOURCE_UNAVAILABLE",
        "ITEM_UNAVAILABLE",
        "CHUNK_UNAVAILABLE",
    }
