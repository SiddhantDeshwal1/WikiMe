"""Integration and fault-injection tests for TagVectorSyncWorker (V1_044 A1)."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _path in (_SERVICE_ROOT, _WIKIME_DB_ROOT, _TESTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.config import embedding_fingerprint_from_settings, settings
from app.publication.tag_sync import TagVectorSyncWorker
from app.rag.v2_retriever import V2HybridRetriever
from wikime_db import (
    EMBEDDING_DIMENSION,
    QdrantVectorStore,
    VectorPoint,
    close_pool,
    compute_exact_source_sha256,
    create_pool,
    make_v2_build_point_id,
)
from wikime_db.repositories import (
    IngestRepository,
    KnowledgeEvidenceRepository,
    KnowledgeTagSyncRepository,
)

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_tag_sync",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations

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


def _get_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        pytest.skip("POSTGRES_URL is not set; skipping PG tag sync worker tests.")
    return url


def _get_qdrant_url() -> str:
    url = os.getenv("QDRANT_URL", "").strip()
    if not url:
        pytest.skip("QDRANT_URL is not set; skipping live Qdrant tag sync worker tests.")
    return url


def _unit_vector(hot_index: int = 0) -> list[float]:
    vec = [0.0] * EMBEDDING_DIMENSION
    vec[hot_index] = 1.0
    return vec


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def db_pool() -> asyncpg.Pool:
    postgres_url = _get_postgres_url()
    try:
        conn = await asyncpg.connect(postgres_url, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"PostgreSQL unreachable: {exc}")

    try:
        await _drop_all_managed_tables(conn)
    finally:
        await conn.close()

    await run_migrations(
        postgres_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    pool = await create_pool(postgres_url, min_size=2, max_size=6)
    try:
        yield pool
    finally:
        await close_pool(pool)
        cleanup = await asyncpg.connect(postgres_url, timeout=5.0)
        try:
            await _drop_all_managed_tables(cleanup)
        finally:
            await cleanup.close()


@pytest_asyncio.fixture
async def qdrant_store() -> QdrantVectorStore:
    qdrant_url = _get_qdrant_url()
    collection_name = f"test_tag_sync_{uuid.uuid4().hex[:12]}"
    client = AsyncQdrantClient(url=qdrant_url, timeout=10.0)
    store = QdrantVectorStore(
        url=qdrant_url,
        collection_name=collection_name,
        dimension=EMBEDDING_DIMENSION,
        client=client,
    )
    try:
        await store.ensure_collection()
    except Exception as exc:  # noqa: BLE001
        await client.close()
        pytest.skip(f"Qdrant unreachable at {qdrant_url}: {exc}")

    try:
        yield store
    finally:
        try:
            await client.delete_collection(collection_name=collection_name)
        finally:
            await store.close()


async def _seed_active_item(
    pool: asyncpg.Pool,
    *,
    activate: bool = True,
    embedding_fingerprint: Any = None,
) -> dict[str, Any]:
    evidence_repo = KnowledgeEvidenceRepository(pool)
    ingest_repo = IngestRepository(pool)

    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('SyncOrg') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Personal') RETURNING id;",
            org_id,
        )
        uid = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, 'Sync User', CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            f"sync-{uuid.uuid4().hex[:8]}@wikime.dev",
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            uid,
        )

    text = "Qdrant payload convergence test text."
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
        assertion_text="Sync fact",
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
        char_end=10,
        quotation=text[:10],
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
                proposed_title = 'Sync Item',
                analyzed_source_revision_id = $2
            WHERE id = $1;
            """,
            draft["id"],
            rev["id"],
        )
        item_id = await conn.fetchval(
            """
            INSERT INTO items (
                user_id, org_id, workspace_id, title, summary,
                status, source_kind, lifecycle_status
            )
            VALUES ($1, $2, $3, 'Sync Item', 'Summary', 'pending', 'pasted_text', 'INDEXING')
            RETURNING id;
            """,
            uid,
            org_id,
            ws_id,
        )
        version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, 1, 'Sync Item', 'Summary', $4, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            text,
        )

    if not activate:
        return {
            "workspace_id": ws_id,
            "user_id": uid,
            "item_id": item_id,
            "version_id": version_id,
            "build_id": None,
            "point_id": None,
        }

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
        manifest_fingerprint=hashlib.sha256(f"{item_id}:{version_id}".encode()).hexdigest(),
        manifest_json=(
            {"embedding": embedding_fingerprint.to_manifest_dict()}
            if embedding_fingerprint is not None
            else {}
        ),
        expected_chunk_count=1,
        embedding_fingerprint=(
            embedding_fingerprint.generation_fingerprint
            if embedding_fingerprint is not None
            else None
        ),
        generation_label=(
            embedding_fingerprint.generation_label
            if embedding_fingerprint is not None
            else None
        ),
    )
    point_id = make_v2_build_point_id(
        build_id=build["id"],
        vector_role="chunk",
        source_revision_id=rev["id"],
        chunk_identity=0,
    )
    chunks = await evidence_repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": rev["id"],
                "chunk_index": 0,
                "exact_text": text,
                "retrieval_text": text,
                "qdrant_point_id": point_id,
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
    await evidence_repo.atomic_activate_version_and_build(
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
        title="Sync Item",
    )
    return {
        "workspace_id": ws_id,
        "user_id": uid,
        "item_id": item_id,
        "version_id": version_id,
        "build_id": build["id"],
        "source_revision_id": rev["id"],
        "chunk_id": chunks[0]["id"],
        "point_id": point_id,
    }


