"""Characterization tests for KnowledgeEvidenceRepository facade & split invariants (V1_055 Phase 1)."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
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

import wikime_db.repositories as repos_mod
import wikime_db.repositories.evidence as evidence_mod
from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import close_pool, create_pool
from wikime_db.repositories import (
    BUILD_STATE_TRANSITIONS,
    ImmutableSourceRevisionError,
    IngestRepository,
    InvalidBuildTransitionError,
    KnowledgeEvidenceRepository,
    KnowledgeGenerationsRepository,
    KnowledgeRevisionConflictError,
    UnsafeBuildRollbackError,
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for characterization tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PG characterization tests.")
    return url


async def _reset_schema(postgres_url: str) -> None:
    conn = await asyncpg.connect(postgres_url, timeout=5.0)
    try:
        rows = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public';"
        )
        for row in rows:
            await conn.execute(f'DROP TABLE IF EXISTS "{row["tablename"]}" CASCADE;')
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def db_pool() -> asyncpg.Pool:
    postgres_url = _get_test_postgres_url()
    await _reset_schema(postgres_url)
    await run_migrations(
        postgres_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    pool = await create_pool(postgres_url, min_size=2, max_size=8)
    try:
        yield pool
    finally:
        await close_pool(pool)
        await _reset_schema(postgres_url)


async def _seed_tenant(
    pool: asyncpg.Pool, *, email: str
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


async def _seed_item_and_build(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    tenant: dict[str, uuid.UUID],
    *,
    title: str = "Atlas Runbook",
    text: str = "# Architecture\n\nAtlas uses PgVector_HNSW with ef=128.",
    summary: str = "Atlas summary",
    activate: bool = True,
) -> dict[str, Any]:
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=_sha256(text),
        metadata={"original_filename": "atlas.md"},
        ingested_at=now,
    )
    ingest_repo = IngestRepository(pool)
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=text,
        source_revision_id=rev["id"],
        now=now,
    )
    async with pool.acquire() as conn, conn.transaction():
        item_id = await conn.fetchval(
            """
            INSERT INTO items (
                workspace_id, user_id, title, summary, source_kind,
                lifecycle_status, knowledge_revision, created_at, updated_at
            )
            VALUES ($1, $2, $3, $4, 'pasted_text', 'INDEXED', 1, $5, $5)
            RETURNING id;
            """,
            ws_id,
            uid,
            title,
            summary,
            now,
        )
        ver_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number, title,
                summary, extracted_text, normalized_content_hash, created_at
            )
            VALUES ($1, $2, $3, 1, $4, $5, $6, $7, $8)
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            title,
            summary,
            text,
            _sha256(text),
            now,
        )
        await conn.execute(
            "UPDATE items SET current_version_id = $1 WHERE id = $2;",
            ver_id,
            item_id,
        )
    await repo.record_memory_version_sources(
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": rev["id"]}],
        now=now,
    )
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=[
            {
                "block_index": 0,
                "block_type": "paragraph",
                "heading_path": ["Architecture"],
                "exact_text": text,
                "char_start": 0,
                "char_end": len(text),
            }
        ],
        now=now,
    )
    build = await repo.create_index_build(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=f"fp-{uuid.uuid4().hex}",
        expected_chunk_count=1,
        now=now,
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="BUILDING",
        now=now,
    )
    chunks = await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "item_id": item_id,
                "item_version_id": ver_id,
                "source_revision_id": rev["id"],
                "parent_block_id": blocks[0]["id"],
                "chunk_index": 0,
                "section_heading_path": ["Architecture"],
                "contextual_prefix": "Architecture",
                "exact_text": text,
                "token_count": 12,
                "source_spans": [{"start": 0, "end": len(text)}],
                "exact_sha256": _sha256(text),
            }
        ],
        now=now,
    )
    await repo.insert_chunk_identifiers(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        identifiers=[
            {
                "chunk_id": chunks[0]["id"],
                "exact_identifier": "PgVector_HNSW",
                "folded_identifier": "pgvector_hnsw",
                "char_start": text.index("PgVector_HNSW"),
                "char_end": text.index("PgVector_HNSW") + len("PgVector_HNSW"),
            }
        ],
        now=now,
    )
    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="VALIDATED",
        now=now,
    )
    if activate:
        await repo.activate_build(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            now=now,
        )
    return {
        "rev": rev,
        "draft": draft,
        "item_id": item_id,
        "version_id": ver_id,
        "blocks": blocks,
        "build": build,
        "chunks": chunks,
    }


def test_evidence_facade_exports_and_signature_contract() -> None:
    """Protect re-exports, dynamic getattr lookups, private aliases, and inspected signatures."""
    assert hasattr(evidence_mod, "_in_tx")
    assert hasattr(evidence_mod, "_build_relaxed_or_query_text")
    assert evidence_mod.KnowledgeRevisionConflictError is KnowledgeRevisionConflictError
    assert evidence_mod.BUILD_STATE_TRANSITIONS is BUILD_STATE_TRANSITIONS
    assert evidence_mod.ImmutableSourceRevisionError is ImmutableSourceRevisionError
    assert evidence_mod.InvalidBuildTransitionError is InvalidBuildTransitionError
    assert evidence_mod.UnsafeBuildRollbackError is UnsafeBuildRollbackError
    assert "KnowledgeEvidenceRepository" in repos_mod.__all__

    # v2_builder.py:812 inspects create_index_build parameter names via _filter_supported_kwargs.
    sig = inspect.signature(KnowledgeEvidenceRepository.create_index_build)
    assert list(sig.parameters.keys()) == [
        "self",
        "item_id",
        "item_version_id",
        "workspace_id",
        "user_id",
        "manifest_fingerprint",
        "manifest_json",
        "expected_summary_count",
        "expected_chunk_count",
        "expected_identifier_count",
        "embedding_fingerprint",
        "generation_label",
        "now",
        "conn",
    ]
    assert all(
        p.kind is inspect.Parameter.KEYWORD_ONLY
        for name, p in sig.parameters.items()
        if name != "self"
    )
    # v2_pipeline.py:581 reads getattr(evidence_repo, "_pool", None).
    repo = KnowledgeEvidenceRepository(None)
    assert hasattr(repo, "_pool")
    assert repo._pool is None


@pytest.mark.asyncio
async def test_caller_supplied_conn_rolls_back_atomically_on_outer_abort(
    db_pool: asyncpg.Pool,
) -> None:
    """Nested in_tx must never commit prematurely when caller supplies conn= and rolls back."""
    tenant = await _seed_tenant(db_pool, email="tx-rollback@wikime.dev")
    repo = KnowledgeEvidenceRepository(db_pool)
    text = "Rollback test payload."

    class _AbortSentinel(RuntimeError):
        pass

    rev_id: uuid.UUID | None = None
    with pytest.raises(_AbortSentinel):
        async with db_pool.acquire() as conn, conn.transaction():
            rev = await repo.create_source_revision(
                workspace_id=tenant["workspace_id"],
                user_id=tenant["user_id"],
                source_kind="pasted_text",
                exact_text=text,
                exact_sha256=_sha256(text),
                conn=conn,
            )
            rev_id = rev["id"]
            await repo.insert_blocks(
                source_revision_id=rev_id,
                workspace_id=tenant["workspace_id"],
                user_id=tenant["user_id"],
                blocks=[
                    {
                        "block_index": 0,
                        "block_type": "paragraph",
                        "heading_path": ["Root"],
                        "exact_text": text,
                        "char_start": 0,
                        "char_end": len(text),
                    }
                ],
                conn=conn,
            )
            raise _AbortSentinel("force outer rollback")

    assert rev_id is not None
    persisted = await repo.get_source_revision(
        source_revision_id=rev_id,
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    assert persisted is None


@pytest.mark.asyncio
async def test_untested_read_helpers_and_generation_scoped_tenant_isolation(
    db_pool: asyncpg.Pool,
) -> None:
    """Directly test previously uncovered helpers and verify generation-scoped cross-tenant rejection."""
    tenant_a = await _seed_tenant(db_pool, email="tenant-a@wikime.dev")
    tenant_b = await _seed_tenant(db_pool, email="tenant-b@wikime.dev")
    repo = KnowledgeEvidenceRepository(db_pool)
    gen_repo = KnowledgeGenerationsRepository(db_pool)

    seeded_a = await _seed_item_and_build(db_pool, repo, tenant_a)
    summary = await repo.get_item_version_summary(
        item_version_id=seeded_a["version_id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
    )
    assert summary == "Atlas summary"

    headings = await repo.list_active_section_headings(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
    )
    assert len(headings) == 1
    assert headings[0]["section_heading_path"] == ["Architecture"]

    section_bundle = await repo.fetch_section_blocks_and_chunks(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        build_id=seeded_a["build"]["id"],
        source_revision_id=seeded_a["rev"]["id"],
        heading_path_prefix=["Architecture"],
    )
    assert len(section_bundle["chunks"]) == 1
    assert len(section_bundle["blocks"]) == 1

    rev_text = await repo.fetch_active_source_revision_text(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_revision_id=seeded_a["rev"]["id"],
    )
    assert rev_text is not None
    assert "PgVector_HNSW" in rev_text["exact_text"]

    # Register generation manifest for Tenant A and verify Tenant B cannot read even with A's generation_id.
    gen_a = await gen_repo.create_or_get_generation(
        generation_label="gen-v1055-a",
        collection_name="wikime_test_gen_a",
        embedding_provider="nvidia",
        embedding_model="bge-m3",
        embedding_fingerprint="fp-gen-a",
        embedding_dimension=1024,
    )
    await gen_repo.record_generation_build(
        generation_id=gen_a["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        item_id=seeded_a["item_id"],
        item_version_id=seeded_a["version_id"],
        source_revision_id=seeded_a["rev"]["id"],
        build_id=seeded_a["build"]["id"],
        is_active=True,
    )

    assert (
        await repo.search_active_chunks_fts(
            workspace_id=tenant_b["workspace_id"],
            user_id=tenant_b["user_id"],
            query_text="PgVector_HNSW",
            generation_id=gen_a["id"],
        )
        == []
    )
    assert (
        await repo.search_exact_identifiers(
            workspace_id=tenant_b["workspace_id"],
            user_id=tenant_b["user_id"],
            terms=["PgVector_HNSW"],
            generation_id=gen_a["id"],
        )
        == []
    )
    assert (
        await repo.fetch_chunks_by_ids(
            workspace_id=tenant_b["workspace_id"],
            user_id=tenant_b["user_id"],
            chunk_ids=[seeded_a["chunks"][0]["id"]],
            generation_id=gen_a["id"],
        )
        == []
    )
    recheck_b = await repo.recheck_evidence_revisions(
        workspace_id=tenant_b["workspace_id"],
        user_id=tenant_b["user_id"],
        evidence_refs=[
            {
                "item_id": str(seeded_a["item_id"]),
                "item_version_id": str(seeded_a["version_id"]),
                "build_id": str(seeded_a["build"]["id"]),
                "source_revision_id": str(seeded_a["rev"]["id"]),
                "chunk_id": str(seeded_a["chunks"][0]["id"]),
            }
        ],
        generation_id=gen_a["id"],
    )
    assert recheck_b["valid"] is False


@pytest.mark.asyncio
async def test_concurrent_atomic_activation_allows_exactly_one_winner(
    db_pool: asyncpg.Pool,
) -> None:
    """Two concurrent atomic activations expecting the same knowledge_revision produce 1 success and 1 conflict."""
    tenant = await _seed_tenant(db_pool, email="race-activate@wikime.dev")
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    seeded_1 = await _seed_item_and_build(db_pool, repo, tenant, title="Race A", activate=False)
    seeded_2 = await _seed_item_and_build(db_pool, repo, tenant, title="Race B", activate=False)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE ingest_drafts SET status = 'AWAITING_REVIEW', review_revision = 1 WHERE id = ANY($1::uuid[]);",
            [seeded_1["draft"]["id"], seeded_2["draft"]["id"]],
        )
    expected_kr = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)

    async def _attempt(s: dict[str, Any]) -> Any:
        return await repo.atomic_activate_version_and_build(
            ingest_id=s["draft"]["id"],
            build_id=s["build"]["id"],
            item_id=s["item_id"],
            item_version_id=s["version_id"],
            workspace_id=ws_id,
            user_id=uid,
            source_revision_id=s["rev"]["id"],
            expected_review_revision=1,
            expected_knowledge_revision=expected_kr,
            expected_prior_version_id=s["version_id"],
            now=now,
        )

    outcomes = await asyncio.gather(_attempt(seeded_1), _attempt(seeded_2), return_exceptions=True)
    successes = [o for o in outcomes if not isinstance(o, BaseException)]
    conflicts = [o for o in outcomes if isinstance(o, KnowledgeRevisionConflictError)]
    assert len(successes) == 1, f"Unexpected outcomes: {outcomes}"
    assert len(conflicts) == 1, f"Unexpected outcomes: {outcomes}"
    assert (await repo.get_workspace_knowledge_revision(workspace_id=ws_id)) == expected_kr + 1
    assert (await ingest_repo.get_draft(ingest_id=seeded_1["draft"]["id"], workspace_id=ws_id, user_id=uid)) is not None


@pytest.mark.asyncio
async def test_concurrent_generation_route_switch_cas_allows_exactly_one_winner(
    db_pool: asyncpg.Pool,
) -> None:
    """Concurrent CAS generation switches with the same expected_route_version permit exactly one winner."""
    tenant = await _seed_tenant(db_pool, email="race-route@wikime.dev")
    gen_repo = KnowledgeGenerationsRepository(db_pool)
    ws_id = tenant["workspace_id"]

    g0 = await gen_repo.create_or_get_generation(
        generation_label="g0",
        collection_name="c0",
        embedding_provider="nvidia",
        embedding_model="m",
        embedding_fingerprint="fp0",
        embedding_dimension=1024,
    )
    g1 = await gen_repo.create_or_get_generation(
        generation_label="g1",
        collection_name="c1",
        embedding_provider="nvidia",
        embedding_model="m",
        embedding_fingerprint="fp1",
        embedding_dimension=1024,
    )
    g2 = await gen_repo.create_or_get_generation(
        generation_label="g2",
        collection_name="c2",
        embedding_provider="nvidia",
        embedding_model="m",
        embedding_fingerprint="fp2",
        embedding_dimension=1024,
    )
    await gen_repo.mark_generation_validated(
        generation_id=g1["id"], parity_report={"status": "PASSED"}
    )
    await gen_repo.mark_generation_validated(
        generation_id=g2["id"], parity_report={"status": "PASSED"}
    )
    snap = await gen_repo.initialize_workspace_route(
        workspace_id=ws_id, active_generation_id=g0["id"]
    )

    outcomes = await asyncio.gather(
        gen_repo.switch_workspace_route(
            workspace_id=ws_id, expected_route_version=snap.route_version, target_generation_id=g1["id"]
        ),
        gen_repo.switch_workspace_route(
            workspace_id=ws_id, expected_route_version=snap.route_version, target_generation_id=g2["id"]
        ),
        return_exceptions=True,
    )
    successes = [o for o in outcomes if not isinstance(o, BaseException)]
    failures = [o for o in outcomes if isinstance(o, BaseException)]
    assert len(successes) == 1, f"Unexpected outcomes: {outcomes}"
    assert len(failures) == 1, f"Unexpected outcomes: {outcomes}"
