"""Unit and PostgreSQL integration tests for V1_044 A2 embedding generations & build lookup helpers."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from pydantic import ValidationError

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import (
    EmbeddingFingerprint,
    close_pool,
    compute_exact_source_sha256,
    create_pool,
)
from wikime_db.repositories import (
    IngestRepository,
    InvalidBuildTransitionError,
    KnowledgeEvidenceRepository,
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
            pytest.fail("POSTGRES_URL must be set in CI for embedding generation tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL embedding generation tests.")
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
    email: str = "embed@wikime.dev",
    org_name: str = "EmbedOrg",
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
            VALUES ($1, 'Embed Tester', CURRENT_TIMESTAMP)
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


async def _seed_item_and_version(
    pool: asyncpg.Pool,
    evidence_repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    text: str,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]

    rev = await evidence_repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
    )
    blocks = await evidence_repo.insert_blocks(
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
        char_end=min(len(text), 12),
        quotation=text[: min(len(text), 12)],
    )
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=text,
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
            text,
        )
    await evidence_repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "draft": draft,
        "source_revision": rev,
        "assertion": assertion,
    }


def test_embedding_fingerprint_canonical_json_digest_and_roundtrip() -> None:
    fp_a = EmbeddingFingerprint(
        provider="nvidia",
        model="nvidia/llama-3.2-nv-embedqa-1b-v2",
        model_version="v2",
        dimension=2048,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )
    fp_a_clone = EmbeddingFingerprint(
        normalization="l2",
        query_input_type="query",
        passage_input_type="passage",
        dimension=2048,
        model_version="v2",
        model="nvidia/llama-3.2-nv-embedqa-1b-v2",
        provider="nvidia",
    )

    canonical = fp_a.canonical_json()
    assert canonical == json.dumps(
        {
            "dimension": 2048,
            "model": "nvidia/llama-3.2-nv-embedqa-1b-v2",
            "model_version": "v2",
            "normalization": "l2",
            "passage_input_type": "passage",
            "provider": "nvidia",
            "query_input_type": "query",
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    assert fp_a.canonical_json() == fp_a_clone.canonical_json()
    expected_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert fp_a.generation_fingerprint == expected_digest
    assert len(fp_a.generation_fingerprint) == 64
    assert fp_a.generation_label == f"nvidia/llama-3.2-nv-embedqa-1b-v2@2048:{expected_digest[:12]}"
    assert fp_a.differences(fp_a_clone) == []

    fp_b = EmbeddingFingerprint(
        provider="nvidia",
        model="nvidia/llama-3.2-nv-embedqa-1b-v2",
        model_version="v3",
        dimension=1024,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )
    assert fp_a.generation_fingerprint != fp_b.generation_fingerprint
    assert fp_a.differences(fp_b) == ["model_version", "dimension"]

    manifest_dict = fp_a.to_manifest_dict()
    assert manifest_dict["generation_fingerprint"] == expected_digest
    restored = EmbeddingFingerprint.from_manifest_dict(manifest_dict)
    assert restored == fp_a

    # Immutability and extra="forbid"
    with pytest.raises(ValidationError):
        fp_a.dimension = 1024  # type: ignore[misc]
    with pytest.raises(ValidationError):
        EmbeddingFingerprint(
            provider="nvidia",
            model="m",
            model_version="v1",
            dimension=2048,
            passage_input_type="passage",
            query_input_type="query",
            normalization="l2",
            unexpected="boom",  # type: ignore[call-arg]
        )


@pytest.mark.asyncio
async def test_create_find_active_chunks_merge_and_list_fingerprints(
    db_pool: asyncpg.Pool,
) -> None:
    tenant = await _seed_tenant(db_pool)
    other = await _seed_tenant(db_pool, email="other-embed@wikime.dev", org_name="OtherEmbed")
    evidence_repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    fp_v1 = EmbeddingFingerprint(
        provider="nvidia",
        model="embed-v1",
        model_version="1",
        dimension=2048,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )
    fp_v2 = EmbeddingFingerprint(
        provider="nvidia",
        model="embed-v2",
        model_version="2",
        dimension=2048,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )

    # Item 1: active build with fp_v1 (plus an older inactive build)
    item1 = await _seed_item_and_version(
        db_pool, evidence_repo, ingest_repo, tenant=tenant, title="Item 1", text="First item text."
    )
    build1_old = await evidence_repo.create_index_build(
        item_id=item1["item_id"],
        item_version_id=item1["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint="fp-1-old",
        manifest_json={"chunking": {"size": 256}, "embedding": fp_v1.to_manifest_dict()},
        expected_chunk_count=2,
        embedding_fingerprint=fp_v1.generation_fingerprint,
        generation_label=fp_v1.generation_label,
    )
    assert build1_old["embedding_fingerprint"] == fp_v1.generation_fingerprint
    assert build1_old["generation_label"] == fp_v1.generation_label

    # merge_build_manifest_section on PENDING and BUILDING, immutable once VALIDATED/ACTIVE
    merged_pending = await evidence_repo.merge_build_manifest_section(
        build_id=build1_old["id"],
        workspace_id=ws_id,
        user_id=uid,
        section="chunking",
        patch={"overlap": 32},
    )
    assert merged_pending["manifest_json"]["chunking"] == {"size": 256, "overlap": 32}

    await evidence_repo.insert_build_chunks(
        build_id=build1_old["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": item1["source_revision"]["id"],
                "chunk_index": 1,
                "section_heading_path": [],
                "exact_text": "Second chunk",
                "retrieval_text": "Second chunk",
            },
            {
                "source_revision_id": item1["source_revision"]["id"],
                "chunk_index": 0,
                "section_heading_path": [],
                "exact_text": "First chunk",
                "retrieval_text": "First chunk",
            },
        ],
    )
    listed_chunks = await evidence_repo.list_build_chunks(
        build_id=build1_old["id"], workspace_id=ws_id, user_id=uid
    )
    assert [c["chunk_index"] for c in listed_chunks] == [0, 1]
    assert (
        await evidence_repo.list_build_chunks(
            build_id=build1_old["id"],
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
        )
        == []
    )

    await evidence_repo.transition_build_state(
        build_id=build1_old["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    merged_building = await evidence_repo.merge_build_manifest_section(
        build_id=build1_old["id"],
        workspace_id=ws_id,
        user_id=uid,
        section="embedding",
        patch={"extra_note": "checked"},
    )
    assert merged_building["manifest_json"]["embedding"]["extra_note"] == "checked"

    await evidence_repo.transition_build_state(
        build_id=build1_old["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )
    with pytest.raises(InvalidBuildTransitionError):
        await evidence_repo.merge_build_manifest_section(
            build_id=build1_old["id"],
            workspace_id=ws_id,
            user_id=uid,
            section="chunking",
            patch={"overlap": 64},
        )

    # find_index_build_by_manifest respects states & tenant
    found_validated = await evidence_repo.find_index_build_by_manifest(
        item_id=item1["item_id"],
        item_version_id=item1["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint="fp-1-old",
    )
    assert found_validated is not None
    assert found_validated["id"] == build1_old["id"]
    assert (
        await evidence_repo.find_index_build_by_manifest(
            item_id=item1["item_id"],
            item_version_id=item1["version_id"],
            workspace_id=ws_id,
            user_id=uid,
            manifest_fingerprint="fp-1-old",
            states=("ACTIVE",),
        )
        is None
    )
    assert (
        await evidence_repo.find_index_build_by_manifest(
            item_id=item1["item_id"],
            item_version_id=item1["version_id"],
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            manifest_fingerprint="fp-1-old",
        )
        is None
    )

    # Activate build1_old on item1
    ws_rev = await evidence_repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    await evidence_repo.atomic_activate_version_and_build(
        ingest_id=item1["draft"]["id"],
        build_id=build1_old["id"],
        item_id=item1["item_id"],
        item_version_id=item1["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=item1["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        assertion_decisions=[
            {"assertion_id": item1["assertion"]["id"], "inclusion_status": "INCLUDED"}
        ],
        title="Item 1",
    )
    active_1 = await evidence_repo.get_active_index_build(
        item_id=item1["item_id"], workspace_id=ws_id, user_id=uid
    )
    assert active_1 is not None
    assert active_1["id"] == build1_old["id"]
    assert (
        await evidence_repo.get_active_index_build(
            item_id=item1["item_id"],
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
        )
        is None
    )

    # Item 2: active build with NULL embedding_fingerprint (legacy 0007-era build)
    item2 = await _seed_item_and_version(
        db_pool, evidence_repo, ingest_repo, tenant=tenant, title="Item 2", text="Legacy item text."
    )
    build2_null = await evidence_repo.create_index_build(
        item_id=item2["item_id"],
        item_version_id=item2["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint="fp-2-null",
        expected_chunk_count=1,
    )
    assert build2_null["embedding_fingerprint"] is None
    assert build2_null["generation_label"] is None
    await evidence_repo.insert_build_chunks(
        build_id=build2_null["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": item2["source_revision"]["id"],
                "chunk_index": 0,
                "exact_text": "Legacy chunk",
                "retrieval_text": "Legacy chunk",
            }
        ],
    )
    await evidence_repo.transition_build_state(
        build_id=build2_null["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    await evidence_repo.transition_build_state(
        build_id=build2_null["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )
    ws_rev = await evidence_repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    await evidence_repo.atomic_activate_version_and_build(
        ingest_id=item2["draft"]["id"],
        build_id=build2_null["id"],
        item_id=item2["item_id"],
        item_version_id=item2["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=item2["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        assertion_decisions=[
            {"assertion_id": item2["assertion"]["id"], "inclusion_status": "INCLUDED"}
        ],
        title="Item 2",
    )

    # Item 3: active build with fp_v2
    item3 = await _seed_item_and_version(
        db_pool, evidence_repo, ingest_repo, tenant=tenant, title="Item 3", text="V2 item text."
    )
    build3_v2 = await evidence_repo.create_index_build(
        item_id=item3["item_id"],
        item_version_id=item3["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint="fp-3-v2",
        manifest_json={"embedding": fp_v2.to_manifest_dict()},
        expected_chunk_count=1,
        embedding_fingerprint=fp_v2.generation_fingerprint,
        generation_label=fp_v2.generation_label,
    )
    await evidence_repo.insert_build_chunks(
        build_id=build3_v2["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": item3["source_revision"]["id"],
                "chunk_index": 0,
                "exact_text": "V2 chunk",
                "retrieval_text": "V2 chunk",
            }
        ],
    )
    await evidence_repo.transition_build_state(
        build_id=build3_v2["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    await evidence_repo.transition_build_state(
        build_id=build3_v2["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )
    ws_rev = await evidence_repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    await evidence_repo.atomic_activate_version_and_build(
        ingest_id=item3["draft"]["id"],
        build_id=build3_v2["id"],
        item_id=item3["item_id"],
        item_version_id=item3["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=item3["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        assertion_decisions=[
            {"assertion_id": item3["assertion"]["id"], "inclusion_status": "INCLUDED"}
        ],
        title="Item 3",
    )

    # Item 4: active build on soft-deleted item -> MUST be excluded from list_active_build_embedding_fingerprints
    item4_deleted = await _seed_item_and_version(
        db_pool, evidence_repo, ingest_repo, tenant=tenant, title="Item 4", text="Deleted item text."
    )
    build4 = await evidence_repo.create_index_build(
        item_id=item4_deleted["item_id"],
        item_version_id=item4_deleted["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint="fp-4-del",
        expected_chunk_count=1,
        embedding_fingerprint="dead-deleted-fp",
        generation_label="deleted@2048:dead",
    )
    await evidence_repo.insert_build_chunks(
        build_id=build4["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": item4_deleted["source_revision"]["id"],
                "chunk_index": 0,
                "exact_text": "Deleted chunk",
                "retrieval_text": "Deleted chunk",
            }
        ],
    )
    await evidence_repo.transition_build_state(
        build_id=build4["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    await evidence_repo.transition_build_state(
        build_id=build4["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )
    ws_rev = await evidence_repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    await evidence_repo.atomic_activate_version_and_build(
        ingest_id=item4_deleted["draft"]["id"],
        build_id=build4["id"],
        item_id=item4_deleted["item_id"],
        item_version_id=item4_deleted["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=item4_deleted["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        assertion_decisions=[
            {"assertion_id": item4_deleted["assertion"]["id"], "inclusion_status": "INCLUDED"}
        ],
        title="Item 4",
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            item4_deleted["item_id"],
        )
    assert (
        await evidence_repo.get_active_index_build(
            item_id=item4_deleted["item_id"], workspace_id=ws_id, user_id=uid
        )
        is None
    )

    # Item 5: non-INDEXED item with a PENDING build -> MUST be excluded
    item5_pending = await _seed_item_and_version(
        db_pool, evidence_repo, ingest_repo, tenant=tenant, title="Item 5", text="Pending item text."
    )
    await evidence_repo.create_index_build(
        item_id=item5_pending["item_id"],
        item_version_id=item5_pending["version_id"],
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint="fp-5-pending",
        expected_chunk_count=1,
        embedding_fingerprint="pending-only-fp",
        generation_label="pending@2048:pend",
    )

    # Verify list_active_build_embedding_fingerprints surfaces NULL + distinct active fingerprints only
    groups = await evidence_repo.list_active_build_embedding_fingerprints(
        workspace_id=ws_id, user_id=uid
    )
    by_fp = {g["embedding_fingerprint"]: g for g in groups}
    assert set(by_fp) == {
        None,
        fp_v1.generation_fingerprint,
        fp_v2.generation_fingerprint,
    }
    assert groups[0]["embedding_fingerprint"] is None
    assert by_fp[None]["build_count"] == 1
    assert by_fp[None]["sample_build_id"] == str(build2_null["id"])
    assert by_fp[None]["manifest_embedding"] is None

    assert by_fp[fp_v1.generation_fingerprint]["build_count"] == 1
    assert by_fp[fp_v1.generation_fingerprint]["sample_build_id"] == str(build1_old["id"])
    assert by_fp[fp_v1.generation_fingerprint]["manifest_embedding"]["model"] == "embed-v1"

    assert by_fp[fp_v2.generation_fingerprint]["build_count"] == 1
    assert by_fp[fp_v2.generation_fingerprint]["sample_build_id"] == str(build3_v2["id"])
    assert by_fp[fp_v2.generation_fingerprint]["manifest_embedding"]["model"] == "embed-v2"

    # Empty tenant returns []
    assert (
        await evidence_repo.list_active_build_embedding_fingerprints(
            workspace_id=other["workspace_id"], user_id=other["user_id"]
        )
        == []
    )
