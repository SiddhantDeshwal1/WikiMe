"""PostgreSQL 18 integration tests for Phase 9 v2 evidence pack & exhaustive scan repository methods."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from datetime import UTC, datetime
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
    email: str = "phase9@wikime.dev",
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
            VALUES ($1, 'Phase 9 Tester', CURRENT_TIMESTAMP)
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


async def _create_source_with_blocks_and_assertions(
    repo: KnowledgeEvidenceRepository,
    *,
    tenant: dict[str, uuid.UUID],
    text: str,
    block_specs: list[dict[str, Any]] | None = None,
    assertion_specs: list[dict[str, Any]] = (),
    metadata: dict[str, Any] | None = None,
    ingested_at: datetime | None = None,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
        metadata=metadata or {},
        ingested_at=ingested_at,
    )
    blocks_input = block_specs or [
        {
            "block_type": "paragraph",
            "char_start": 0,
            "char_end": len(text),
            "block_text": text,
        }
    ]
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=blocks_input,
    )
    assertions: list[dict[str, Any]] = []
    for idx, spec in enumerate(assertion_specs):
        assertion = await repo.create_assertion(
            source_revision_id=rev["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind=spec.get("assertion_kind", "fact"),
            assertion_text=spec["assertion_text"],
            subject=spec.get("subject"),
            relation=spec.get("relation"),
            value=spec.get("value"),
            explicit_time=spec.get("explicit_time"),
            verification_status=spec.get("verification_status", "SUPPORTED"),
            manifest_fingerprint=f"fp:{rev['id']}:{idx}",
        )
        block_idx = int(spec.get("block_index", 0))
        c_start = int(spec.get("char_start", 0))
        c_end = int(spec.get("char_end", min(len(text), max(1, len(text)))))
        if not spec.get("skip_evidence", False):
            await repo.add_assertion_evidence(
                assertion_id=assertion["id"],
                source_revision_id=rev["id"],
                block_id=blocks[block_idx]["id"],
                workspace_id=ws_id,
                user_id=uid,
                char_start=c_start,
                char_end=c_end,
                quotation=text[c_start:c_end] or text[:1],
            )
        assertions.append(assertion)
    return {"source_revision": rev, "blocks": blocks, "assertions": assertions}


async def _publish_memory_with_chunks(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    summary: str = "Summary",
    source: dict[str, Any],
    chunk_specs: list[dict[str, Any]],
    assertion_decisions: list[dict[str, Any]] | None = None,
    canonical_url: str | None = None,
    activate: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]
    rev = source["source_revision"]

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
        item_id = await conn.fetchval(
            """
            INSERT INTO items (
                user_id, org_id, workspace_id, canonical_url, title, summary,
                status, source_kind, lifecycle_status
            )
            VALUES ($1, $2, $3, $4, $5, $6, 'pending', 'pasted_text', 'INDEXING')
            RETURNING id;
            """,
            uid,
            oid,
            ws_id,
            canonical_url,
            title,
            summary,
        )
        version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, 1, $4, $5, $6, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            title,
            summary,
            rev["exact_text"],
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
        expected_chunk_count=len(chunk_specs),
    )

    chunks_payload = [
        {
            "source_revision_id": spec.get("source_revision_id", rev["id"]),
            "chunk_index": spec.get("chunk_index", idx),
            "parent_block_id": spec.get("parent_block_id"),
            "section_heading_path": spec.get("section_heading_path", []),
            "source_spans": spec.get("source_spans", []),
            "exact_text": spec["exact_text"],
            "contextual_prefix": spec.get("contextual_prefix", ""),
            "retrieval_text": spec.get("retrieval_text", spec["exact_text"]),
        }
        for idx, spec in enumerate(chunk_specs)
    ]
    inserted_chunks = await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=chunks_payload,
    )

    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="BUILDING",
    )
    build = await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="VALIDATED",
    )

    decisions = (
        assertion_decisions
        if assertion_decisions is not None
        else [
            {"assertion_id": a["id"], "inclusion_status": "INCLUDED"}
            for a in source["assertions"]
        ]
    )
    if not activate:
        if decisions:
            await repo.record_memory_version_assertions(
                item_version_id=version_id,
                workspace_id=ws_id,
                user_id=uid,
                assertions=decisions,
            )
        return {
            "item_id": item_id,
            "version_id": version_id,
            "build": build,
            "chunks": inserted_chunks,
            "assertions": source["assertions"],
        }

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
        assertion_decisions=decisions,
        title=title,
        summary=summary,
        now=now,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build": activated["build"],
        "chunks": inserted_chunks,
        "assertions": source["assertions"],
        "activation": activated,
    }


@pytest.mark.asyncio
async def test_fetch_neighbor_chunks_scoping_and_ordering(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify neighbor chunk lookup enforces active build, non-deleted source/item, and tenant scope."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="nbr_a@wikime.dev", org_name="NbrOrgA")
    tenant_b = await _seed_tenant(db_pool, email="nbr_b@wikime.dev", org_name="NbrOrgB")

    text = "Header paragraph. Anchor chunk body. Trailing detail chunk."
    src_a = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_a,
        text=text,
        metadata={"original_filename": "runbook.md"},
    )
    block_id = src_a["blocks"][0]["id"]
    pub_a = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Operations Runbook",
        source=src_a,
        canonical_url="https://docs.example.com/ops",
        chunk_specs=[
            {
                "chunk_index": 0,
                "parent_block_id": block_id,
                "section_heading_path": ["Ops", "Overview"],
                "source_spans": [{"start": 0, "end": 17}],
                "exact_text": "Header paragraph.",
            },
            {
                "chunk_index": 1,
                "parent_block_id": block_id,
                "section_heading_path": ["Ops", "Overview"],
                "source_spans": [{"start": 18, "end": 36}],
                "exact_text": "Anchor chunk body.",
            },
            {
                "chunk_index": 2,
                "parent_block_id": block_id,
                "section_heading_path": ["Ops", "Overview"],
                "source_spans": [{"start": 37, "end": 59}],
                "exact_text": "Trailing detail chunk.",
            },
        ],
    )

    # Inactive VALIDATED build for tenant_a must never be returned.
    src_inactive = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_a,
        text="Inactive build chunk text.",
    )
    pub_inactive = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Inactive Draft",
        source=src_inactive,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Inactive build chunk text."}],
        activate=False,
    )

    # Empty or all-negative target_indices short-circuits cleanly.
    assert (
        await repo.fetch_neighbor_chunks(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            build_id=pub_a["build"]["id"],
            source_revision_id=src_a["source_revision"]["id"],
            target_indices=[-1],
        )
        == []
    )

    # Requested [2, 0, -1, 99] returns [0, 2] ordered ASC with metadata decoded.
    neighbors = await repo.fetch_neighbor_chunks(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        build_id=pub_a["build"]["id"],
        source_revision_id=src_a["source_revision"]["id"],
        target_indices=[2, 0, -1, 99],
    )
    assert [n["chunk_index"] for n in neighbors] == [0, 2]
    assert neighbors[0]["item_title"] == "Operations Runbook"
    assert neighbors[0]["source_filename"] == "runbook.md"
    assert neighbors[0]["source_url"] == "https://docs.example.com/ops"
    assert neighbors[0]["section_heading_path"] == ["Ops", "Overview"]
    assert neighbors[0]["source_spans"] == [{"start": 0, "end": 17}]

    # Inactive build returns nothing.
    assert (
        await repo.fetch_neighbor_chunks(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            build_id=pub_inactive["build"]["id"],
            source_revision_id=src_inactive["source_revision"]["id"],
            target_indices=[0],
        )
        == []
    )

    # Cross-tenant access returns nothing.
    assert (
        await repo.fetch_neighbor_chunks(
            workspace_id=tenant_b["workspace_id"],
            user_id=tenant_b["user_id"],
            build_id=pub_a["build"]["id"],
            source_revision_id=src_a["source_revision"]["id"],
            target_indices=[0, 2],
        )
        == []
    )

    # Soft-deleting source_revision hides chunks immediately.
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE knowledge_source_revisions SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            src_a["source_revision"]["id"],
        )
    assert (
        await repo.fetch_neighbor_chunks(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            build_id=pub_a["build"]["id"],
            source_revision_id=src_a["source_revision"]["id"],
            target_indices=[0, 2],
        )
        == []
    )


@pytest.mark.asyncio
async def test_fetch_parent_blocks_for_chunks_includes_ancestors_and_guards_deleted(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify parent block lookup returns requested blocks + parent header blocks while guarding deleted/tenant."""
    repo = KnowledgeEvidenceRepository(db_pool)
    tenant_a = await _seed_tenant(db_pool, email="blk_a@wikime.dev", org_name="BlkOrgA")
    tenant_b = await _seed_tenant(db_pool, email="blk_b@wikime.dev", org_name="BlkOrgB")

    full_text = "## Regional SLA\n| Region | SLA |\n| us-east | 99.99% |"
    rev = await repo.create_source_revision(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_kind="pasted_text",
        exact_text=full_text,
        exact_sha256=compute_exact_source_sha256(full_text),
    )
    heading_id = uuid.uuid4()
    table_id = uuid.uuid4()
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        blocks=[
            {
                "id": heading_id,
                "block_order": 0,
                "block_type": "heading",
                "heading_path": ["Regional SLA"],
                "char_start": 0,
                "char_end": 15,
                "block_text": "## Regional SLA",
            },
            {
                "id": table_id,
                "block_order": 1,
                "block_type": "table",
                "heading_path": ["Regional SLA"],
                "parent_block_id": heading_id,
                "char_start": 16,
                "char_end": len(full_text),
                "block_text": "| Region | SLA |\n| us-east | 99.99% |",
            },
        ],
    )
    assert len(blocks) == 2

    fetched = await repo.fetch_parent_blocks_for_chunks(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_revision_id=rev["id"],
        block_ids=[table_id],
    )
    assert [b["id"] for b in fetched] == [heading_id, table_id]
    assert fetched[0]["heading_path"] == ["Regional SLA"]
    assert "99.99%" in fetched[1]["block_text"]

    # Empty block_ids or cross-tenant returns [].
    assert (
        await repo.fetch_parent_blocks_for_chunks(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            source_revision_id=rev["id"],
            block_ids=[],
        )
        == []
    )
    assert (
        await repo.fetch_parent_blocks_for_chunks(
            workspace_id=tenant_b["workspace_id"],
            user_id=tenant_b["user_id"],
            source_revision_id=rev["id"],
            block_ids=[table_id],
        )
        == []
    )

    # Soft-deleting source_revision blocks parent lookup.
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE knowledge_source_revisions SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            rev["id"],
        )
    assert (
        await repo.fetch_parent_blocks_for_chunks(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            source_revision_id=rev["id"],
            block_ids=[table_id],
        )
        == []
    )


