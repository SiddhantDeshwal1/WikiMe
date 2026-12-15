"""PostgreSQL 18 integration tests for Phase 6 Stage 6.3 source deletion, retention & pruning."""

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
from wikime_db.repositories import (
    IngestRepository,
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
    pool: asyncpg.Pool,
    *,
    email: str = "deletion@wikime.dev",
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
            VALUES ($1, 'Deletion Tester', CURRENT_TIMESTAMP)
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


async def _create_source_with_assertions(
    repo: KnowledgeEvidenceRepository,
    *,
    tenant: dict[str, uuid.UUID],
    text: str,
    assertion_texts: list[str],
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
    )
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=[{"block_type": "paragraph", "char_start": 0, "char_end": len(text)}],
    )
    assertions: list[dict[str, Any]] = []
    for idx, a_text in enumerate(assertion_texts):
        assertion = await repo.create_assertion(
            source_revision_id=rev["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind="fact",
            assertion_text=a_text,
            manifest_fingerprint=f"fp:{rev['id']}:{idx}",
        )
        await repo.add_assertion_evidence(
            assertion_id=assertion["id"],
            source_revision_id=rev["id"],
            block_id=blocks[0]["id"],
            workspace_id=ws_id,
            user_id=uid,
            char_start=0,
            char_end=min(len(text), 20),
            quotation=text[: min(len(text), 20)],
        )
        assertions.append(assertion)
    return {"source_revision": rev, "block": blocks[0], "assertions": assertions}


async def _publish_memory_from_sources(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    primary_source: dict[str, Any],
    extra_sources: list[tuple[dict[str, Any], str]] = (),
    existing_item_id: uuid.UUID | None = None,
    version_number: int = 1,
    expected_prior_version_id: uuid.UUID | None = None,
    expected_prior_build_id: uuid.UUID | None = None,
    activate: bool = True,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]
    primary_rev = primary_source["source_revision"]

    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=primary_rev["exact_text"],
        source_revision_id=primary_rev["id"],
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
            primary_rev["id"],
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
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, $4, $5, 'Summary', $6, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            version_number,
            title,
            primary_rev["exact_text"],
        )

    source_links = [{"source_revision_id": primary_rev["id"], "source_role": "primary"}]
    all_assertions = list(primary_source["assertions"])
    chunks: list[dict[str, Any]] = [
        {
            "source_revision_id": primary_rev["id"],
            "chunk_index": 0,
            "exact_text": primary_rev["exact_text"],
            "retrieval_text": primary_rev["exact_text"],
        }
    ]
    for idx, (extra_src, role) in enumerate(extra_sources, start=1):
        extra_rev = extra_src["source_revision"]
        source_links.append({"source_revision_id": extra_rev["id"], "source_role": role})
        all_assertions.extend(extra_src["assertions"])
        chunks.append(
            {
                "source_revision_id": extra_rev["id"],
                "chunk_index": idx,
                "exact_text": extra_rev["exact_text"],
                "retrieval_text": extra_rev["exact_text"],
            }
        )

    await repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=source_links,
    )

    build = await repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(
            f"{item_id}:{version_id}:{uuid.uuid4()}".encode()
        ).hexdigest(),
        expected_chunk_count=len(chunks),
    )
    await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=chunks,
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

    decisions = [
        {"assertion_id": a["id"], "inclusion_status": "INCLUDED"} for a in all_assertions
    ]
    if not activate:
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
            "draft": draft,
            "assertions": all_assertions,
        }

    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    activated = await repo.atomic_activate_version_and_build(
        ingest_id=draft["id"],
        build_id=build["id"],
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=primary_rev["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        expected_prior_version_id=expected_prior_version_id,
        expected_prior_build_id=expected_prior_build_id,
        assertion_decisions=decisions,
        title=title,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build": activated["build"],
        "draft": draft,
        "assertions": all_assertions,
        "activation": activated,
    }


@pytest.mark.asyncio
async def test_shared_merged_source_retention_and_pruning(
    db_pool: asyncpg.Pool,
) -> None:
    """Revoking Memory A keeps shared Source S intact for Memory B; revoking Memory B prunes Source S."""
    tenant = await _seed_tenant(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    src_shared = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Shared architecture decision: Postgres is the system of record.",
        assertion_texts=[
            "Postgres is the system of record.",
            "Vector stores derive from committed Postgres builds.",
        ],
    )
    src_a_only = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Memory A exclusive note: Redis caches short-lived session lookups.",
        assertion_texts=["Redis caches short-lived session lookups."],
    )

    mem_a = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Memory A",
        primary_source=src_a_only,
        extra_sources=[(src_shared, "merged")],
    )
    mem_b = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Memory B",
        primary_source=src_shared,
    )

    shared_id = src_shared["source_revision"]["id"]
    a_only_id = src_a_only["source_revision"]["id"]

    refs_before = await repo.list_source_revision_references(
        source_revision_id=shared_id,
        workspace_id=ws_id,
        user_id=uid,
    )
    assert refs_before is not None
    assert refs_before["source_revision"]["id"] == shared_id
    assert refs_before["drafts"] == []
    assert {m["item_id"] for m in refs_before["memories"]} == {
        mem_a["item_id"],
        mem_b["item_id"],
    }
    assert all(m["is_current_version"] is True for m in refs_before["memories"])

    ws_rev_before = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    ts_revoke_a = datetime(2026, 12, 14, 15, 20, 0, tzinfo=UTC)
    revoke_a = await repo.revoke_memory_and_prune_unreferenced_sources(
        item_id=mem_a["item_id"],
        workspace_id=ws_id,
        user_id=uid,
        deleted_at=ts_revoke_a,
    )

    assert revoke_a["item_id"] == mem_a["item_id"]
    assert revoke_a["retained_source_revision_ids"] == [shared_id]
    assert revoke_a["pruned_source_revision_ids"] == [a_only_id]
    assert revoke_a["knowledge_revision"] == ws_rev_before + 1

    # Exclusive Source A_only and its assertions are pruned
    assert (
        await repo.get_source_revision(
            source_revision_id=a_only_id, workspace_id=ws_id, user_id=uid
        )
        is None
    )
    a_only_assertions, a_only_count = await repo.list_assertions_for_source_revision(
        source_revision_id=a_only_id, workspace_id=ws_id, user_id=uid
    )
    assert a_only_assertions == []
    assert a_only_count == 0

    # Shared Source S, its snippets, and assertions remain intact for Memory B
    assert (
        await repo.get_source_revision(
            source_revision_id=shared_id, workspace_id=ws_id, user_id=uid
        )
        is not None
    )
    snippet = await repo.get_source_snippet(
        source_revision_id=shared_id,
        workspace_id=ws_id,
        user_id=uid,
        char_start=0,
        char_end=28,
    )
    assert snippet is not None
    assert snippet["snippet"] == "Shared architecture decision"

    shared_assertions, shared_count = await repo.list_assertions_for_source_revision(
        source_revision_id=shared_id, workspace_id=ws_id, user_id=uid
    )
    assert shared_count == 2
    assert len(shared_assertions) == 2

    mem_b_mva = await repo.list_memory_version_assertions(
        item_version_id=mem_b["version_id"],
        workspace_id=ws_id,
        user_id=uid,
    )
    assert len(mem_b_mva) == 2
    assert all(row["inclusion_status"] == "INCLUDED" for row in mem_b_mva)

    refs_mid = await repo.list_source_revision_references(
        source_revision_id=shared_id,
        workspace_id=ws_id,
        user_id=uid,
    )
    assert refs_mid is not None
    assert [m["item_id"] for m in refs_mid["memories"]] == [mem_b["item_id"]]

    async with db_pool.acquire() as conn:
        item_a_row = await conn.fetchrow(
            "SELECT lifecycle_status, deleted_at, active_knowledge_build_id FROM items WHERE id = $1;",
            mem_a["item_id"],
        )
        assert item_a_row["lifecycle_status"] == "DELETED"
        assert item_a_row["deleted_at"] == ts_revoke_a
        assert item_a_row["active_knowledge_build_id"] is None

        item_b_row = await conn.fetchrow(
            "SELECT lifecycle_status, deleted_at, active_knowledge_build_id FROM items WHERE id = $1;",
            mem_b["item_id"],
        )
        assert item_b_row["lifecycle_status"] == "INDEXED"
        assert item_b_row["deleted_at"] is None
        assert item_b_row["active_knowledge_build_id"] == mem_b["build"]["id"]

    # Now revoke Memory B — Source S has no remaining active references and must be pruned
    ts_revoke_b = datetime(2026, 12, 14, 15, 21, 0, tzinfo=UTC)
    revoke_b = await repo.revoke_memory_and_prune_unreferenced_sources(
        item_id=mem_b["item_id"],
        workspace_id=ws_id,
        user_id=uid,
        deleted_at=ts_revoke_b,
    )
    assert revoke_b["item_id"] == mem_b["item_id"]
    assert revoke_b["retained_source_revision_ids"] == []
    assert revoke_b["pruned_source_revision_ids"] == [shared_id]
    assert revoke_b["knowledge_revision"] == ws_rev_before + 2

    assert (
        await repo.get_source_revision(
            source_revision_id=shared_id, workspace_id=ws_id, user_id=uid
        )
        is None
    )
    assert (
        await repo.get_source_snippet(
            source_revision_id=shared_id,
            workspace_id=ws_id,
            user_id=uid,
            char_start=0,
            char_end=10,
        )
        is None
    )
    after_assertions, after_count = await repo.list_assertions_for_source_revision(
        source_revision_id=shared_id, workspace_id=ws_id, user_id=uid
    )
    assert after_assertions == []
    assert after_count == 0
    assert (
        await repo.list_source_revision_references(
            source_revision_id=shared_id, workspace_id=ws_id, user_id=uid
        )
        is None
    )


