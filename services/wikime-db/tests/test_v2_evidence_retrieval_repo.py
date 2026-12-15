"""PostgreSQL 18 integration tests for Stage 8.1 v2 scoped retrieval repository methods."""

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
    email: str = "retrieval@wikime.dev",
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
            VALUES ($1, 'Retrieval Tester', CURRENT_TIMESTAMP)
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
    assertion_specs: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
    ingest_id: uuid.UUID | None = None,
    ingested_at: datetime | None = None,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=ingest_id,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
        metadata=metadata or {},
        ingested_at=ingested_at,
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
            verification_status=spec.get("verification_status", "SUPPORTED"),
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


async def _publish_memory_with_chunks(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    source: dict[str, Any],
    chunk_specs: list[dict[str, Any]],
    identifier_specs_by_chunk_index: dict[int, list[dict[str, Any]]] | None = None,
    existing_item_id: uuid.UUID | None = None,
    version_number: int = 1,
    expected_prior_version_id: uuid.UUID | None = None,
    expected_prior_build_id: uuid.UUID | None = None,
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
        if existing_item_id is None:
            item_id = await conn.fetchval(
                """
                INSERT INTO items (
                    user_id, org_id, workspace_id, canonical_url, title, summary,
                    status, source_kind, lifecycle_status
                )
                VALUES ($1, $2, $3, $4, $5, 'Summary', 'pending', 'pasted_text', 'INDEXING')
                RETURNING id;
                """,
                uid,
                oid,
                ws_id,
                canonical_url,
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
            "section_heading_path": spec.get("section_heading_path", []),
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

    inserted_identifiers: list[dict[str, Any]] = []
    if identifier_specs_by_chunk_index:
        chunk_by_idx = {c["chunk_index"]: c for c in inserted_chunks}
        id_entries: list[dict[str, Any]] = []
        for c_idx, entries in identifier_specs_by_chunk_index.items():
            target_chunk = chunk_by_idx[c_idx]
            for entry in entries:
                id_entries.append(
                    {
                        "chunk_id": target_chunk["id"],
                        "source_revision_id": target_chunk["source_revision_id"],
                        "exact_identifier": entry["exact_identifier"],
                        "folded_identifier": entry.get("folded_identifier")
                        or entry["exact_identifier"].casefold(),
                        "char_start": entry.get("char_start", 0),
                        "char_end": entry.get("char_end", len(entry["exact_identifier"])),
                    }
                )
        if id_entries:
            inserted_identifiers = await repo.insert_chunk_identifiers(
                build_id=build["id"],
                workspace_id=ws_id,
                user_id=uid,
                identifiers=id_entries,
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
        {"assertion_id": a["id"], "inclusion_status": "INCLUDED"}
        for a in source["assertions"]
    ]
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
            "draft": draft,
            "chunks": inserted_chunks,
            "identifiers": inserted_identifiers,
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
        expected_prior_version_id=expected_prior_version_id,
        expected_prior_build_id=expected_prior_build_id,
        assertion_decisions=decisions,
        title=title,
        now=now,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build": activated["build"],
        "draft": draft,
        "chunks": inserted_chunks,
        "identifiers": inserted_identifiers,
        "assertions": source["assertions"],
        "activation": activated,
    }


@pytest.mark.asyncio
async def test_search_active_chunks_fts_multilingual_filler_and_scoping(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify dual simple+english FTS handles filler, Hinglish, ranking, and strict tenant/build guards."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="fts_a@wikime.dev", org_name="OrgA")
    tenant_b = await _seed_tenant(db_pool, email="fts_b@wikime.dev", org_name="OrgB")

    # 1. Exact/full match vs partial match with conversational filler
    src_exact = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Blue-green deployment strategy keeps zero downtime during release.",
        assertion_specs=[{"assertion_text": "Deployment strategy uses blue-green."}],
        metadata={"original_filename": "deploy-guide.md"},
    )
    pub_exact = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Deployment Guide",
        source=src_exact,
        canonical_url="https://docs.example.com/deploy",
        chunk_specs=[
            {
                "chunk_index": 0,
                "exact_text": "Blue-green deployment strategy keeps zero downtime during release.",
            }
        ],
    )

    src_partial = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Rolling deployment updates nodes one by one.",
        assertion_specs=[{"assertion_text": "Rolling deployment updates nodes."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Rolling Notes",
        source=src_partial,
        chunk_specs=[
            {
                "chunk_index": 0,
                "exact_text": "Rolling deployment updates nodes one by one.",
            }
        ],
    )

    # 2. Hinglish / mixed-language document (unstemmed simple tokens)
    src_hinglish = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Mera nightly backup script raat ko 2 baje chalega.",
        assertion_specs=[{"assertion_text": "Nightly backup runs at 2 AM."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Backup Hinglish Note",
        source=src_hinglish,
        chunk_specs=[
            {
                "chunk_index": 0,
                "exact_text": "Mera nightly backup script raat ko 2 baje chalega.",
            }
        ],
    )

    # 3. English stemmed match ("running databases" -> "ran a database cluster")
    src_stemmed = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Yesterday ops ran a database cluster benchmark.",
        assertion_specs=[{"assertion_text": "Ops ran a database cluster benchmark."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="DB Benchmark",
        source=src_stemmed,
        chunk_specs=[
            {
                "chunk_index": 0,
                "exact_text": "Yesterday ops ran a database cluster benchmark.",
            }
        ],
    )

    # 4. Inactive (VALIDATED only) build — MUST NOT appear
    src_inactive = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Unactivated deployment strategy draft only.",
        assertion_specs=[{"assertion_text": "Unactivated deployment strategy."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Unactivated Draft",
        source=src_inactive,
        chunk_specs=[
            {"chunk_index": 0, "exact_text": "Unactivated deployment strategy draft only."}
        ],
        activate=False,
    )

    # 5. Superseded v1 build — MUST NOT appear once v2 is active
    src_superseded_v1 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Legacy canary deployment strategy v1.",
        assertion_specs=[{"assertion_text": "Legacy canary deployment strategy."}],
    )
    pub_v1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Versioned Strategy",
        source=src_superseded_v1,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Legacy canary deployment strategy v1."}],
    )
    src_v2 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Updated immutable rollout architecture v2.",
        assertion_specs=[{"assertion_text": "Updated immutable rollout architecture."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Versioned Strategy",
        source=src_v2,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Updated immutable rollout architecture v2."}],
        existing_item_id=pub_v1["item_id"],
        version_number=2,
        expected_prior_version_id=pub_v1["version_id"],
        expected_prior_build_id=pub_v1["build"]["id"],
    )

    # 6. Soft-deleted item — MUST NOT appear
    src_deleted_item = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Deleted item deployment strategy secret.",
        assertion_specs=[{"assertion_text": "Deleted item deployment strategy."}],
    )
    pub_deleted = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Deleted Memory",
        source=src_deleted_item,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Deleted item deployment strategy secret."}],
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP, lifecycle_status = 'DELETED' WHERE id = $1;",
            pub_deleted["item_id"],
        )

    # 7. Cross-tenant item with matching text — MUST NOT leak to tenant_a
    src_tenant_b = await _create_source_with_assertions(
        repo,
        tenant=tenant_b,
        text="Tenant B blue-green deployment strategy confidential.",
        assertion_specs=[{"assertion_text": "Tenant B deployment strategy."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Tenant B Secret",
        source=src_tenant_b,
        chunk_specs=[
            {
                "chunk_index": 0,
                "exact_text": "Tenant B blue-green deployment strategy confidential.",
            }
        ],
    )

    # Conversational filler query with websearch punctuation
    filler_hits = await repo.search_active_chunks_fts(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        query_text='tell me please what is the "blue-green" deployment strategy? -nothing',
        limit=40,
    )
    returned_titles = [h["item_title"] for h in filler_hits]
    assert "Deployment Guide" in returned_titles
    assert "Rolling Notes" in returned_titles
    assert returned_titles.index("Deployment Guide") < returned_titles.index("Rolling Notes")
    assert "Unactivated Draft" not in returned_titles
    assert "Versioned Strategy" not in returned_titles  # v1 superseded, v2 has no matching terms
    assert "Deleted Memory" not in returned_titles
    assert "Tenant B Secret" not in returned_titles

    top_hit = filler_hits[0]
    assert top_hit["id"] == pub_exact["chunks"][0]["id"]
    assert top_hit["source_filename"] == "deploy-guide.md"
    assert top_hit["source_kind"] == "pasted_text"
    assert top_hit["source_url"] == "https://docs.example.com/deploy"
    assert isinstance(top_hit["fts_score"], float)
    assert top_hit["fts_score"] > 0.0

    # Hinglish query with filler
    hinglish_hits = await repo.search_active_chunks_fts(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        query_text="batao mera backup kab chalega",
    )
    assert any(h["item_title"] == "Backup Hinglish Note" for h in hinglish_hits)

    # English stemmed query
    stemmed_hits = await repo.search_active_chunks_fts(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        query_text="running databases",
    )
    assert any(h["item_title"] == "DB Benchmark" for h in stemmed_hits)

    # Limit and empty-input guard
    limited_hits = await repo.search_active_chunks_fts(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        query_text="deployment strategy",
        limit=1,
    )
    assert len(limited_hits) == 1
    assert (
        await repo.search_active_chunks_fts(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            query_text="   ---   ",
        )
        == []
    )


@pytest.mark.asyncio
async def test_search_exact_identifiers_case_preference_and_scoping(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify exact identifier matches outrank folded matches under active-build/tenant guards."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="ident_a@wikime.dev", org_name="IdentOrgA")
    tenant_b = await _seed_tenant(db_pool, email="ident_b@wikime.dev", org_name="IdentOrgB")

    # Doc with lowercase identifiers (err_404, getuserid)
    src_folded = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Handler err_404 calls getuserid helper.",
        assertion_specs=[{"assertion_text": "err_404 calls getuserid."}],
    )
    pub_folded = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Lowercase Identifiers",
        source=src_folded,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Handler err_404 calls getuserid helper."}],
        identifier_specs_by_chunk_index={
            0: [
                {"exact_identifier": "err_404", "char_start": 8, "char_end": 15},
                {"exact_identifier": "getuserid", "char_start": 22, "char_end": 31},
            ]
        },
    )

    # Doc with exact-case identifiers (ERR_404, getUserId)
    src_exact = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Error ERR_404 thrown inside getUserId service.",
        assertion_specs=[{"assertion_text": "ERR_404 thrown inside getUserId."}],
    )
    pub_exact = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Exact Identifiers",
        source=src_exact,
        chunk_specs=[
            {"chunk_index": 0, "exact_text": "Error ERR_404 thrown inside getUserId service."}
        ],
        identifier_specs_by_chunk_index={
            0: [
                {"exact_identifier": "ERR_404", "char_start": 6, "char_end": 13},
                {"exact_identifier": "getUserId", "char_start": 28, "char_end": 37},
            ]
        },
    )

    # Inactive build with ERR_404 — MUST NOT appear
    src_inactive = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Draft ERR_404 handler.",
        assertion_specs=[{"assertion_text": "Draft ERR_404."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Inactive Identifier Doc",
        source=src_inactive,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Draft ERR_404 handler."}],
        identifier_specs_by_chunk_index={
            0: [{"exact_identifier": "ERR_404", "char_start": 6, "char_end": 13}]
        },
        activate=False,
    )

    # Foreign tenant with ERR_404 — MUST NOT leak
    src_foreign = await _create_source_with_assertions(
        repo,
        tenant=tenant_b,
        text="Foreign ERR_404 handler.",
        assertion_specs=[{"assertion_text": "Foreign ERR_404."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Foreign Identifier Doc",
        source=src_foreign,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Foreign ERR_404 handler."}],
        identifier_specs_by_chunk_index={
            0: [{"exact_identifier": "ERR_404", "char_start": 8, "char_end": 15}]
        },
    )

    hits = await repo.search_exact_identifiers(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        terms=["", "   ", "ERR_404", "getUserId"],
        limit=20,
    )
    assert len(hits) == 2
    assert hits[0]["id"] == pub_exact["chunks"][0]["id"]
    assert hits[0]["exact_match_count"] == 2
    assert hits[0]["folded_match_count"] == 2
    assert hits[0]["matched_identifiers"] == ["ERR_404", "getUserId"]

    assert hits[1]["id"] == pub_folded["chunks"][0]["id"]
    assert hits[1]["exact_match_count"] == 0
    assert hits[1]["folded_match_count"] == 2
    assert hits[1]["matched_identifiers"] == ["err_404", "getuserid"]

    # Reverse case search prefers lowercase exact match first
    reverse_hits = await repo.search_exact_identifiers(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        terms=["err_404"],
    )
    assert [h["id"] for h in reverse_hits] == [
        pub_folded["chunks"][0]["id"],
        pub_exact["chunks"][0]["id"],
    ]
    assert reverse_hits[0]["exact_match_count"] == 1
    assert reverse_hits[1]["exact_match_count"] == 0

    assert (
        await repo.search_exact_identifiers(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            terms=["", "   "],
        )
        == []
    )


@pytest.mark.asyncio
async def test_search_child_chunks_for_versions_retrieves_final_section_up_to_limit(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify summary-nominated child lookup fetches late-document evidence (chunk >= 10) up to 8/doc."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="child_a@wikime.dev", org_name="ChildOrgA")
    tenant_b = await _seed_tenant(db_pool, email="child_b@wikime.dev", org_name="ChildOrgB")

    # Document 1: 12 chunks; chunk 0 has generic overview, chunk 11 has target fact
    doc1_chunks = [
        {
            "chunk_index": idx,
            "section_heading_path": ["Overview"] if idx == 0 else [f"Section {idx}"],
            "exact_text": (
                "General introduction and table of contents."
                if idx == 0
                else (
                    "Appendix: Raft quorum timeout is strictly 47 seconds under failover."
                    if idx == 11
                    else f"Routine operational paragraph number {idx} covering normal status."
                )
            ),
        }
        for idx in range(12)
    ]
    src1 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Full architecture manual with 12 sections.",
        assertion_specs=[{"assertion_text": "Raft quorum timeout is 47 seconds."}],
    )
    pub1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Architecture Manual",
        source=src1,
        chunk_specs=doc1_chunks,
    )

    # Document 2: 10 chunks; chunk 10 (index 9) has secondary mention
    doc2_chunks = [
        {
            "chunk_index": idx,
            "exact_text": (
                "Secondary timeout reference for failover."
                if idx == 9
                else f"Unrelated changelog entry {idx}."
            ),
        }
        for idx in range(10)
    ]
    src2 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Release notes.",
        assertion_specs=[{"assertion_text": "Secondary timeout reference."}],
    )
    pub2 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Release Notes",
        source=src2,
        chunk_specs=doc2_chunks,
    )

    # Document 3 (foreign tenant) — must never be returned even if version_id passed
    src_foreign = await _create_source_with_assertions(
        repo,
        tenant=tenant_b,
        text="Foreign quorum timeout 99 seconds.",
        assertion_specs=[{"assertion_text": "Foreign timeout."}],
    )
    pub_foreign = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Foreign Manual",
        source=src_foreign,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Foreign quorum timeout 99 seconds."}],
    )

    child_hits = await repo.search_child_chunks_for_versions(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        item_version_ids=[pub1["version_id"], pub2["version_id"], pub_foreign["version_id"]],
        query_text="what is the raft quorum timeout",
        per_document_limit=8,
    )

    doc1_results = [h for h in child_hits if h["item_id"] == pub1["item_id"]]
    doc2_results = [h for h in child_hits if h["item_id"] == pub2["item_id"]]
    foreign_results = [h for h in child_hits if h["item_id"] == pub_foreign["item_id"]]

    assert len(doc1_results) == 8
    assert len(doc2_results) == 8
    assert foreign_results == []

    # Chunk 11 (final section) must be the top hit for doc1, NOT chunk 0!
    assert doc1_results[0]["chunk_index"] == 11
    assert doc1_results[0]["child_lexical_score"] > 0.0
    assert "47 seconds" in doc1_results[0]["exact_text"]
    assert 0 in [r["chunk_index"] for r in doc1_results]  # tie-broken sequentially after match
    # Chunks 8, 9, 10 are cut off after 8 per doc because 11 ranks first followed by 0..6
    assert len({r["id"] for r in doc1_results}) == 8

    # Optional build_ids scoping + empty query_text fallback
    build_only_hits = await repo.search_child_chunks_for_versions(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        item_version_ids=(),
        build_ids=[pub1["build"]["id"]],
        query_text="",
        per_document_limit=3,
    )
    assert [h["chunk_index"] for h in build_only_hits] == [0, 1, 2]
    assert all(h["child_lexical_score"] == 0.0 for h in build_only_hits)

    assert (
        await repo.search_child_chunks_for_versions(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            item_version_ids=(),
            build_ids=(),
        )
        == []
    )