@pytest.mark.asyncio
async def test_fetch_chunk_assertions_and_conflicts_statuses_and_isolation(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify assertion status, span evidence, KEEP_BOTH conflicts, and deletion/tenant isolation."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="asrt_a@wikime.dev", org_name="AsrtOrgA")
    tenant_b = await _seed_tenant(db_pool, email="asrt_b@wikime.dev", org_name="AsrtOrgB")

    text_1 = "Primary policy timeout is 30s. Legacy /v1/auth was retired."
    src_1 = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_a,
        text=text_1,
        assertion_specs=[
            {
                "assertion_text": "Primary policy timeout is 30s.",
                "char_start": 0,
                "char_end": 30,
                "explicit_time": "2025-01-10",
            },
            {
                "assertion_text": "Use /v1/auth for authentication.",
                "char_start": 31,
                "char_end": len(text_1),
                "explicit_time": "2024-05-01",
            },
        ],
    )
    a1_active, a1_legacy = src_1["assertions"]

    text_2 = "EU clusters use a 60s timeout. Use /v2/auth for authentication."
    src_2 = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_a,
        text=text_2,
        assertion_specs=[
            {
                "assertion_text": "EU clusters use a 60s timeout.",
                "char_start": 0,
                "char_end": 30,
                "explicit_time": "2025-02-01",
            },
            {
                "assertion_text": "Use /v2/auth for authentication.",
                "char_start": 31,
                "char_end": len(text_2),
            },
        ],
    )
    a2_eu, a2_auth = src_2["assertions"]

    # Deleted counterpart source revision must never leak into conflict annotations.
    src_deleted = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_a,
        text="Deleted secret exception 999s.",
        assertion_specs=[{"assertion_text": "Deleted secret exception 999s."}],
    )
    a_del = src_deleted["assertions"][0]

    pub_1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Global Timeout & Auth",
        source=src_1,
        chunk_specs=[{"chunk_index": 0, "exact_text": text_1}],
        assertion_decisions=[
            {"assertion_id": a1_active["id"], "inclusion_status": "INCLUDED"},
            {
                "assertion_id": a1_legacy["id"],
                "inclusion_status": "SUPERSEDED",
                "superseded_by_assertion_id": a2_auth["id"],
                "decision_at": datetime(2025, 2, 2, tzinfo=UTC),
            },
        ],
    )
    pub_2 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="EU Policy & v2 Auth",
        source=src_2,
        chunk_specs=[{"chunk_index": 0, "exact_text": text_2}],
    )

    # Create KEEP_BOTH CONTRADICTORY relationship between a2_eu and a1_active,
    # SUPERSEDES/REPLACE_EXISTING between a2_auth and a1_legacy (should not emit conflict),
    # and a relationship to src_deleted (which will be soft-deleted).
    rel_keep_both = await repo.create_assertion_relationship(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        incoming_assertion_id=a2_eu["id"],
        existing_assertion_id=a1_active["id"],
        relationship_type="CONTRADICTORY",
        explanation="Global default is 30s; EU region keeps 60s.",
        requires_resolution=True,
        resolution_status="RESOLVED",
        resolution_action="KEEP_BOTH",
        decision_at=datetime(2025, 2, 1, tzinfo=UTC),
    )
    await repo.create_assertion_relationship(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        incoming_assertion_id=a2_auth["id"],
        existing_assertion_id=a1_legacy["id"],
        relationship_type="SUPERSEDES",
        explanation="Replaced v1 auth with v2 auth.",
        resolution_status="RESOLVED",
        resolution_action="REPLACE_EXISTING",
    )
    await repo.create_assertion_relationship(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        incoming_assertion_id=a_del["id"],
        existing_assertion_id=a1_active["id"],
        relationship_type="CONTRADICTORY",
        explanation="Deleted conflict text.",
        resolution_status="PENDING",
    )

    # Seed tenant_b assertion + conflict to ensure complete tenant isolation.
    src_b = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_b,
        text="Tenant B confidential policy 120s.",
        assertion_specs=[{"assertion_text": "Tenant B confidential policy 120s."}],
    )
    pub_b = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Tenant B Policy",
        source=src_b,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Tenant B confidential policy 120s."}],
    )

    # Soft-delete src_deleted before querying.
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE knowledge_source_revisions SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            src_deleted["source_revision"]["id"],
        )

    rows = await repo.fetch_chunk_assertions_and_conflicts(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        item_version_ids=[pub_1["version_id"], pub_2["version_id"], pub_b["version_id"]],
        source_revision_ids=[
            src_1["source_revision"]["id"],
            src_2["source_revision"]["id"],
            src_b["source_revision"]["id"],
            src_deleted["source_revision"]["id"],
        ],
    )

    by_assertion = {row["assertion_id"]: row for row in rows}
    assert set(by_assertion.keys()) == {
        a1_active["id"],
        a1_legacy["id"],
        a2_eu["id"],
        a2_auth["id"],
    }

    # Check a1_active sees KEEP_BOTH conflict pointing to pub_2 / a2_eu, and NOT deleted or tenant_b.
    row_a1 = by_assertion[a1_active["id"]]
    assert row_a1["inclusion_status"] == "INCLUDED"
    assert row_a1["char_start"] == 0
    assert row_a1["char_end"] == 30
    assert len(row_a1["relationships"]) == 1
    rel_1 = row_a1["relationships"][0]
    assert rel_1["relationship_id"] == rel_keep_both["id"]
    assert rel_1["relationship_type"] == "CONTRADICTORY"
    assert rel_1["resolution_action"] == "KEEP_BOTH"
    assert rel_1["counterpart_item_id"] == pub_2["item_id"]
    assert rel_1["counterpart_assertion_text"] == "EU clusters use a 60s timeout."
    assert rel_1["counterpart_date"] == "2025-02-01"

    # Check a2_eu also sees KEEP_BOTH conflict pointing back to pub_1 / a1_active.
    row_a2_eu = by_assertion[a2_eu["id"]]
    assert len(row_a2_eu["relationships"]) == 1
    assert row_a2_eu["relationships"][0]["counterpart_item_id"] == pub_1["item_id"]
    assert (
        row_a2_eu["relationships"][0]["counterpart_assertion_text"]
        == "Primary policy timeout is 30s."
    )

    # Check a1_legacy has SUPERSEDED status, superseded_by_assertion_id, and zero conflict rows.
    row_legacy = by_assertion[a1_legacy["id"]]
    assert row_legacy["inclusion_status"] == "SUPERSEDED"
    assert row_legacy["status"] == "SUPERSEDED"
    assert row_legacy["superseded_by_assertion_id"] == a2_auth["id"]
    assert row_legacy["relationships"] == []

    # Empty inputs short-circuit to [].
    assert (
        await repo.fetch_chunk_assertions_and_conflicts(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            item_version_ids=[],
            source_revision_ids=[],
        )
        == []
    )