@pytest.mark.asyncio
async def test_tag_vector_sync_worker_converges_qdrant_payload(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    seeded = await _seed_active_item(db_pool, activate=True)
    ws_id = seeded["workspace_id"]
    uid = seeded["user_id"]
    item_id = seeded["item_id"]
    build_id = seeded["build_id"]
    point_id = seeded["point_id"]

    await qdrant_store.upsert_version_points(
        points=[
            VectorPoint(
                point_id=point_id,
                vector=_unit_vector(0),
                workspace_id=ws_id,
                user_id=uid,
                item_id=item_id,
                item_version_id=seeded["version_id"],
                chunk_index=0,
                build_id=build_id,
                source_revision_id=seeded["source_revision_id"],
                vector_role="chunk",
                status="INDEXED",
                payload={
                    "chunk_id": str(seeded["chunk_id"]),
                    "text": "Qdrant payload convergence test text.",
                    "tags": [],
                    "tag_revision": 0,
                },
            )
        ]
    )

    tag_repo = KnowledgeTagSyncRepository(db_pool)
    worker = TagVectorSyncWorker(repo=tag_repo, vector_store=qdrant_store, worker_id="w-live")

    # Set initial tags and sync
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["Finance", "Q4"]
    )
    outcomes = await worker.process_due_jobs(limit=10)
    assert len(outcomes) == 1
    assert outcomes[0].status == "DONE"
    assert outcomes[0].applied_revision == 1
    assert outcomes[0].tags == ["finance", "q4"]

    pts = await qdrant_store.retrieve_points_by_ids(point_ids=[point_id])
    assert len(pts) == 1
    assert pts[0].payload["tags"] == ["finance", "q4"]
    assert pts[0].payload["tag_revision"] == 1

    # Qdrant tag filter matches updated payload
    hits = await qdrant_store.search(
        query_vector=_unit_vector(0),
        workspace_id=ws_id,
        user_id=uid,
        tags=["finance", "q4"],
    )
    assert len(hits) == 1

    # Replace tags -> old tag no longer matches after worker runs
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["security"]
    )
    outcomes_2 = await worker.process_due_jobs(limit=10)
    assert len(outcomes_2) == 1
    assert outcomes_2[0].status == "DONE"
    assert outcomes_2[0].applied_revision == 2

    assert (
        await qdrant_store.search(
            query_vector=_unit_vector(0),
            workspace_id=ws_id,
            user_id=uid,
            tags=["finance"],
        )
        == []
    )
    assert (
        len(
            await qdrant_store.search(
                query_vector=_unit_vector(0),
                workspace_id=ws_id,
                user_id=uid,
                tags=["security"],
            )
        )
        == 1
    )


