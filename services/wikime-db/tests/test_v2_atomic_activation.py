"""PostgreSQL 18 integration tests for Phase 6 Stage 6.2 atomic activation & reconciliation."""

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
from wikime_db import close_pool, compute_exact_source_sha256, create_pool
from wikime_db.repositories import (
    IngestRepository,
    InvalidBuildTransitionError,
    KnowledgeEvidenceRepository,
    KnowledgeRevisionConflictError,
)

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
    pool: asyncpg.Pool, *, email: str = "atomic@wikime.dev"
) -> dict[str, uuid.UUID]:
    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('WikiMe') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Personal') RETURNING id;",
            org_id,
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, 'Atomic Tester', CURRENT_TIMESTAMP)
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


async def _create_draft_item_version_and_build(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    text: str,
    title: str = "Draft Title",
    summary: str = "Draft Summary",
    existing_item_id: uuid.UUID | None = None,
    version_number: int = 1,
    draft_status: str = "INDEXING",
    build_state: str = "VALIDATED",
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]

    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
    )
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=text,
        source_revision_id=rev["id"],
    )

    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "UPDATE ingest_drafts SET status = $2 WHERE id = $1;",
            draft["id"],
            draft_status,
        )
        if existing_item_id is None:
            item_id = await conn.fetchval(
                """
                INSERT INTO items (
                    user_id, org_id, workspace_id, title, summary,
                    status, source_kind, lifecycle_status
                )
                VALUES ($1, $2, $3, $4, $5, 'pending', 'pasted_text', 'INDEXING')
                RETURNING id;
                """,
                uid,
                oid,
                ws_id,
                title,
                summary,
            )
        else:
            item_id = existing_item_id

        version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            version_number,
            title,
            summary,
            text,
        )

    await repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )

    assertion_1 = await repo.create_assertion(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        assertion_kind="fact",
        assertion_text=f"{text} [fact-1]",
        manifest_fingerprint=f"fp:{version_number}:1",
    )
    assertion_2 = await repo.create_assertion(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        assertion_kind="fact",
        assertion_text=f"{text} [fact-2]",
        manifest_fingerprint=f"fp:{version_number}:2",
    )

    build = await repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(f"{item_id}:{version_id}".encode()).hexdigest(),
        expected_chunk_count=1,
    )
    await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": rev["id"],
                "chunk_index": 0,
                "exact_text": text,
                "retrieval_text": text,
            }
        ],
    )
    if build_state in {"BUILDING", "VALIDATED"}:
        build = await repo.transition_build_state(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="BUILDING",
        )
    if build_state == "VALIDATED":
        build = await repo.transition_build_state(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="VALIDATED",
        )

    return {
        "source_revision": rev,
        "draft": draft,
        "item_id": item_id,
        "version_id": version_id,
        "build": build,
        "assertions": [assertion_1, assertion_2],
    }