@pytest.mark.asyncio
async def test_verify_v2_chunks_accepts_active_and_rejects_stale_deleted_foreign(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify PG verification gate accepts only active current-version non-deleted same-tenant chunks."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="verify_a@wikime.dev", org_name="VerifyOrgA")
    tenant_b = await _seed_tenant(db_pool, email="verify_b@wikime.dev", org_name="VerifyOrgB")

    # Item 1: v1 superseded by v2 (active)
    src_v1 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Old v1 text.",
        assertion_specs=[{"assertion_text": "Old v1 claim."}],
    )
    pub_v1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item One",
        source=src_v1,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Old v1 text."}],
    )
    src_v2 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Active v2 text.",
        assertion_specs=[{"assertion_text": "Active v2 claim."}],
        metadata={"original_filename": "v2.md", "canonical_url": "https://example.com/v2"},
    )
    pub_v2 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item One",
        source=src_v2,
        chunk_specs=[
            {"chunk_index": 0, "exact_text": "Active v2 chunk 0."},
            {"chunk_index": 1, "exact_text": "Active v2 chunk 1."},
        ],
        existing_item_id=pub_v1["item_id"],
        version_number=2,
        expected_prior_version_id=pub_v1["version_id"],
        expected_prior_build_id=pub_v1["build"]["id"],
    )

    # Item 2: VALIDATED unactivated build
    src_unactivated = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Unactivated chunk.",
        assertion_specs=[{"assertion_text": "Unactivated claim."}],
    )
    pub_unactivated = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Unactivated",
        source=src_unactivated,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Unactivated chunk."}],
        activate=False,
    )

    # Item 3: Soft-deleted source revision
    src_del_rev = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Deleted source text.",
        assertion_specs=[{"assertion_text": "Deleted source claim."}],
    )
    pub_del_rev = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Deleted Source",
        source=src_del_rev,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Deleted source text."}],
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE knowledge_source_revisions SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            src_del_rev["source_revision"]["id"],
        )

    # Item 4: Foreign tenant
    src_foreign = await _create_source_with_assertions(
        repo,
        tenant=tenant_b,
        text="Foreign tenant chunk.",
        assertion_specs=[{"assertion_text": "Foreign claim."}],
    )
    pub_foreign = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Foreign Item",
        source=src_foreign,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Foreign tenant chunk."}],
    )

    active_chunk_0 = pub_v2["chunks"][0]
    active_chunk_1 = pub_v2["chunks"][1]
    stale_v1_chunk = pub_v1["chunks"][0]
    unactivated_chunk = pub_unactivated["chunks"][0]
    deleted_src_chunk = pub_del_rev["chunks"][0]
    foreign_chunk = pub_foreign["chunks"][0]

    # Pass active_chunk_0 via BOTH chunk_ids and chunk_keys to test deduplication
    verified = await repo.verify_v2_chunks(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        chunk_ids=[
            active_chunk_0["id"],
            stale_v1_chunk["id"],
            unactivated_chunk["id"],
            deleted_src_chunk["id"],
            foreign_chunk["id"],
        ],
        chunk_keys=[
            (active_chunk_0["build_id"], active_chunk_0["source_revision_id"], 0),
            (active_chunk_1["build_id"], active_chunk_1["source_revision_id"], 1),
            (stale_v1_chunk["build_id"], stale_v1_chunk["source_revision_id"], 0),
            (foreign_chunk["build_id"], foreign_chunk["source_revision_id"], 0),
        ],
    )

    assert [c["id"] for c in verified] == [active_chunk_0["id"], active_chunk_1["id"]]
    assert verified[0]["version_number"] == 2
    assert verified[0]["item_title"] == "Item One"
    assert verified[0]["source_filename"] == "v2.md"
    assert verified[0]["source_kind"] == "pasted_text"
    assert verified[0]["source_url"] == "https://example.com/v2"

    assert (
        await repo.verify_v2_chunks(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
        )
        == []
    )