@pytest.mark.asyncio
async def test_tag_vector_sync_worker_reads_canonical_state_and_requeues_mid_patch_edits(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    seeded = await _seed_active_item(db_pool, activate=True)
    ws_id = seeded["workspace_id"]
    uid = seeded["user_id"]
    item_id = seeded["item_id"]
    build_id = seeded["build_id"]
    point_id = seeded["point_id"]

    await qdrant_store.upsert_version_points(
        points=[
            VectorPoint(
                point_id=point_id,
                vector=_unit_vector(1),
                workspace_id=ws_id,
                user_id=uid,
                item_id=item_id,
                item_version_id=seeded["version_id"],
                chunk_index=0,
                build_id=build_id,
                source_revision_id=seeded["source_revision_id"],
                vector_role="chunk",
                status="INDEXED",
                payload={
                    "chunk_id": str(seeded["chunk_id"]),
                    "text": "Concurrent edit test.",
                    "tags": [],
                    "tag_revision": 0,
                },
            )
        ]
    )

    tag_repo = KnowledgeTagSyncRepository(db_pool)
    await tag_repo.set_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["v1"])
    # Edit again before any worker claims -> canonical rev=2 before job runs
    await tag_repo.set_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["v2"])

    class MidPatchEditVectorWrapper:
        def __init__(self, inner: QdrantVectorStore) -> None:
            self._inner = inner
            self.trigger_mid_patch_edit = True
            self.patched_payloads: list[dict[str, Any]] = []

        async def set_item_payload(
            self,
            *,
            workspace_id: uuid.UUID | str,
            user_id: uuid.UUID | str,
            item_id: uuid.UUID | str,
            build_id: uuid.UUID | str,
            payload: Mapping[str, Any],
        ) -> None:
            self.patched_payloads.append(dict(payload))
            await self._inner.set_item_payload(
                workspace_id=workspace_id,
                user_id=user_id,
                item_id=item_id,
                build_id=build_id,
                payload=payload,
            )
            if self.trigger_mid_patch_edit:
                self.trigger_mid_patch_edit = False
                # Tag changes concurrently right after Qdrant patch, before job completion
                await tag_repo.set_item_tags(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_id=item_id,
                    tags=["v3-concurrent"],
                )

    wrapper = MidPatchEditVectorWrapper(qdrant_store)
    worker = TagVectorSyncWorker(
        repo=tag_repo,
        vector_store=wrapper,  # type: ignore[arg-type]
        worker_id="w-race",
    )

    # First run reads canonical rev=2 (never stale rev=1), patches v2, then detects rev=3 -> REQUEUED
    first_outcomes = await worker.process_due_jobs(limit=5)
    assert len(first_outcomes) == 1
    assert first_outcomes[0].status == "REQUEUED"
    assert first_outcomes[0].applied_revision == 2
    assert wrapper.patched_payloads[0] == {"tags": ["v2"], "tag_revision": 2}

    # Second run picks up the requeued job, patches rev=3, and finishes DONE
    second_outcomes = await worker.process_due_jobs(limit=5)
    assert len(second_outcomes) == 1
    assert second_outcomes[0].status == "DONE"
    assert second_outcomes[0].applied_revision == 3
    assert second_outcomes[0].tags == ["v3-concurrent"]

    pts = await qdrant_store.retrieve_points_by_ids(point_ids=[point_id])
    assert pts[0].payload["tags"] == ["v3-concurrent"]
    assert pts[0].payload["tag_revision"] == 3