@pytest.mark.asyncio
async def test_revoke_memory_retains_source_referenced_by_active_draft(
    db_pool: asyncpg.Pool,
) -> None:
    """An active non-discarded ingest_draft keeps a shared source alive until discarded."""
    tenant = await _seed_tenant(db_pool, email="draft-retain@wikime.dev")
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    src = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Draft-retained source payload.",
        assertion_texts=["Draft-retained assertion."],
    )
    src_id = src["source_revision"]["id"]

    mem_a = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Memory A",
        primary_source=src,
    )

    active_draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=src["source_revision"]["exact_text"],
        source_revision_id=src_id,
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE ingest_drafts SET status = 'AWAITING_REVIEW', proposed_title = 'Pending Draft' WHERE id = $1;",
            active_draft["id"],
        )

    refs = await repo.list_source_revision_references(
        source_revision_id=src_id, workspace_id=ws_id, user_id=uid
    )
    assert refs is not None
    assert [d["ingest_id"] for d in refs["drafts"]] == [active_draft["id"]]
    assert refs["drafts"][0]["status"] == "AWAITING_REVIEW"
    assert refs["drafts"][0]["title"] == "Pending Draft"

    res_1 = await repo.revoke_memory_and_prune_unreferenced_sources(
        item_id=mem_a["item_id"],
        workspace_id=ws_id,
        user_id=uid,
    )
    assert res_1["retained_source_revision_ids"] == [src_id]
    assert res_1["pruned_source_revision_ids"] == []
    assert (
        await repo.get_source_revision(
            source_revision_id=src_id, workspace_id=ws_id, user_id=uid
        )
        is not None
    )

    # Discard the draft and revoke again -> now unreferenced source is pruned
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE ingest_drafts SET status = 'DISCARDED' WHERE id = $1;",
            active_draft["id"],
        )

    res_2 = await repo.revoke_memory_and_prune_unreferenced_sources(
        item_id=mem_a["item_id"],
        workspace_id=ws_id,
        user_id=uid,
    )
    assert res_2["retained_source_revision_ids"] == []
    assert res_2["pruned_source_revision_ids"] == [src_id]
    assert (
        await repo.get_source_revision(
            source_revision_id=src_id, workspace_id=ws_id, user_id=uid
        )
        is None
    )


