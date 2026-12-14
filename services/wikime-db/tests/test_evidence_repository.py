"""Integration tests for KnowledgeEvidenceRepository (P02.S2.T1 & P02.S2.T3)."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import close_pool, create_pool
from wikime_db.repositories import (
    BUILD_STATE_TRANSITIONS,
    ImmutableSourceRevisionError,
    InvalidBuildTransitionError,
    KnowledgeEvidenceRepository,
    MemoryRepository,
    UnsafeBuildRollbackError,
)

ALL_MANAGED_TABLES = (
    "schema_migrations",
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
    pool: asyncpg.Pool, *, email: str = "evidence@wikime.dev"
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
            VALUES ($1, 'Tester', CURRENT_TIMESTAMP)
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


async def _seed_additional_user(
    pool: asyncpg.Pool, *, workspace_id: uuid.UUID, email: str
) -> uuid.UUID:
    async with pool.acquire() as conn, conn.transaction():
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, 'Other User', CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            email,
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'member');",
            workspace_id,
            user_id,
        )
        return user_id


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
async def test_source_revision_immutability_and_provenance(
    db_pool: asyncpg.Pool,
) -> None:
    """Source revisions preserve exact payloads, link predecessors, and reject mutation."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)

    original_text = "Café Atlas uses `PgVector_HNSW` with ef=128.\nLine two."
    rev1 = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="pasted_text",
        exact_text=original_text,
        exact_sha256=_sha256(original_text),
        approx_fingerprint="simhash:1111",
        provenance_quality="exact_original",
        metadata={"filename": "notes.md"},
        ingested_at=datetime(2026, 12, 14, 1, 0, 0, tzinfo=UTC),
    )
    assert rev1["exact_text"] == original_text
    assert rev1["provenance_quality"] == "exact_original"
    assert rev1["metadata"] == {"filename": "notes.md"}
    assert rev1["deleted_at"] is None

    with pytest.raises(ImmutableSourceRevisionError):
        await repo.update_source_revision_payload(
            source_revision_id=rev1["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            exact_text="mutated text",
        )

    fetched = await repo.get_source_revision(
        source_revision_id=rev1["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert fetched is not None
    assert fetched["exact_text"] == original_text

    corrected_text = "Café Atlas uses `PgVector_HNSW` with ef=256."
    rev2 = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="correction",
        exact_text=corrected_text,
        exact_sha256=_sha256(corrected_text),
        predecessor_revision_id=rev1["id"],
        provenance_quality="user_correction",
    )
    assert rev2["predecessor_revision_id"] == rev1["id"]
    assert rev2["provenance_quality"] == "user_correction"


@pytest.mark.asyncio
async def test_cross_tenant_uuid_isolation_even_with_valid_ids(
    db_pool: asyncpg.Pool,
) -> None:
    """Valid UUIDs queried by another workspace or another user in the same workspace return no content."""
    tenant_a = await _seed_tenant(db_pool, email="tenant_a@wikime.dev")
    tenant_b = await _seed_tenant(db_pool, email="tenant_b@wikime.dev")
    same_ws_other_user = await _seed_additional_user(
        db_pool,
        workspace_id=tenant_a["workspace_id"],
        email="other_user_a@wikime.dev",
    )

    repo = KnowledgeEvidenceRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)

    text = "Secret workspace A text: API_KEY_PREFIX_99."
    rev = await repo.create_source_revision(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=_sha256(text),
    )
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(text),
                "heading_path": ["Overview"],
            }
        ],
    )
    assertion = await repo.create_assertion(
        source_revision_id=rev["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        assertion_kind="fact",
        assertion_text="API key prefix is API_KEY_PREFIX_99.",
        manifest_fingerprint="sha256:manifest1",
    )
    await repo.add_assertion_evidence(
        assertion_id=assertion["id"],
        source_revision_id=rev["id"],
        block_id=blocks[0]["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        char_start=25,
        char_end=42,
        quotation="API_KEY_PREFIX_99",
    )

    pub = await mem_repo.publish_item_version(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        title="Tenant A Item",
        summary="Summary A",
        extracted_text=text,
        source_kind="pasted_text",
    )
    await repo.record_memory_version_sources(
        item_version_id=pub["version"]["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )
    build = await repo.create_index_build(
        item_id=pub["item"]["id"],
        item_version_id=pub["version"]["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        manifest_fingerprint="sha256:b1",
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        to_state="BUILDING",
    )
    await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        chunks=[
            {
                "source_revision_id": rev["id"],
                "chunk_index": 0,
                "exact_text": text,
                "retrieval_text": text,
            }
        ],
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        to_state="VALIDATED",
    )
    await repo.activate_build(
        build_id=build["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
    )

    for foreign_ws, foreign_uid in (
        (tenant_b["workspace_id"], tenant_b["user_id"]),
        (tenant_a["workspace_id"], same_ws_other_user),
    ):
        assert (
            await repo.get_source_revision(
                source_revision_id=rev["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                include_deleted=True,
            )
            is None
        )
        assert (
            await repo.get_source_snippet(
                source_revision_id=rev["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                char_start=0,
                char_end=10,
            )
            is None
        )
        assert (
            await repo.list_blocks(
                source_revision_id=rev["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
            )
            == []
        )
        assert (
            await repo.get_assertion(
                assertion_id=assertion["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                include_deleted=True,
            )
            is None
        )
        assert (
            await repo.list_evidence_for_assertion(
                assertion_id=assertion["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                include_deleted=True,
            )
            == []
        )
        assert (
            await repo.mark_source_revision_deleted(
                source_revision_id=rev["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
            )
            is None
        )
        assert (
            await repo.get_index_build(
                build_id=build["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
            )
            is None
        )
        assert (
            await repo.list_active_chunks(
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                item_id=pub["item"]["id"],
            )
            == []
        )
        with pytest.raises(LookupError):
            await repo.transition_build_state(
                build_id=build["id"],
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                to_state="FAILED",
            )


@pytest.mark.asyncio
async def test_explicit_deletion_denies_snippets_blocks_assertions_and_chunks(
    db_pool: asyncpg.Pool,
) -> None:
    """Explicit soft deletion blocks snippets, blocks, assertions, evidence, and active chunks."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)

    text = "αβγ Exact snippet payload for deletion check."
    rev = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="file",
        exact_text=text,
        exact_sha256=_sha256(text),
        provenance_quality="extracted_file",
    )
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(text),
            }
        ],
    )
    assertion = await repo.create_assertion(
        source_revision_id=rev["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertion_kind="fact",
        assertion_text="Exact snippet payload exists.",
        manifest_fingerprint="sha256:m1",
    )
    await repo.add_assertion_evidence(
        assertion_id=assertion["id"],
        source_revision_id=rev["id"],
        block_id=blocks[0]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        char_start=4,
        char_end=17,
        quotation="Exact snippet",
    )

    pub = await mem_repo.publish_item_version(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Deletion Check",
        summary="Summary",
        extracted_text=text,
    )
    await repo.record_memory_version_sources(
        item_version_id=pub["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        sources=[{"source_revision_id": rev["id"]}],
    )
    build = await repo.create_index_build(
        item_id=pub["item"]["id"],
        item_version_id=pub["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="sha256:b1",
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        to_state="BUILDING",
    )
    await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        chunks=[
            {
                "source_revision_id": rev["id"],
                "chunk_index": 0,
                "exact_text": text,
                "retrieval_text": text,
            }
        ],
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        to_state="VALIDATED",
    )
    await repo.activate_build(
        build_id=build["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )

    snippet = await repo.get_source_snippet(
        source_revision_id=rev["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        char_start=4,
        char_end=17,
    )
    assert snippet is not None
    assert snippet["snippet"] == "Exact snippet"
    assert snippet["provenance_quality"] == "extracted_file"

    with pytest.raises(ValueError):
        await repo.get_source_snippet(
            source_revision_id=rev["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            char_start=0,
            char_end=len(text) + 10,
        )

    async with db_pool.acquire() as conn:
        ws_rev_before = await conn.fetchval(
            "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
            tenant["workspace_id"],
        )

    deleted = await repo.mark_source_revision_deleted(
        source_revision_id=rev["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert deleted is not None
    assert deleted["deleted_at"] is not None

    async with db_pool.acquire() as conn:
        ws_rev_after = await conn.fetchval(
            "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
            tenant["workspace_id"],
        )
    assert ws_rev_after == ws_rev_before + 1

    # Idempotent repeat delete returns None and does not bump workspace knowledge_revision
    assert (
        await repo.mark_source_revision_deleted(
            source_revision_id=rev["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )
        is None
    )

    assert (
        await repo.get_source_revision(
            source_revision_id=rev["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )
        is None
    )
    assert (
        await repo.get_source_revision(
            source_revision_id=rev["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            include_deleted=True,
        )
        is not None
    )
    assert (
        await repo.get_source_snippet(
            source_revision_id=rev["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            char_start=4,
            char_end=17,
        )
        is None
    )
    assert (
        await repo.list_blocks(
            source_revision_id=rev["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )
        == []
    )
    assert (
        await repo.get_assertion(
            assertion_id=assertion["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )
        is None
    )
    assert (
        await repo.list_evidence_for_assertion(
            assertion_id=assertion["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )
        == []
    )
    assert (
        await repo.list_active_chunks(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            item_id=pub["item"]["id"],
        )
        == []
    )


@pytest.mark.asyncio
async def test_assertion_replacement_preserves_unrelated_facts(
    db_pool: asyncpg.Pool,
) -> None:
    """Replacing one assertion marks it SUPERSEDED on the new version without touching unrelated assertions."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)

    text_v1 = "Service runs on port 8000. Owner is Alice. Region is us-phoenix-1."
    rev1 = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="pasted_text",
        exact_text=text_v1,
        exact_sha256=_sha256(text_v1),
    )
    a_port = await repo.create_assertion(
        source_revision_id=rev1["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertion_kind="fact",
        assertion_text="Service runs on port 8000.",
        subject="Service",
        relation="port",
        value="8000",
        manifest_fingerprint="sha256:v1",
    )
    a_owner = await repo.create_assertion(
        source_revision_id=rev1["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertion_kind="fact",
        assertion_text="Owner is Alice.",
        subject="Service",
        relation="owner",
        value="Alice",
        manifest_fingerprint="sha256:v1",
    )
    a_region = await repo.create_assertion(
        source_revision_id=rev1["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertion_kind="fact",
        assertion_text="Region is us-phoenix-1.",
        subject="Service",
        relation="region",
        value="us-phoenix-1",
        manifest_fingerprint="sha256:v1",
    )

    pub_v1 = await mem_repo.publish_item_version(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Service Config",
        summary="Service on 8000",
        extracted_text=text_v1,
    )
    await repo.record_memory_version_assertions(
        item_version_id=pub_v1["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertions=[
            {"assertion_id": a_port["id"], "inclusion_status": "INCLUDED"},
            {"assertion_id": a_owner["id"], "inclusion_status": "INCLUDED"},
            {"assertion_id": a_region["id"], "inclusion_status": "INCLUDED"},
        ],
    )

    text_v2 = "Correction: Service runs on port 8080."
    rev2 = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="correction",
        exact_text=text_v2,
        exact_sha256=_sha256(text_v2),
        predecessor_revision_id=rev1["id"],
        provenance_quality="user_correction",
    )
    a_port_new = await repo.create_assertion(
        source_revision_id=rev2["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertion_kind="fact",
        assertion_text="Service runs on port 8080.",
        subject="Service",
        relation="port",
        value="8080",
        manifest_fingerprint="sha256:v2",
    )

    pub_v2 = await mem_repo.publish_item_version(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        target_item_id=pub_v1["item"]["id"],
        title="Service Config",
        summary="Service on 8080",
        extracted_text=text_v2,
    )
    result = await repo.replace_single_assertion(
        previous_item_version_id=pub_v1["version"]["id"],
        new_item_version_id=pub_v2["version"]["id"],
        replaced_assertion_id=a_port["id"],
        replacement_assertion_id=a_port_new["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        explanation="Port changed from 8000 to 8080",
        decision_actor_id=tenant["user_id"],
        decision_revision=2,
    )

    assert result["relationship"]["relationship_type"] == "SUPERSEDES"
    assert result["relationship"]["resolution_action"] == "REPLACE_EXISTING"

    v2_by_id = {row["assertion_id"]: row for row in result["assertions"]}
    assert v2_by_id[a_port["id"]]["inclusion_status"] == "SUPERSEDED"
    assert v2_by_id[a_port["id"]]["superseded_by_assertion_id"] == a_port_new["id"]
    assert v2_by_id[a_port_new["id"]]["inclusion_status"] == "INCLUDED"
    assert v2_by_id[a_owner["id"]]["inclusion_status"] == "INCLUDED"
    assert v2_by_id[a_region["id"]]["inclusion_status"] == "INCLUDED"

    # Original v1 version assertions remain untouched historically
    v1_rows = await repo.list_memory_version_assertions(
        item_version_id=pub_v1["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert all(r["inclusion_status"] == "INCLUDED" for r in v1_rows)


@pytest.mark.asyncio
async def test_two_builds_coexist_transitions_and_safe_rollback(
    db_pool: asyncpg.Pool,
) -> None:
    """Two builds coexist for one item_version_id; transitions, swap, and safe rollback work."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)

    assert BUILD_STATE_TRANSITIONS["PENDING"] == frozenset({"BUILDING", "FAILED"})
    assert BUILD_STATE_TRANSITIONS["FAILED"] == frozenset()

    text = "Deployment uses `alpha-home-01` and `PgBouncer`."
    rev = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=_sha256(text),
    )
    pub = await mem_repo.publish_item_version(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Infra",
        summary="Infra note",
        extracted_text=text,
    )
    await repo.record_memory_version_sources(
        item_version_id=pub["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )

    build_a = await repo.create_index_build(
        item_id=pub["item"]["id"],
        item_version_id=pub["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="sha256:manifest-a",
        manifest_json={"strategy": "v2-a"},
        expected_summary_count=1,
        expected_chunk_count=1,
        expected_identifier_count=2,
    )
    build_b = await repo.create_index_build(
        item_id=pub["item"]["id"],
        item_version_id=pub["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="sha256:manifest-b",
        manifest_json={"strategy": "v2-b"},
        expected_summary_count=1,
        expected_chunk_count=1,
        expected_identifier_count=1,
    )
    assert build_a["state"] == "PENDING"
    assert build_b["state"] == "PENDING"

    # Invalid transitions rejected
    with pytest.raises(InvalidBuildTransitionError):
        await repo.transition_build_state(
            build_id=build_a["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            to_state="VALIDATED",
        )
    with pytest.raises(InvalidBuildTransitionError):
        await repo.activate_build(
            build_id=build_a["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )

    # Failed build terminal check
    build_fail = await repo.create_index_build(
        item_id=pub["item"]["id"],
        item_version_id=pub["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="sha256:manifest-fail",
    )
    failed = await repo.transition_build_state(
        build_id=build_fail["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        to_state="FAILED",
        failure_code="EMBED_TIMEOUT",
        failure_message="Embedding timed out",
    )
    assert failed["state"] == "FAILED"
    assert failed["failure_code"] == "EMBED_TIMEOUT"
    with pytest.raises(InvalidBuildTransitionError):
        await repo.transition_build_state(
            build_id=build_fail["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            to_state="BUILDING",
        )

    # Progress both build_a and build_b to VALIDATED
    for build, chunk_label, ident in (
        (build_a, "chunk-a", "alpha-home-01"),
        (build_b, "chunk-b", "PgBouncer"),
    ):
        await repo.transition_build_state(
            build_id=build["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            to_state="BUILDING",
        )
        chunks = await repo.insert_build_chunks(
            build_id=build["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            chunks=[
                {
                    "source_revision_id": rev["id"],
                    "chunk_index": 0,
                    "exact_text": text,
                    "contextual_prefix": chunk_label,
                    "retrieval_text": f"{chunk_label}\n{text}",
                    "exact_token_count": 7,
                    "retrieval_token_count": 9,
                }
            ],
        )
        await repo.insert_chunk_identifiers(
            build_id=build["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            identifiers=[
                {
                    "chunk_id": chunks[0]["id"],
                    "exact_identifier": ident,
                    "char_start": 0,
                    "char_end": len(ident),
                }
            ],
        )
        validated = await repo.transition_build_state(
            build_id=build["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            to_state="VALIDATED",
        )
        assert validated["state"] == "VALIDATED"

    # Activate build_a (and verify idempotency)
    active_a = await repo.activate_build(
        build_id=build_a["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert active_a["state"] == "ACTIVE"
    active_a_again = await repo.activate_build(
        build_id=build_a["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert active_a_again["state"] == "ACTIVE"

    active_chunks = await repo.list_active_chunks(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=pub["item"]["id"],
    )
    assert len(active_chunks) == 1
    assert active_chunks[0]["build_id"] == build_a["id"]
    assert active_chunks[0]["contextual_prefix"] == "chunk-a"

    # Activate build_b -> demotes build_a to VALIDATED
    active_b = await repo.activate_build(
        build_id=build_b["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert active_b["state"] == "ACTIVE"
    demoted_a = await repo.get_index_build(
        build_id=build_a["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert demoted_a is not None
    assert demoted_a["state"] == "VALIDATED"

    active_chunks = await repo.list_active_chunks(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=pub["item"]["id"],
    )
    assert [c["build_id"] for c in active_chunks] == [build_b["id"]]

    # Safe rollback back to build_a succeeds when current version & sources match
    rolled_back = await repo.rollback_to_build(
        target_build_id=build_a["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert rolled_back["state"] == "ACTIVE"
    active_chunks = await repo.list_active_chunks(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=pub["item"]["id"],
    )
    assert [c["build_id"] for c in active_chunks] == [build_a["id"]]


@pytest.mark.asyncio
async def test_rollback_refuses_deleted_source_or_newer_version_or_correction(
    db_pool: asyncpg.Pool,
) -> None:
    """Rollback refuses deleted sources, deleted items, and superseded versions/corrections."""
    tenant = await _seed_tenant(db_pool)
    repo = KnowledgeEvidenceRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)

    async def _make_validated_build(
        *,
        item_id: uuid.UUID,
        version_id: uuid.UUID,
        source_id: uuid.UUID,
        text: str,
        fingerprint: str,
    ) -> dict:
        b = await repo.create_index_build(
            item_id=item_id,
            item_version_id=version_id,
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            manifest_fingerprint=fingerprint,
        )
        await repo.transition_build_state(
            build_id=b["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            to_state="BUILDING",
        )
        await repo.insert_build_chunks(
            build_id=b["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            chunks=[
                {
                    "source_revision_id": source_id,
                    "chunk_index": 0,
                    "exact_text": text,
                    "retrieval_text": text,
                }
            ],
        )
        return await repo.transition_build_state(
            build_id=b["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            to_state="VALIDATED",
        )

    # Case 1: Deleted source revision prevents rollback
    text1 = "Original fact about port 5432."
    rev1 = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="pasted_text",
        exact_text=text1,
        exact_sha256=_sha256(text1),
    )
    pub1 = await mem_repo.publish_item_version(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Postgres Note",
        summary="Port 5432",
        extracted_text=text1,
    )
    await repo.record_memory_version_sources(
        item_version_id=pub1["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        sources=[{"source_revision_id": rev1["id"]}],
    )
    b1_old = await _make_validated_build(
        item_id=pub1["item"]["id"],
        version_id=pub1["version"]["id"],
        source_id=rev1["id"],
        text=text1,
        fingerprint="sha256:v1-old",
    )
    b1_cur = await _make_validated_build(
        item_id=pub1["item"]["id"],
        version_id=pub1["version"]["id"],
        source_id=rev1["id"],
        text=text1,
        fingerprint="sha256:v1-cur",
    )
    await repo.activate_build(
        build_id=b1_cur["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )

    # Active build cannot be rollback target
    with pytest.raises(UnsafeBuildRollbackError):
        await repo.rollback_to_build(
            target_build_id=b1_cur["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )

    # Delete source -> rollback to b1_old must fail (and activate_build must fail too)
    await repo.mark_source_revision_deleted(
        source_revision_id=rev1["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    with pytest.raises(UnsafeBuildRollbackError):
        await repo.rollback_to_build(
            target_build_id=b1_old["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )
    with pytest.raises(InvalidBuildTransitionError):
        await repo.activate_build(
            build_id=b1_old["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )

    # Case 2: Newer version / correction supersedes v1 -> cannot roll back to v1 build
    text_corr = "Corrected fact: port 6432 via PgBouncer."
    rev_corr = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="correction",
        exact_text=text_corr,
        exact_sha256=_sha256(text_corr),
        predecessor_revision_id=rev1["id"],
        provenance_quality="user_correction",
    )
    pub2 = await mem_repo.publish_item_version(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        target_item_id=pub1["item"]["id"],
        title="Postgres Note",
        summary="Port 6432",
        extracted_text=text_corr,
    )
    await repo.record_memory_version_sources(
        item_version_id=pub2["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        sources=[{"source_revision_id": rev_corr["id"], "source_role": "correction"}],
    )
    b2 = await _make_validated_build(
        item_id=pub2["item"]["id"],
        version_id=pub2["version"]["id"],
        source_id=rev_corr["id"],
        text=text_corr,
        fingerprint="sha256:v2-corr",
    )
    await repo.activate_build(
        build_id=b2["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )

    with pytest.raises(UnsafeBuildRollbackError):
        await repo.rollback_to_build(
            target_build_id=b1_cur["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )

    # Case 3: Mismatched source revisions on same version -> refused
    b2_alt = await _make_validated_build(
        item_id=pub2["item"]["id"],
        version_id=pub2["version"]["id"],
        source_id=rev_corr["id"],
        text=text_corr,
        fingerprint="sha256:v2-alt",
    )
    text_extra = "Extra merged source"
    rev_extra = await repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        source_kind="pasted_text",
        exact_text=text_extra,
        exact_sha256=_sha256(text_extra),
    )
    await repo.record_memory_version_sources(
        item_version_id=pub2["version"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        sources=[{"source_revision_id": rev_extra["id"], "source_role": "merged"}],
    )
    with pytest.raises(UnsafeBuildRollbackError):
        await repo.rollback_to_build(
            target_build_id=b2_alt["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )

    # Case 4: Soft-deleted item -> rollback refused
    await mem_repo.soft_delete_memory(
        item_id=pub2["item"]["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    with pytest.raises(UnsafeBuildRollbackError):
        await repo.rollback_to_build(
            target_build_id=b2_alt["id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
        )