@pytest.mark.asyncio
async def test_tag_vector_sync_worker_fails_bounded_on_qdrant_errors(
    db_pool: asyncpg.Pool,
) -> None:
    seeded = await _seed_active_item(db_pool, activate=True)
    ws_id = seeded["workspace_id"]
    uid = seeded["user_id"]
    item_id = seeded["item_id"]

    tag_repo = KnowledgeTagSyncRepository(db_pool)
    await tag_repo.set_item_tags(workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["ops"])

    class FailingVectorStore:
        async def set_item_payload(self, **kwargs: Any) -> None:
            raise RuntimeError("qdrant connection refused")

    worker = TagVectorSyncWorker(
        repo=tag_repo,
        vector_store=FailingVectorStore(),  # type: ignore[arg-type]
        worker_id="w-fail",
        max_attempts=2,
    )

    # Attempt 1 -> RETRY
    out_1 = await worker.process_due_jobs(limit=5)
    assert len(out_1) == 1
    assert out_1[0].status == "RETRY"
    assert "qdrant connection refused" in (out_1[0].error or "")

    # Fast-forward next_attempt_at so attempt 2 is due -> FAILED
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE knowledge_vector_sync_jobs
            SET next_attempt_at = CURRENT_TIMESTAMP - interval '1 second'
            WHERE item_id = $1;
            """,
            item_id,
        )
    out_2 = await worker.process_due_jobs(limit=5)
    assert len(out_2) == 1
    assert out_2[0].status == "FAILED"

    job = await tag_repo.get_vector_sync_job(item_id=item_id)
    assert job is not None
    assert job["state"] == "FAILED"
    assert job["attempts"] == 2
    assert await worker.process_due_jobs(limit=5) == []


@pytest.mark.asyncio
async def test_tag_vector_sync_worker_skips_qdrant_when_unindexed_or_deleted(
    db_pool: asyncpg.Pool,
) -> None:
    seeded = await _seed_active_item(db_pool, activate=False)
    ws_id = seeded["workspace_id"]
    uid = seeded["user_id"]
    item_id = seeded["item_id"]

    class SpyVectorStore:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def set_item_payload(self, **kwargs: Any) -> None:
            self.calls.append(kwargs)

    spy = SpyVectorStore()
    tag_repo = KnowledgeTagSyncRepository(db_pool)
    worker = TagVectorSyncWorker(
        repo=tag_repo,
        vector_store=spy,  # type: ignore[arg-type]
        worker_id="w-skip",
    )

    # Unindexed item (active_build_id is None): completes DONE without patching Qdrant
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["draft-tag"]
    )
    out_unindexed = await worker.process_due_jobs(limit=5)
    assert len(out_unindexed) == 1
    assert out_unindexed[0].status == "DONE"
    assert spy.calls == []

    # Soft-deleted item: completes DONE without patching Qdrant
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["soon-deleted"]
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            item_id,
        )
    out_deleted = await worker.process_due_jobs(limit=5)
    assert len(out_deleted) == 1
    assert out_deleted[0].status == "DONE"
    assert spy.calls == []


@pytest.mark.asyncio
async def test_v2_retriever_re_verifies_tags_in_pg_and_enforces_immediate_revocation(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    """Stale Qdrant tag payloads cannot leak non-matching tags, and membership revocation is immediate."""
    fp = embedding_fingerprint_from_settings(settings)
    seeded = await _seed_active_item(db_pool, activate=True, embedding_fingerprint=fp)
    ws_id = seeded["workspace_id"]
    uid = seeded["user_id"]
    item_id = seeded["item_id"]
    build_id = seeded["build_id"]
    point_id = seeded["point_id"]

    await qdrant_store.upsert_version_points(
        points=[
            VectorPoint(
                point_id=point_id,
                vector=_unit_vector(0),
                workspace_id=ws_id,
                user_id=uid,
                item_id=item_id,
                item_version_id=seeded["version_id"],
                chunk_index=0,
                build_id=build_id,
                source_revision_id=seeded["source_revision_id"],
                vector_role="chunk",
                status="INDEXED",
                payload={
                    "chunk_id": str(seeded["chunk_id"]),
                    "text": "Qdrant payload convergence test text.",
                    "tags": [],
                    "tag_revision": 0,
                },
            )
        ]
    )

    class StaticEmbedder:
        async def embed_texts(
            self,
            texts: list[str],
            *,
            model: str | None = None,
            input_type: str = "query",
        ) -> list[list[float]]:
            return [_unit_vector(0) for _ in texts]

    evidence_repo = KnowledgeEvidenceRepository(db_pool)
    tag_repo = KnowledgeTagSyncRepository(db_pool)
    worker = TagVectorSyncWorker(repo=tag_repo, vector_store=qdrant_store, worker_id="w-ret")
    retriever = V2HybridRetriever(
        embedding_model=StaticEmbedder(),  # type: ignore[arg-type]
        vector_index=qdrant_store,
        evidence_store=evidence_repo,
        expected_embedding_fingerprint=fp,
    )

    # 1. Tag item and sync to Qdrant -> retrieval with required_tags returns item
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["finance"]
    )
    await worker.process_due_jobs(limit=5)
    hit_res = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        query="Qdrant payload convergence",
        required_tags=["Finance"],
    )
    assert [c.item_id for c in hit_res.candidates] == [str(item_id)]

    # 2. Mutate PG tags WITHOUT syncing Qdrant -> Qdrant still carries stale tags=["finance"]
    #    PG verification must reject the stale Qdrant hit for required_tags=["finance"]!
    await tag_repo.set_item_tags(
        workspace_id=ws_id, user_id=uid, item_id=item_id, tags=["archived"]
    )
    stale_res = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        query="Qdrant payload convergence",
        required_tags=["finance"],
    )
    assert stale_res.candidates == []

    # Filtering by the canonical PG tag still finds the item (via PG routes + verification)
    pg_res = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        query="Qdrant payload convergence",
        required_tags=["archived"],
    )
    assert [c.item_id for c in pg_res.candidates] == [str(item_id)]

    # 3. Revoke workspace membership without touching Qdrant -> immediate 0 results
    await worker.process_due_jobs(limit=5)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM workspace_members WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            uid,
        )
    revoked_res = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        query="Qdrant payload convergence",
    )
    assert revoked_res.candidates == []