@pytest.mark.asyncio
async def test_delete_source_revision_everywhere_cascades_and_is_idempotent(
    db_pool: asyncpg.Pool,
) -> None:
    """delete_source_revision_everywhere revokes across all memories, fails builds, excludes assertions, and clears active draft analysis."""
    tenant = await _seed_tenant(db_pool, email="everywhere@wikime.dev")
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    src_target = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Target source to delete everywhere across memories.",
        assertion_texts=[
            "Target assertion 1.",
            "Target assertion 2.",
        ],
    )
    src_keep = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Unrelated source that must remain active.",
        assertion_texts=["Unrelated assertion stays INCLUDED."],
    )
    target_rev_id = src_target["source_revision"]["id"]

    # Memory A: merges src_keep + src_target (ACTIVE build referencing both)
    mem_a = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Memory A Merged",
        primary_source=src_keep,
        extra_sources=[(src_target, "merged")],
    )
    # Memory B: primary src_target (ACTIVE build)
    mem_b = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Memory B Target",
        primary_source=src_target,
    )
    # Memory C: v1 uses src_keep (ACTIVE build stays intact), v2 staged VALIDATED build uses src_target
    mem_c_v1 = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Memory C v1",
        primary_source=src_keep,
    )
    mem_c_v2 = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Memory C v2",
        primary_source=src_target,
        existing_item_id=mem_c_v1["item_id"],
        version_number=2,
        activate=False,
    )

    # Active draft referencing src_target
    pending_draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=src_target["source_revision"]["exact_text"],
        source_revision_id=target_rev_id,
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = 'Pending Target Draft',
                analyzed_source_revision_id = $2
            WHERE id = $1;
            """,
            pending_draft["id"],
            target_rev_id,
        )

    refs = await repo.list_source_revision_references(
        source_revision_id=target_rev_id,
        workspace_id=ws_id,
        user_id=uid,
    )
    assert refs is not None
    assert {m["item_id"] for m in refs["memories"]} == {
        mem_a["item_id"],
        mem_b["item_id"],
        mem_c_v1["item_id"],
    }
    assert {d["ingest_id"] for d in refs["drafts"]} == {
        mem_c_v2["draft"]["id"],
        pending_draft["id"],
    }

    ws_rev_before = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    ts_del = datetime(2026, 12, 14, 15, 30, 0, tzinfo=UTC)
    result = await repo.delete_source_revision_everywhere(
        source_revision_id=target_rev_id,
        workspace_id=ws_id,
        user_id=uid,
        deleted_at=ts_del,
    )

    assert result is not None
    assert result["source_revision_id"] == target_rev_id
    assert set(result["affected_item_ids"]) == {
        mem_a["item_id"],
        mem_b["item_id"],
        mem_c_v1["item_id"],
    }
    assert set(result["invalidated_build_ids"]) == {
        mem_a["build"]["id"],
        mem_b["build"]["id"],
        mem_c_v2["build"]["id"],
    }
    assert result["knowledge_revision"] == ws_rev_before + 1

    # Source revision and derived assertions soft-deleted
    assert (
        await repo.get_source_revision(
            source_revision_id=target_rev_id, workspace_id=ws_id, user_id=uid
        )
        is None
    )
    del_assertions, del_count = await repo.list_assertions_for_source_revision(
        source_revision_id=target_rev_id, workspace_id=ws_id, user_id=uid
    )
    assert del_assertions == []
    assert del_count == 0

    # Unrelated source stays intact
    assert (
        await repo.get_source_revision(
            source_revision_id=src_keep["source_revision"]["id"],
            workspace_id=ws_id,
            user_id=uid,
        )
        is not None
    )

    # Memory A: target assertions EXCLUDED, kept assertion still INCLUDED
    mem_a_mva = await repo.list_memory_version_assertions(
        item_version_id=mem_a["version_id"], workspace_id=ws_id, user_id=uid
    )
    mva_by_aid = {r["assertion_id"]: r["inclusion_status"] for r in mem_a_mva}
    assert mva_by_aid[src_keep["assertions"][0]["id"]] == "INCLUDED"
    for a in src_target["assertions"]:
        assert mva_by_aid[a["id"]] == "EXCLUDED"

    # Memory B: all target assertions EXCLUDED
    mem_b_mva = await repo.list_memory_version_assertions(
        item_version_id=mem_b["version_id"], workspace_id=ws_id, user_id=uid
    )
    assert all(r["inclusion_status"] == "EXCLUDED" for r in mem_b_mva)

    # Builds marked FAILED with SOURCE_DELETED; active_knowledge_build_id cleared only where invalidated
    async with db_pool.acquire() as conn:
        for bid in (mem_a["build"]["id"], mem_b["build"]["id"], mem_c_v2["build"]["id"]):
            b_row = await conn.fetchrow(
                "SELECT state, failure_code, failure_message, failed_at FROM knowledge_index_builds WHERE id = $1;",
                bid,
            )
            assert b_row["state"] == "FAILED"
            assert b_row["failure_code"] == "SOURCE_DELETED"
            assert b_row["failure_message"] == "Referenced source revision deleted."
            assert b_row["failed_at"] == ts_del

        keep_b_row = await conn.fetchrow(
            "SELECT state FROM knowledge_index_builds WHERE id = $1;",
            mem_c_v1["build"]["id"],
        )
        assert keep_b_row["state"] == "ACTIVE"

        item_a = await conn.fetchrow(
            "SELECT active_knowledge_build_id, knowledge_revision FROM items WHERE id = $1;",
            mem_a["item_id"],
        )
        assert item_a["active_knowledge_build_id"] is None
        assert item_a["knowledge_revision"] == 2

        item_b = await conn.fetchrow(
            "SELECT active_knowledge_build_id, knowledge_revision FROM items WHERE id = $1;",
            mem_b["item_id"],
        )
        assert item_b["active_knowledge_build_id"] is None
        assert item_b["knowledge_revision"] == 2

        item_c = await conn.fetchrow(
            "SELECT active_knowledge_build_id, knowledge_revision FROM items WHERE id = $1;",
            mem_c_v1["item_id"],
        )
        assert item_c["active_knowledge_build_id"] == mem_c_v1["build"]["id"]
        assert item_c["knowledge_revision"] == 2

        draft_row = await conn.fetchrow(
            "SELECT analyzed_source_revision_id FROM ingest_drafts WHERE id = $1;",
            pending_draft["id"],
        )
        assert draft_row["analyzed_source_revision_id"] is None

    # Stale draft confirmation against deleted source is blocked cleanly
    with pytest.raises(KnowledgeRevisionConflictError):
        await repo.atomic_activate_version_and_build(
            ingest_id=mem_c_v2["draft"]["id"],
            build_id=mem_c_v2["build"]["id"],
            item_id=mem_c_v1["item_id"],
            item_version_id=mem_c_v2["version_id"],
            workspace_id=ws_id,
            user_id=uid,
            source_revision_id=target_rev_id,
            expected_review_revision=1,
            expected_knowledge_revision=ws_rev_before + 1,
            expected_prior_version_id=mem_c_v1["version_id"],
            expected_prior_build_id=mem_c_v1["build"]["id"],
        )

    # Idempotent second call returns None and does not bump workspace knowledge_revision
    second = await repo.delete_source_revision_everywhere(
        source_revision_id=target_rev_id,
        workspace_id=ws_id,
        user_id=uid,
    )
    assert second is None
    assert (
        await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
        == ws_rev_before + 1
    )
    assert (
        await repo.list_source_revision_references(
            source_revision_id=target_rev_id, workspace_id=ws_id, user_id=uid
        )
        is None
    )


@pytest.mark.asyncio
async def test_source_deletion_and_retention_tenant_isolation(
    db_pool: asyncpg.Pool,
) -> None:
    """Cross-tenant and cross-user calls cannot read, delete, or prune another owner's source or memory."""
    tenant_1 = await _seed_tenant(db_pool, email="owner1@wikime.dev", org_name="Org1")
    tenant_2 = await _seed_tenant(db_pool, email="owner2@wikime.dev", org_name="Org2")

    # Add a second user inside tenant_1's workspace to verify user_id isolation too
    async with db_pool.acquire() as conn, conn.transaction():
        other_user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('peer@wikime.dev', 'Workspace Peer', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'member');",
            tenant_1["workspace_id"],
            other_user_id,
        )

    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    src_1 = await _create_source_with_assertions(
        repo,
        tenant=tenant_1,
        text="Tenant 1 confidential source.",
        assertion_texts=["Tenant 1 confidential assertion."],
    )
    mem_1 = await _publish_memory_from_sources(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_1,
        title="Tenant 1 Memory",
        primary_source=src_1,
    )
    rev_1_id = src_1["source_revision"]["id"]
    ws1_rev_before = await repo.get_workspace_knowledge_revision(
        workspace_id=tenant_1["workspace_id"]
    )

    for attacker_ws, attacker_uid in (
        (tenant_2["workspace_id"], tenant_2["user_id"]),
        (tenant_1["workspace_id"], other_user_id),
    ):
        assert (
            await repo.list_source_revision_references(
                source_revision_id=rev_1_id,
                workspace_id=attacker_ws,
                user_id=attacker_uid,
            )
            is None
        )
        assert (
            await repo.delete_source_revision_everywhere(
                source_revision_id=rev_1_id,
                workspace_id=attacker_ws,
                user_id=attacker_uid,
            )
            is None
        )

    # Cross-tenant revoke leaves tenant_1 untouched
    t2_revoke = await repo.revoke_memory_and_prune_unreferenced_sources(
        item_id=mem_1["item_id"],
        workspace_id=tenant_2["workspace_id"],
        user_id=tenant_2["user_id"],
    )
    assert t2_revoke["retained_source_revision_ids"] == []
    assert t2_revoke["pruned_source_revision_ids"] == []

    # Verify tenant_1's source, assertions, item, build, and knowledge_revision are completely intact
    assert (
        await repo.get_workspace_knowledge_revision(
            workspace_id=tenant_1["workspace_id"]
        )
        == ws1_rev_before
    )
    assert (
        await repo.get_source_revision(
            source_revision_id=rev_1_id,
            workspace_id=tenant_1["workspace_id"],
            user_id=tenant_1["user_id"],
        )
        is not None
    )
    t1_assertions, t1_count = await repo.list_assertions_for_source_revision(
        source_revision_id=rev_1_id,
        workspace_id=tenant_1["workspace_id"],
        user_id=tenant_1["user_id"],
    )
    assert len(t1_assertions) == 1
    assert t1_count == 1
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT lifecycle_status, deleted_at, active_knowledge_build_id FROM items WHERE id = $1;",
            mem_1["item_id"],
        )
        assert row["lifecycle_status"] == "INDEXED"
        assert row["deleted_at"] is None
        assert row["active_knowledge_build_id"] == mem_1["build"]["id"]