@pytest.mark.asyncio
async def test_atomic_activate_initial_publish_and_assertions(
    db_pool: asyncpg.Pool,
) -> None:
    """Initial atomic activation updates item, version, build, assertions, workspace, and draft."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    assert (
        await repo.get_workspace_knowledge_revision(workspace_id=tenant["workspace_id"])
        == 0
    )
    with pytest.raises(LookupError):
        await repo.get_workspace_knowledge_revision(workspace_id=uuid.uuid4())

    staged = await _create_draft_item_version_and_build(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        text="Postgres advisory locks serialize workspace activation.",
        draft_status="AWAITING_REVIEW",
    )
    ts = datetime(2026, 12, 14, 15, 0, 0, tzinfo=UTC)
    a1, a2 = staged["assertions"]

    result = await repo.atomic_activate_version_and_build(
        ingest_id=staged["draft"]["id"],
        build_id=staged["build"]["id"],
        item_id=staged["item_id"],
        item_version_id=staged["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=staged["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=0,
        expected_prior_version_id=None,
        expected_prior_build_id=None,
        assertion_decisions=[
            {"assertion_id": a1["id"], "inclusion_status": "INCLUDED"},
            {
                "assertion_id": a2["id"],
                "inclusion_status": "EXCLUDED",
                "decision_actor_id": tenant["user_id"],
                "decision_at": ts,
                "decision_revision": 1,
            },
        ],
        title="Advisory Lock Guide",
        summary="Serialized atomic activation summary",
        normalized_content_hash="sha256:normalized-1",
        now=ts,
    )

    assert result["knowledge_revision"] == 1
    assert result["previous_version_id"] is None
    assert result["previous_build_id"] is None
    assert result["superseded_item_ids"] == []

    assert result["item"]["current_version_id"] == staged["version_id"]
    assert result["item"]["active_knowledge_build_id"] == staged["build"]["id"]
    assert result["item"]["lifecycle_status"] == "INDEXED"
    assert result["item"]["status"] == "ready"
    assert result["item"]["title"] == "Advisory Lock Guide"
    assert result["item"]["summary"] == "Serialized atomic activation summary"
    assert result["item"]["normalized_content_hash"] == "sha256:normalized-1"
    assert result["item"]["knowledge_revision"] == 1

    assert result["version"]["status"] == "INDEXED"
    assert result["version"]["indexed_at"] == ts
    assert result["version"]["approved_at"] == ts

    assert result["build"]["state"] == "ACTIVE"
    assert result["build"]["activated_at"] == ts

    assert (
        await repo.get_workspace_knowledge_revision(workspace_id=tenant["workspace_id"])
        == 1
    )

    async with db_pool.acquire() as conn:
        draft_row = await conn.fetchrow(
            "SELECT * FROM ingest_drafts WHERE id = $1;", staged["draft"]["id"]
        )
    assert draft_row is not None
    assert draft_row["status"] == "INDEXED"
    assert draft_row["item_id"] == staged["item_id"]
    assert draft_row["item_version_id"] == staged["version_id"]
    assert draft_row["analyzed_knowledge_revision"] == 1

    mva_rows = await repo.list_memory_version_assertions(
        item_version_id=staged["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    status_by_assertion = {row["assertion_id"]: row["inclusion_status"] for row in mva_rows}
    assert status_by_assertion == {a1["id"]: "INCLUDED", a2["id"]: "EXCLUDED"}


@pytest.mark.asyncio
async def test_atomic_activate_version_upgrade_and_superseded_items(
    db_pool: asyncpg.Pool,
) -> None:
    """Upgrading an existing item supersedes prior version, demotes prior build, and supersedes target items."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    # Initial item1 (v1)
    v1_staged = await _create_draft_item_version_and_build(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        text="Item 1 version 1.",
        title="Item 1 v1",
    )
    await repo.atomic_activate_version_and_build(
        ingest_id=v1_staged["draft"]["id"],
        build_id=v1_staged["build"]["id"],
        item_id=v1_staged["item_id"],
        item_version_id=v1_staged["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=v1_staged["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=0,
    )

    # Separate item2 that will be superseded
    other_staged = await _create_draft_item_version_and_build(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        text="Obsolete item 2.",
        title="Item 2",
    )
    await repo.atomic_activate_version_and_build(
        ingest_id=other_staged["draft"]["id"],
        build_id=other_staged["build"]["id"],
        item_id=other_staged["item_id"],
        item_version_id=other_staged["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=other_staged["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=1,
    )

    # Upgrade item1 -> v2 while superseding item2 (and passing item1 itself to ensure self is ignored)
    v2_staged = await _create_draft_item_version_and_build(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        text="Item 1 version 2.",
        title="Item 1 v2",
        existing_item_id=v1_staged["item_id"],
        version_number=2,
    )
    res = await repo.atomic_activate_version_and_build(
        ingest_id=v2_staged["draft"]["id"],
        build_id=v2_staged["build"]["id"],
        item_id=v1_staged["item_id"],
        item_version_id=v2_staged["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=v2_staged["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=2,
        expected_prior_version_id=v1_staged["version_id"],
        expected_prior_build_id=v1_staged["build"]["id"],
        superseded_item_ids=[other_staged["item_id"], v1_staged["item_id"]],
    )

    assert res["knowledge_revision"] == 3
    assert res["previous_version_id"] == v1_staged["version_id"]
    assert res["previous_build_id"] == v1_staged["build"]["id"]
    assert res["superseded_item_ids"] == [other_staged["item_id"]]
    assert res["item"]["current_version_id"] == v2_staged["version_id"]
    assert res["item"]["active_knowledge_build_id"] == v2_staged["build"]["id"]
    assert res["item"]["lifecycle_status"] == "INDEXED"

    async with db_pool.acquire() as conn:
        v1_status = await conn.fetchval(
            "SELECT status FROM item_versions WHERE id = $1;", v1_staged["version_id"]
        )
        b1_state = await conn.fetchval(
            "SELECT state FROM knowledge_index_builds WHERE id = $1;",
            v1_staged["build"]["id"],
        )
        sup_row = await conn.fetchrow(
            "SELECT lifecycle_status, knowledge_revision FROM items WHERE id = $1;",
            other_staged["item_id"],
        )
    assert v1_status == "SUPERSEDED"
    assert b1_state == "VALIDATED"
    assert sup_row is not None
    assert sup_row["lifecycle_status"] == "SUPERSEDED"
    assert sup_row["knowledge_revision"] == 2


@pytest.mark.asyncio
async def test_atomic_activate_conflict_errors_leave_all_rows_untouched(
    db_pool: asyncpg.Pool,
) -> None:
    """Every concurrency/invariant check failure rolls back completely without mutating any row."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    # First publish v1 on item1 so prior_version_id & prior_build_id are non-null
    v1 = await _create_draft_item_version_and_build(
        db_pool, repo, ingest_repo, tenant=tenant, text="Base v1"
    )
    await repo.atomic_activate_version_and_build(
        ingest_id=v1["draft"]["id"],
        build_id=v1["build"]["id"],
        item_id=v1["item_id"],
        item_version_id=v1["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=v1["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=0,
    )

    # Stage v2
    v2 = await _create_draft_item_version_and_build(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        text="Candidate v2",
        existing_item_id=v1["item_id"],
        version_number=2,
    )

    async def _snapshot() -> dict[str, Any]:
        async with db_pool.acquire() as conn:
            ws_rev = await conn.fetchval(
                "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
                tenant["workspace_id"],
            )
            item = await conn.fetchrow(
                "SELECT current_version_id, active_knowledge_build_id, lifecycle_status, knowledge_revision FROM items WHERE id = $1;",
                v1["item_id"],
            )
            draft = await conn.fetchrow(
                "SELECT status, review_revision, analyzed_knowledge_revision FROM ingest_drafts WHERE id = $1;",
                v2["draft"]["id"],
            )
            ver2 = await conn.fetchrow(
                "SELECT status, indexed_at FROM item_versions WHERE id = $1;",
                v2["version_id"],
            )
            b2 = await conn.fetchrow(
                "SELECT state, activated_at FROM knowledge_index_builds WHERE id = $1;",
                v2["build"]["id"],
            )
            mva_count = await conn.fetchval(
                "SELECT COUNT(*) FROM memory_version_assertions WHERE item_version_id = $1;",
                v2["version_id"],
            )
            return {
                "ws_rev": ws_rev,
                "item": dict(item),
                "draft": dict(draft),
                "ver2": dict(ver2),
                "b2": dict(b2),
                "mva_count": mva_count,
            }

    baseline = await _snapshot()

    # 1. knowledge_revision mismatch
    with pytest.raises(KnowledgeRevisionConflictError) as exc_info:
        await repo.atomic_activate_version_and_build(
            ingest_id=v2["draft"]["id"],
            build_id=v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=v2["source_revision"]["id"],
            expected_review_revision=1,
            expected_knowledge_revision=99,
            expected_prior_version_id=v1["version_id"],
            expected_prior_build_id=v1["build"]["id"],
            assertion_decisions=[
                {"assertion_id": v2["assertions"][0]["id"], "inclusion_status": "INCLUDED"}
            ],
        )
    assert exc_info.value.field_name == "knowledge_revision"
    assert exc_info.value.expected == 99
    assert exc_info.value.actual == 1
    assert exc_info.value.latest_state is not None
    assert await _snapshot() == baseline

    # 2. review_revision mismatch
    with pytest.raises(KnowledgeRevisionConflictError) as exc_info:
        await repo.atomic_activate_version_and_build(
            ingest_id=v2["draft"]["id"],
            build_id=v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=v2["source_revision"]["id"],
            expected_review_revision=42,
            expected_knowledge_revision=1,
            expected_prior_version_id=v1["version_id"],
            expected_prior_build_id=v1["build"]["id"],
        )
    assert exc_info.value.field_name == "review_revision"
    assert exc_info.value.expected == 42
    assert exc_info.value.actual == 1
    assert await _snapshot() == baseline

    # 3. source_revision_id mismatch
    with pytest.raises(KnowledgeRevisionConflictError) as exc_info:
        await repo.atomic_activate_version_and_build(
            ingest_id=v2["draft"]["id"],
            build_id=v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=uuid.uuid4(),
            expected_review_revision=1,
            expected_knowledge_revision=1,
            expected_prior_version_id=v1["version_id"],
            expected_prior_build_id=v1["build"]["id"],
        )
    assert exc_info.value.field_name == "source_revision_id"
    assert await _snapshot() == baseline

    # 4. expected_prior_version_id mismatch
    with pytest.raises(KnowledgeRevisionConflictError) as exc_info:
        await repo.atomic_activate_version_and_build(
            ingest_id=v2["draft"]["id"],
            build_id=v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=v2["source_revision"]["id"],
            expected_review_revision=1,
            expected_knowledge_revision=1,
            expected_prior_version_id=uuid.uuid4(),
            expected_prior_build_id=v1["build"]["id"],
        )
    assert exc_info.value.field_name == "prior_version_id"
    assert await _snapshot() == baseline

    # 5. expected_prior_build_id mismatch
    with pytest.raises(KnowledgeRevisionConflictError) as exc_info:
        await repo.atomic_activate_version_and_build(
            ingest_id=v2["draft"]["id"],
            build_id=v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=v2["source_revision"]["id"],
            expected_review_revision=1,
            expected_knowledge_revision=1,
            expected_prior_version_id=v1["version_id"],
            expected_prior_build_id=uuid.uuid4(),
        )
    assert exc_info.value.field_name == "prior_build_id"
    assert await _snapshot() == baseline

    # 6. Build not VALIDATED -> InvalidBuildTransitionError
    building_v2 = await _create_draft_item_version_and_build(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        text="Unvalidated v3",
        existing_item_id=v1["item_id"],
        version_number=3,
        build_state="BUILDING",
    )
    with pytest.raises(InvalidBuildTransitionError):
        await repo.atomic_activate_version_and_build(
            ingest_id=building_v2["draft"]["id"],
            build_id=building_v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=building_v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=building_v2["source_revision"]["id"],
            expected_review_revision=1,
            expected_knowledge_revision=1,
            expected_prior_version_id=v1["version_id"],
            expected_prior_build_id=v1["build"]["id"],
        )
    assert await _snapshot() == baseline

    # 7. Deleted source revision referenced by draft/chunks raises conflict/transition error
    await repo.mark_source_revision_deleted(
        source_revision_id=v2["source_revision"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    # mark_source_revision_deleted bumped workspace knowledge_revision to 2
    with pytest.raises(KnowledgeRevisionConflictError) as exc_info:
        await repo.atomic_activate_version_and_build(
            ingest_id=v2["draft"]["id"],
            build_id=v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=v2["source_revision"]["id"],
            expected_review_revision=1,
            expected_knowledge_revision=2,
            expected_prior_version_id=v1["version_id"],
            expected_prior_build_id=v1["build"]["id"],
        )
    assert exc_info.value.field_name == "source_revision_id"

    with pytest.raises(InvalidBuildTransitionError):
        await repo.atomic_activate_version_and_build(
            ingest_id=v2["draft"]["id"],
            build_id=v2["build"]["id"],
            item_id=v1["item_id"],
            item_version_id=v2["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            source_revision_id=None,
            expected_review_revision=1,
            expected_knowledge_revision=2,
            expected_prior_version_id=v1["version_id"],
            expected_prior_build_id=v1["build"]["id"],
        )


@pytest.mark.asyncio
async def test_list_orphaned_or_superseded_builds_and_mark_build_failed(
    db_pool: asyncpg.Pool,
) -> None:
    """Reconciliation helper surfaces orphaned/superseded builds while mark_build_failed is idempotent."""
    tenant = await _seed_tenant(db_pool, email="reconcile@wikime.dev")
    foreign = await _seed_tenant(db_pool, email="foreign_reconcile@wikime.dev")
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    t_old = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
    t_recent = datetime(2026, 12, 14, 14, 50, 0, tzinfo=UTC)

    # Item 1 v1 -> activated, then upgraded to v2
    v1 = await _create_draft_item_version_and_build(
        db_pool, repo, ingest_repo, tenant=tenant, text="Item 1 v1"
    )
    await repo.atomic_activate_version_and_build(
        ingest_id=v1["draft"]["id"],
        build_id=v1["build"]["id"],
        item_id=v1["item_id"],
        item_version_id=v1["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=v1["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=0,
    )

    # Item 2 -> activated, then superseded by Item 1 v2
    item2 = await _create_draft_item_version_and_build(
        db_pool, repo, ingest_repo, tenant=tenant, text="Item 2 to supersede"
    )
    await repo.atomic_activate_version_and_build(
        ingest_id=item2["draft"]["id"],
        build_id=item2["build"]["id"],
        item_id=item2["item_id"],
        item_version_id=item2["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=item2["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=1,
    )

    # Upgrade Item 1 -> v2, superseding Item 2
    v2 = await _create_draft_item_version_and_build(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        text="Item 1 v2",
        existing_item_id=v1["item_id"],
        version_number=2,
    )
    await repo.atomic_activate_version_and_build(
        ingest_id=v2["draft"]["id"],
        build_id=v2["build"]["id"],
        item_id=v1["item_id"],
        item_version_id=v2["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_revision_id=v2["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=2,
        expected_prior_version_id=v1["version_id"],
        expected_prior_build_id=v1["build"]["id"],
        superseded_item_ids=[item2["item_id"]],
    )

    # Cannot mark ACTIVE build as FAILED via mark_build_failed
    with pytest.raises(InvalidBuildTransitionError):
        await repo.mark_build_failed(
            build_id=v2["build"]["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            failure_code="NOPE",
            failure_message="Should not fail active build",
        )

    # Orphaned builds on active Item 1 v2:
    # 1) Old PENDING build
    old_pending = await repo.create_index_build(
        item_id=v1["item_id"],
        item_version_id=v2["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="fp-old-pending",
        now=t_old,
    )
    # 2) Recent BUILDING build
    recent_building = await repo.create_index_build(
        item_id=v1["item_id"],
        item_version_id=v2["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="fp-recent-building",
        now=t_recent,
    )
    recent_building = await repo.transition_build_state(
        build_id=recent_building["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        to_state="BUILDING",
        now=t_recent,
    )
    # 3) Failed build via mark_build_failed (also test idempotent repeat)
    to_fail = await repo.create_index_build(
        item_id=v1["item_id"],
        item_version_id=v2["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="fp-to-fail",
        now=t_old,
    )
    failed_1 = await repo.mark_build_failed(
        build_id=to_fail["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        failure_code="QDRANT_UPSERT_ERROR",
        failure_message="Timeout during vector upsert",
        now=t_old + timedelta(minutes=1),
    )
    failed_2 = await repo.mark_build_failed(
        build_id=to_fail["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        failure_code="IGNORED_REPEAT",
        failure_message="Ignored",
        now=t_recent,
    )
    assert failed_1["state"] == "FAILED"
    assert failed_1["failure_code"] == "QDRANT_UPSERT_ERROR"
    assert failed_2 == failed_1

    # Foreign tenant build must never leak
    await _create_draft_item_version_and_build(
        db_pool, repo, ingest_repo, tenant=foreign, text="Foreign build"
    )

    reconcile_all = await repo.list_orphaned_or_superseded_builds(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert {b["id"] for b in reconcile_all["orphaned_inactive"]} == {
        old_pending["id"],
        recent_building["id"],
        to_fail["id"],
    }
    assert {b["id"] for b in reconcile_all["superseded_builds"]} == {
        v1["build"]["id"],
        item2["build"]["id"],
    }
    assert [row["item_id"] for row in reconcile_all["active_items"]] == [v1["item_id"]]
    assert reconcile_all["active_items"][0]["active_knowledge_build_id"] == v2["build"]["id"]

    # With stale_before cutoff, fresh BUILDING build is excluded
    reconcile_stale = await repo.list_orphaned_or_superseded_builds(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        stale_before=t_old + timedelta(minutes=5),
    )
    assert {b["id"] for b in reconcile_stale["orphaned_inactive"]} == {
        old_pending["id"],
        to_fail["id"],
    }