@pytest.mark.asyncio
async def test_search_historical_assertions_returns_superseded_and_excludes_deleted(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify explicit historical route returns SUPERSEDED/ACTIVE assertions while excluding deleted sources/items."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="hist_a@wikime.dev", org_name="HistOrgA")
    tenant_b = await _seed_tenant(db_pool, email="hist_b@wikime.dev", org_name="HistOrgB")

    t1 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    # 1. Version 1 -> superseded by Version 2 via replace_single_assertion
    src_v1 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Gateway ERR_404 legacy port was 8080.",
        assertion_specs=[
            {
                "assertion_text": "Gateway ERR_404 legacy port was 8080.",
                "subject": "Gateway ERR_404",
                "relation": "port",
                "value": "8080",
            }
        ],
        metadata={"original_filename": "gateway-v1.md"},
        ingested_at=t1,
    )
    pub_v1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Gateway Config",
        source=src_v1,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Gateway ERR_404 legacy port was 8080."}],
        now=t1,
    )
    old_assertion = src_v1["assertions"][0]

    src_v2 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Gateway ERR_404 current port is 9443.",
        assertion_specs=[
            {
                "assertion_text": "Gateway ERR_404 current port is 9443.",
                "subject": "Gateway ERR_404",
                "relation": "port",
                "value": "9443",
            }
        ],
        metadata={"original_filename": "gateway-v2.md"},
        ingested_at=t2,
    )
    # Create v2 item_version + build, supersede old_assertion into v2
    ws_id = tenant_a["workspace_id"]
    uid = tenant_a["user_id"]
    draft_v2 = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=src_v2["source_revision"]["exact_text"],
        source_revision_id=src_v2["source_revision"]["id"],
    )
    async with db_pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = 'Gateway Config',
                analyzed_source_revision_id = $2
            WHERE id = $1;
            """,
            draft_v2["id"],
            src_v2["source_revision"]["id"],
        )
        v2_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, 2, 'Gateway Config', 'Summary', $4, 'INDEXING')
            RETURNING id;
            """,
            pub_v1["item_id"],
            ws_id,
            uid,
            src_v2["source_revision"]["exact_text"],
        )
    await repo.record_memory_version_sources(
        item_version_id=v2_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {"source_revision_id": src_v1["source_revision"]["id"], "source_role": "primary"},
            {"source_revision_id": src_v2["source_revision"]["id"], "source_role": "correction"},
        ],
    )
    new_assertion = src_v2["assertions"][0]
    await repo.replace_single_assertion(
        previous_item_version_id=pub_v1["version_id"],
        new_item_version_id=v2_id,
        replaced_assertion_id=old_assertion["id"],
        replacement_assertion_id=new_assertion["id"],
        workspace_id=ws_id,
        user_id=uid,
        decision_at=t2,
        now=t2,
    )
    build_v2 = await repo.create_index_build(
        item_id=pub_v1["item_id"],
        item_version_id=v2_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(b"gateway-v2").hexdigest(),
        expected_chunk_count=1,
    )
    await repo.insert_build_chunks(
        build_id=build_v2["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": src_v2["source_revision"]["id"],
                "chunk_index": 0,
                "exact_text": src_v2["source_revision"]["exact_text"],
            }
        ],
    )
    await repo.transition_build_state(
        build_id=build_v2["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    await repo.transition_build_state(
        build_id=build_v2["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )
    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    await repo.atomic_activate_version_and_build(
        ingest_id=draft_v2["id"],
        build_id=build_v2["id"],
        item_id=pub_v1["item_id"],
        item_version_id=v2_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=src_v2["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        expected_prior_version_id=pub_v1["version_id"],
        expected_prior_build_id=pub_v1["build"]["id"],
        assertion_decisions=[
            {
                "assertion_id": old_assertion["id"],
                "inclusion_status": "SUPERSEDED",
                "superseded_by_assertion_id": new_assertion["id"],
                "decision_at": t2,
            },
            {
                "assertion_id": new_assertion["id"],
                "inclusion_status": "INCLUDED",
                "decision_at": t2,
            },
        ],
        title="Gateway Config",
        now=t2,
    )

    # 2. Assertion on a deleted source revision — MUST NOT appear
    src_deleted_rev = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Deleted source Gateway ERR_404 port 7777.",
        assertion_specs=[{"assertion_text": "Deleted source Gateway ERR_404 port 7777."}],
    )
    await repo.mark_source_revision_deleted(
        source_revision_id=src_deleted_rev["source_revision"]["id"],
        workspace_id=ws_id,
        user_id=uid,
    )

    # 3. Assertion on a deleted item — MUST NOT appear
    src_deleted_item = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Deleted item Gateway ERR_404 port 6666.",
        assertion_specs=[{"assertion_text": "Deleted item Gateway ERR_404 port 6666."}],
    )
    pub_deleted_item = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Deleted Gateway Item",
        source=src_deleted_item,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Deleted item Gateway ERR_404 port 6666."}],
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP, lifecycle_status = 'DELETED' WHERE id = $1;",
            pub_deleted_item["item_id"],
        )

    # 4. Assertion whose underscore would only match unescaped ILIKE '_' wildcard — MUST NOT match ERR_404
    src_nonmatch = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Unrelated ERRX404 listener 5555.",
        assertion_specs=[{"assertion_text": "Unrelated ERRX404 listener 5555."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Wildcard Trap",
        source=src_nonmatch,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Unrelated ERRX404 listener 5555."}],
    )

    # 5. Foreign tenant assertion — MUST NOT leak
    src_foreign = await _create_source_with_assertions(
        repo,
        tenant=tenant_b,
        text="Foreign Gateway ERR_404 port 1234.",
        assertion_specs=[{"assertion_text": "Foreign Gateway ERR_404 port 1234."}],
    )
    await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Foreign Gateway",
        source=src_foreign,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Foreign Gateway ERR_404 port 1234."}],
    )

    hist_hits = await repo.search_historical_assertions(
        workspace_id=ws_id,
        user_id=uid,
        query_text="what was the previous Gateway port",
        terms=["ERR_404"],
        limit=20,
    )

    returned_ids = {h["assertion_id"] for h in hist_hits}
    assert old_assertion["id"] in returned_ids
    assert new_assertion["id"] in returned_ids
    assert src_deleted_rev["assertions"][0]["id"] not in returned_ids
    assert src_deleted_item["assertions"][0]["id"] not in returned_ids
    assert src_nonmatch["assertions"][0]["id"] not in returned_ids
    assert src_foreign["assertions"][0]["id"] not in returned_ids

    by_id = {h["assertion_id"]: h for h in hist_hits}
    sup = by_id[old_assertion["id"]]
    assert sup["is_historical"] is True
    assert sup["assertion_status"] == "SUPERSEDED"
    assert sup["assertion_type"] == "fact"
    assert sup["subject"] == "Gateway ERR_404"
    assert sup["predicate"] == "port"
    assert sup["object_text"] == "8080"
    assert sup["superseded_by_assertion_id"] == new_assertion["id"]
    assert sup["effective_from"] is not None
    assert sup["effective_to"] == t2
    assert sup["created_at"] is not None
    assert sup["updated_at"] == t2
    assert sup["item_id"] == pub_v1["item_id"]
    assert sup["item_title"] == "Gateway Config"
    assert sup["version_number"] == 2
    assert sup["source_filename"] == "gateway-v1.md"
    assert isinstance(sup["historical_score"], float)
    assert sup["historical_score"] > 0.0

    act = by_id[new_assertion["id"]]
    assert act["is_historical"] is True
    assert act["assertion_status"] == "ACTIVE"
    assert act["effective_to"] is None

    # Literal ILIKE term-only query with ERR_404 must NOT match ERRX404
    term_only_hits = await repo.search_historical_assertions(
        workspace_id=ws_id,
        user_id=uid,
        query_text="",
        terms=["ERR_404"],
    )
    assert {h["assertion_id"] for h in term_only_hits} == {
        old_assertion["id"],
        new_assertion["id"],
    }