@pytest.mark.asyncio
async def test_list_scoped_items_or_assertions_page_keyset_and_isolation(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify deterministic keyset pagination, active-only filtering, and tenant isolation."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="scan_a@wikime.dev", org_name="ScanOrgA")
    tenant_b = await _seed_tenant(db_pool, email="scan_b@wikime.dev", org_name="ScanOrgB")

    expected_assertion_ids: set[uuid.UUID] = set()
    for idx in range(4):
        text = f"Deployment #{idx} uses blue-green rollout. Excluded legacy note #{idx}."
        src = await _create_source_with_blocks_and_assertions(
            repo,
            tenant=tenant_a,
            text=text,
            assertion_specs=[
                {"assertion_text": f"Deployment #{idx} uses blue-green rollout."},
                {"assertion_text": f"Excluded legacy note #{idx}."},
            ],
        )
        included_a, excluded_a = src["assertions"]
        expected_assertion_ids.add(included_a["id"])
        await _publish_memory_with_chunks(
            db_pool,
            repo,
            ingest_repo,
            tenant=tenant_a,
            title=f"Deployment {idx}",
            summary=f"Summary {idx}",
            source=src,
            chunk_specs=[{"chunk_index": 0, "exact_text": text}],
            assertion_decisions=[
                {"assertion_id": included_a["id"], "inclusion_status": "INCLUDED"},
                {"assertion_id": excluded_a["id"], "inclusion_status": "EXCLUDED"},
            ],
        )

    # Inactive item and deleted item in tenant_a must NOT appear.
    src_unindexed = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_a,
        text="Unindexed draft secret.",
        assertion_specs=[{"assertion_text": "Unindexed draft secret."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Draft Item",
        source=src_unindexed,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Unindexed draft secret."}],
        activate=False,
    )

    src_deleted_item = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_a,
        text="Deleted item fact.",
        assertion_specs=[{"assertion_text": "Deleted item fact."}],
    )
    pub_deleted_item = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Deleted Item",
        source=src_deleted_item,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Deleted item fact."}],
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP, lifecycle_status = 'DELETED' WHERE id = $1;",
            pub_deleted_item["item_id"],
        )

    # Tenant B active item must NOT appear for Tenant A.
    src_b = await _create_source_with_blocks_and_assertions(
        repo,
        tenant=tenant_b,
        text="Tenant B deployment secret.",
        assertion_specs=[{"assertion_text": "Tenant B deployment secret."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Tenant B Deployment",
        source=src_b,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Tenant B deployment secret."}],
    )

    # Paginate with exact multiple limit=2 -> 2 pages, no spurious trailing empty page!
    all_rows: list[dict[str, Any]] = []
    cursor: str | None = None
    pages = 0
    while True:
        page_rows, next_cursor = await repo.list_scoped_items_or_assertions_page(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            cursor=cursor,
            limit=2,
        )
        pages += 1
        all_rows.extend(page_rows)
        if next_cursor is None:
            break
        cursor = next_cursor

    assert pages == 2
    assert len(all_rows) == 4
    assert {r["assertion_id"] for r in all_rows} == expected_assertion_ids
    keys = [(r["item_id"], r["assertion_id"]) for r in all_rows]
    assert keys == sorted(keys)
    assert all(r["workspace_id"] == tenant_a["workspace_id"] for r in all_rows)
    assert all(r["user_id"] == tenant_a["user_id"] for r in all_rows)

    with pytest.raises(ValueError, match="Invalid pagination cursor"):
        await repo.list_scoped_items_or_assertions_page(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            cursor="malformed-cursor",
            limit=10,
        )
