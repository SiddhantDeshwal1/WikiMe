"""Unit and integration tests for wikime_db vector store, pools, locks, and repositories."""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from qdrant_client.http import models as qmodels

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import (
    DEFAULT_QDRANT_COLLECTION_NAME,
    EMBEDDING_DIMENSION,
    PAYLOAD_INDEX_FIELDS,
    QdrantVectorStore,
    VectorIndex,
    VectorPoint,
    acquire_workspace_lock,
    close_pool,
    create_pool,
    make_point_id,
)
from wikime_db.repositories import (
    AuditRepository,
    ConflictRepository,
    ConversationRepository,
    IdempotencyRepository,
    IngestRepository,
    InvalidDraftTransitionError,
    JobRepository,
    MemoryRepository,
    RevisionConflictError,
    TokenUsageRepository,
    compute_backoff_seconds,
    compute_request_hash,
)

ALL_MANAGED_TABLES = (
    "schema_migrations",
    "knowledge_vector_sync_jobs",
    "knowledge_item_tags",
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


class FakeAsyncQdrantClient:
    """In-memory mock of AsyncQdrantClient recording operations and filters."""

    def __init__(
        self,
        *,
        exists: bool = False,
        existing_size: int = EMBEDDING_DIMENSION,
        existing_distance: Any = qmodels.Distance.COSINE,
    ) -> None:
        self.exists = exists
        self.existing_size = existing_size
        self.existing_distance = existing_distance
        self.created_collections: list[dict[str, Any]] = []
        self.payload_indexes: list[tuple[str, str, Any]] = []
        self.upserted_batches: list[list[qmodels.PointStruct]] = []
        self.deleted_selectors: list[Any] = []
        self.query_calls: list[dict[str, Any]] = []
        self.scroll_records: list[Any] = []
        self.query_results: list[Any] = []
        self.closed = False

    async def collection_exists(self, collection_name: str) -> bool:
        return self.exists

    async def create_collection(
        self,
        *,
        collection_name: str,
        vectors_config: Any,
        hnsw_config: Any = None,
    ) -> bool:
        self.exists = True
        self.existing_size = vectors_config.size
        self.existing_distance = vectors_config.distance
        self.created_collections.append(
            {
                "collection_name": collection_name,
                "vectors_config": vectors_config,
                "hnsw_config": hnsw_config,
            }
        )
        return True

    async def get_collection(self, collection_name: str) -> Any:
        return SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=SimpleNamespace(
                        size=self.existing_size,
                        distance=self.existing_distance,
                    )
                )
            )
        )

    async def create_payload_index(
        self,
        *,
        collection_name: str,
        field_name: str,
        field_schema: Any,
        wait: bool = True,
    ) -> Any:
        self.payload_indexes.append((collection_name, field_name, field_schema))
        return SimpleNamespace(status="completed")

    async def upsert(
        self,
        *,
        collection_name: str,
        points: list[qmodels.PointStruct],
        wait: bool = True,
    ) -> Any:
        self.upserted_batches.append(list(points))
        return SimpleNamespace(status="completed")

    async def delete(
        self,
        *,
        collection_name: str,
        points_selector: Any,
        wait: bool = True,
    ) -> Any:
        self.deleted_selectors.append(points_selector)
        return SimpleNamespace(status="completed")

    async def query_points(
        self,
        *,
        collection_name: str,
        query: list[float],
        query_filter: qmodels.Filter,
        limit: int = 10,
        with_payload: bool = True,
        score_threshold: float | None = None,
    ) -> Any:
        self.query_calls.append(
            {
                "collection_name": collection_name,
                "query_len": len(query),
                "query_filter": query_filter,
                "limit": limit,
                "score_threshold": score_threshold,
            }
        )
        return SimpleNamespace(points=self.query_results)

    async def scroll(
        self,
        *,
        collection_name: str,
        scroll_filter: qmodels.Filter,
        limit: int = 10,
        offset: Any = None,
        with_payload: bool = False,
        with_vectors: bool = False,
    ) -> tuple[list[Any], Any]:
        return self.scroll_records, None

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# QdrantVectorStore & Protocol Unit Tests (Mocked Client)
# ---------------------------------------------------------------------------


def test_deterministic_uuid5_point_ids() -> None:
    """make_point_id produces deterministic UUIDv5 IDs varying by role and chunk_index."""
    version_id = uuid.UUID("11111111-2222-3333-4444-555555555555")
    pid1 = make_point_id(version_id, "summary")
    pid2 = make_point_id(str(version_id), "SUMMARY", 0)
    pid3 = make_point_id(version_id, "chunk", 0)
    pid4 = make_point_id(version_id, "chunk", 1)

    assert pid1 == pid2
    assert pid1.version == 5
    assert pid1 != pid3
    assert pid3 != pid4


@pytest.mark.asyncio
async def test_qdrant_store_ensure_collection_and_dimension_guards() -> None:
    """ensure_collection creates 2048-dim collection + keyword indexes and rejects wrong dims."""
    fake = FakeAsyncQdrantClient(exists=False)
    store = QdrantVectorStore(client=fake)
    assert isinstance(store, VectorIndex)
    assert store.collection_name == DEFAULT_QDRANT_COLLECTION_NAME
    assert store.dimension == EMBEDDING_DIMENSION == 2048

    await store.ensure_collection()
    assert len(fake.created_collections) == 1
    created = fake.created_collections[0]
    assert created["collection_name"] == "wikime_memories_v1_2048"
    assert created["vectors_config"].size == 2048
    assert created["vectors_config"].distance == qmodels.Distance.COSINE

    indexed_fields = [field for _, field, _ in fake.payload_indexes]
    assert tuple(indexed_fields) == PAYLOAD_INDEX_FIELDS

    # Existing collection with mismatched dimension raises explicit ValueError
    bad_dim_client = FakeAsyncQdrantClient(exists=True, existing_size=1536)
    bad_store = QdrantVectorStore(client=bad_dim_client)
    with pytest.raises(ValueError, match="dimension mismatch"):
        await bad_store.ensure_collection()

    # Existing collection with mismatched distance raises explicit ValueError
    bad_dist_client = FakeAsyncQdrantClient(
        exists=True, existing_size=2048, existing_distance=qmodels.Distance.DOT
    )
    bad_dist_store = QdrantVectorStore(client=bad_dist_client)
    with pytest.raises(ValueError, match="distance mismatch"):
        await bad_dist_store.ensure_collection()


@pytest.mark.asyncio
async def test_qdrant_store_upsert_search_swap_and_reconcile() -> None:
    """QdrantVectorStore enforces 2048-dim guards, tenant filters, atomic swap, and reconcile."""
    fake = FakeAsyncQdrantClient(exists=True)
    store = QdrantVectorStore(client=fake)

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    v1_id = uuid.uuid4()
    v2_id = uuid.uuid4()
    good_vec = [0.01] * 2048

    # Reject wrong dimension on upsert
    with pytest.raises(ValueError, match="expected 2048, got 1536"):
        await store.upsert_version_points(
            points=[
                VectorPoint(
                    item_id=item_id,
                    item_version_id=v1_id,
                    workspace_id=ws_id,
                    user_id=uid,
                    vector_role="summary",
                    vector=[0.1] * 1536,
                )
            ]
        )

    # Reject wrong dimension on search
    with pytest.raises(ValueError, match="expected 2048, got 512"):
        await store.search(
            query_vector=[0.1] * 512,
            workspace_id=ws_id,
            user_id=uid,
        )

    # Valid upsert produces deterministic UUIDv5 IDs
    ids = await store.upsert_version_points(
        points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=v1_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=good_vec,
                payload={"title": "Test Memory"},
            ),
            VectorPoint(
                item_id=item_id,
                item_version_id=v1_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=good_vec,
            ),
        ]
    )
    assert ids == [
        make_point_id(v1_id, "summary"),
        make_point_id(v1_id, "chunk", 0),
    ]

    # Search enforces workspace_id, user_id, and status='INDEXED' hard must filters
    fake.query_results = [
        SimpleNamespace(
            id=str(ids[1]),
            score=0.92,
            payload={"item_id": str(item_id), "vector_role": "chunk"},
        )
    ]
    hits = await store.search(
        query_vector=good_vec,
        workspace_id=ws_id,
        user_id=uid,
        limit=5,
        vector_roles=["chunk"],
    )
    assert len(hits) == 1
    assert hits[0].score == pytest.approx(0.92)

    qfilter = fake.query_calls[-1]["query_filter"]
    must_map = {cond.key: cond.match.value for cond in qfilter.must}
    assert must_map["workspace_id"] == str(ws_id)
    assert must_map["user_id"] == str(uid)
    assert must_map["status"] == "INDEXED"
    assert must_map["vector_role"] == "chunk"

    # Atomic swap upserts v2 points and deletes non-v2 points for item_id
    swapped_ids = await store.swap_item_version(
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        new_version_id=v2_id,
        new_points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=v2_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=good_vec,
            )
        ],
    )
    assert swapped_ids == [make_point_id(v2_id, "summary")]
    assert len(fake.deleted_selectors) == 1
    selector_filter = fake.deleted_selectors[-1].filter
    assert {c.key: c.match.value for c in selector_filter.must} == {
        "workspace_id": str(ws_id),
        "user_id": str(uid),
        "item_id": str(item_id),
    }
    assert selector_filter.must_not[0].key == "item_version_id"
    assert selector_filter.must_not[0].match.value == str(v2_id)

    # Reconcile scrolls and deletes stale point IDs
    stale_id = str(uuid.uuid4())
    fake.scroll_records = [SimpleNamespace(id=stale_id)]
    removed = await store.reconcile_item_vectors(
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        active_version_id=v2_id,
    )
    assert removed == 1
    assert fake.deleted_selectors[-1].points == [stale_id]


# ---------------------------------------------------------------------------
# PostgreSQL Repository & Advisory Lock Integration Tests
# ---------------------------------------------------------------------------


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
async def db_pool() -> asyncpg.Pool:
    """Provide a migrated asyncpg pool on a clean schema."""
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


async def _seed_tenant(
    pool: asyncpg.Pool, *, email: str = "rag@wikime.dev"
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


@pytest.mark.asyncio
async def test_advisory_lock_serializes_same_workspace_user(
    db_pool: asyncpg.Pool,
) -> None:
    """acquire_workspace_lock serializes same (workspace_id, user_id) without blocking others."""
    tenant = await _seed_tenant(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    # Must raise outside a transaction
    async with db_pool.acquire() as conn:
        with pytest.raises(RuntimeError, match="active PostgreSQL transaction"):
            await acquire_workspace_lock(conn, ws_id, uid)

    events: list[str] = []

    async def worker_a() -> None:
        async with db_pool.acquire() as conn, conn.transaction():
            await acquire_workspace_lock(conn, ws_id, uid)
            events.append("a_enter")
            await asyncio.sleep(0.12)
            events.append("a_exit")

    async def worker_b() -> None:
        await asyncio.sleep(0.02)
        async with db_pool.acquire() as conn, conn.transaction():
            await acquire_workspace_lock(conn, ws_id, uid)
            events.append("b_enter")
            events.append("b_exit")

    await asyncio.gather(worker_a(), worker_b())
    assert events == ["a_enter", "a_exit", "b_enter", "b_exit"]


@pytest.mark.asyncio
async def test_jobs_skip_locked_lease_recovery_and_backoff(
    db_pool: asyncpg.Pool,
) -> None:
    """JobRepository enforces SKIP LOCKED, lease ownership, stale recovery, and dead-lettering."""
    tenant = await _seed_tenant(db_pool)
    repo = JobRepository(db_pool)
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    j1 = await repo.enqueue_job(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        job_type="PROCESS_UPLOAD",
        max_attempts=2,
        now=t0,
    )
    j2 = await repo.enqueue_job(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        job_type="PUBLISH_MEMORY",
        max_attempts=2,
        now=t0 + timedelta(seconds=1),
    )

    # Concurrent claims yield distinct jobs (SKIP LOCKED)
    claimed_a, claimed_b, claimed_c = await asyncio.gather(
        repo.claim_next_job(worker_id="w1", lease_seconds=60, now=t0 + timedelta(seconds=2)),
        repo.claim_next_job(worker_id="w2", lease_seconds=60, now=t0 + timedelta(seconds=2)),
        repo.claim_next_job(worker_id="w3", lease_seconds=60, now=t0 + timedelta(seconds=2)),
    )
    claimed_ids = {c["id"] for c in (claimed_a, claimed_b, claimed_c) if c is not None}
    assert claimed_ids == {j1["id"], j2["id"]}

    # Non-owner heartbeat is rejected; owner heartbeat succeeds
    assert (
        await repo.heartbeat_job(
            job_id=j1["id"],
            worker_id="wrong-worker",
            now=t0 + timedelta(seconds=10),
        )
        is False
    )
    assert (
        await repo.heartbeat_job(
            job_id=j1["id"],
            worker_id=claimed_a["claim_owner"] if claimed_a["id"] == j1["id"] else claimed_b["claim_owner"],
            lease_seconds=30,
            stage="EXTRACTING",
            now=t0 + timedelta(seconds=10),
        )
        is True
    )

    # Simulate j2 crash -> lease expires at t0 + 62 -> w3 recovers j2 on attempt 2
    j2_owner = claimed_a["claim_owner"] if claimed_a["id"] == j2["id"] else claimed_b["claim_owner"]
    j1_owner = "w2" if j2_owner == "w1" else "w1"
    await repo.complete_job(job_id=j1["id"], worker_id=j1_owner, now=t0 + timedelta(seconds=20))

    recovered = await repo.claim_next_job(
        worker_id="w3",
        lease_seconds=60,
        now=t0 + timedelta(seconds=65),
    )
    assert recovered is not None
    assert recovered["id"] == j2["id"]
    assert recovered["claim_owner"] == "w3"
    assert recovered["attempt_count"] == 2

    # Failing on attempt 2 (max_attempts=2) transitions to dead_letter
    dead = await repo.fail_job(
        job_id=j2["id"],
        worker_id="w3",
        error_code="TIMEOUT",
        error_message="NVIDIA timeout",
        retryable=True,
        now=t0 + timedelta(seconds=70),
    )
    assert dead is not None
    assert dead["status"] == "dead_letter"

    assert compute_backoff_seconds(1, base_seconds=5.0, max_seconds=300.0) == 5.0
    assert compute_backoff_seconds(3, base_seconds=5.0, max_seconds=300.0) == 20.0
    assert compute_backoff_seconds(10, base_seconds=5.0, max_seconds=300.0) == 300.0


@pytest.mark.asyncio
async def test_ingest_conflicts_and_memory_fts_and_verification(
    db_pool: asyncpg.Pool,
) -> None:
    """Tests IngestRepository, ConflictRepository, and MemoryRepository FTS + verification."""
    tenant = await _seed_tenant(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    ingest_repo = IngestRepository(db_pool)
    conflict_repo = ConflictRepository(db_pool)
    memory_repo = MemoryRepository(db_pool)

    # 1. Create draft & transition through state machine
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {
                "source_kind": "file",
                "original_filename": "nemotron-notes.md",
                "detected_mime": "text/markdown",
                "byte_size": 120,
                "sha256_hash": "abc123",
            }
        ],
    )
    assert draft["status"] == "QUEUED"
    assert len(draft["sources"]) == 1

    with pytest.raises(InvalidDraftTransitionError):
        await ingest_repo.transition_status(ingest_id=draft["id"], to_status="INDEXED")

    await ingest_repo.transition_status(ingest_id=draft["id"], to_status="EXTRACTING")
    await ingest_repo.transition_status(ingest_id=draft["id"], to_status="ANALYZING")
    analyzed = await ingest_repo.save_analysis_result(
        ingest_id=draft["id"],
        proposed_title="Nemotron Embedding Guide",
        proposed_summary="Uses 2048-dim vectors and hybrid RRF.",
        proposed_topics=["RAG", "Embeddings"],
        proposed_entities=["Nemotron", "Qdrant"],
        proposed_claims=[{"claim": "Embedding size is 2048"}],
    )
    assert analyzed["status"] == "AWAITING_REVIEW"

    # 2. Publish item v1 with chunks and test FTS ('simple' + 'english') & verification
    published_v1 = await memory_repo.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        org_id=tenant["org_id"],
        title="Nemotron Embedding Guide",
        summary="Uses 2048-dim vectors and hybrid RRF.",
        extracted_text="Nemotron embeds chunks into 2048 dimensions for Qdrant.",
        normalized_content_hash="hash-v1",
        chunks=[
            {
                "chunk_index": 0,
                "section_heading": "Architecture",
                "chunk_text": "Nemotron-3-Super produces 2048-dim embeddings stored in Qdrant.",
                "token_count": 12,
                "qdrant_point_id": make_point_id(uuid.uuid4(), "chunk", 0),
            },
            {
                "chunk_index": 1,
                "section_heading": "Hybrid Search",
                "chunk_text": "PostgreSQL full-text search combines simple and english dictionaries for exact matching.",
                "token_count": 14,
                "qdrant_point_id": make_point_id(uuid.uuid4(), "chunk", 1),
            },
        ],
    )
    item_id = published_v1["item"]["id"]
    v1_id = published_v1["version"]["id"]

    # FTS matches exact identifier + stemmed english word
    fts_hits = await memory_repo.search_chunks_fts(
        workspace_id=ws_id,
        user_id=uid,
        query_text="Qdrant embeddings",
    )
    assert len(fts_hits) == 1
    assert fts_hits[0]["chunk_index"] == 0

    fts_stemmed = await memory_repo.search_chunks_fts(
        workspace_id=ws_id,
        user_id=uid,
        query_text="dictionaries",
    )
    assert len(fts_stemmed) == 1
    assert fts_stemmed[0]["chunk_index"] == 1

    # Adjacent chunk expansion fetches chunk 0 and 1
    adjacent = await memory_repo.fetch_adjacent_chunks(
        workspace_id=ws_id,
        user_id=uid,
        item_version_id=v1_id,
        chunk_indices=[0],
        window=1,
    )
    assert [c["chunk_index"] for c in adjacent] == [0, 1]

    # Exact hash match lookup
    hash_matches = await memory_repo.find_exact_hash_matches(
        workspace_id=ws_id,
        user_id=uid,
        normalized_content_hash="hash-v1",
    )
    assert len(hash_matches) == 1
    assert hash_matches[0]["id"] == item_id

    # 3. Conflict creation & edit superseding + optimistic revision check
    conflict = await conflict_repo.create_conflict(
        ingest_id=draft["id"],
        workspace_id=ws_id,
        user_id=uid,
        existing_item_id=item_id,
        existing_version_id=v1_id,
        review_revision=1,
        match_kind="HIGH_OVERLAP",
        similarity_score=0.91,
    )
    assert await conflict_repo.count_unresolved_mandatory(
        ingest_id=draft["id"], review_revision=1
    ) == 1

    edited = await ingest_repo.update_draft_review(
        ingest_id=draft["id"],
        workspace_id=ws_id,
        user_id=uid,
        expected_revision=1,
        title="Edited Title",
    )
    assert edited["review_revision"] == 2
    assert await conflict_repo.count_unresolved_mandatory(
        ingest_id=draft["id"], review_revision=1
    ) == 0

    with pytest.raises(RevisionConflictError):
        await ingest_repo.update_draft_review(
            ingest_id=draft["id"],
            workspace_id=ws_id,
            user_id=uid,
            expected_revision=1,
            title="Stale Edit",
        )

    # New conflict on rev 2 resolved with KEEP_BOTH
    c2 = await conflict_repo.create_conflict(
        ingest_id=draft["id"],
        workspace_id=ws_id,
        user_id=uid,
        existing_item_id=item_id,
        existing_version_id=v1_id,
        review_revision=2,
        match_kind="CONFIRM_RECHECK",
        similarity_score=0.93,
    )
    resolved = await conflict_repo.resolve_conflict(
        conflict_id=c2["id"],
        workspace_id=ws_id,
        user_id=uid,
        action="KEEP_BOTH",
    )
    assert resolved["resolution_status"] == "RESOLVED"
    assert resolved["resolution_action"] == "KEEP_BOTH"
    assert conflict["id"] != c2["id"]

    # 4. Version swap v1 -> v2 marks v1 SUPERSEDED and verification excludes v1 chunks
    published_v2 = await memory_repo.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        target_item_id=item_id,
        title="Nemotron Embedding Guide v2",
        summary="Updated summary.",
        extracted_text="Updated text.",
        chunks=[{"chunk_index": 0, "chunk_text": "Updated v2 chunk text.", "token_count": 5}],
    )
    v2_id = published_v2["version"]["id"]
    assert published_v2["previous_version_id"] == v1_id
    assert (
        await memory_repo.verify_indexed_chunks(
            workspace_id=ws_id, user_id=uid, item_version_ids=[v1_id]
        )
        == []
    )
    verified_v2 = await memory_repo.verify_indexed_chunks(
        workspace_id=ws_id, user_id=uid, item_version_ids=[v2_id]
    )
    assert len(verified_v2) == 1

    # Soft delete removes item from active verification, FTS, and list
    assert await memory_repo.soft_delete_memory(
        item_id=item_id, workspace_id=ws_id, user_id=uid
    ) is not None
    assert (
        await memory_repo.verify_indexed_chunks(
            workspace_id=ws_id, user_id=uid, item_version_ids=[v2_id]
        )
        == []
    )
    items_list, total = await memory_repo.list_memories(workspace_id=ws_id, user_id=uid)
    assert total == 0
    assert items_list == []


@pytest.mark.asyncio
async def test_conversations_idempotency_and_audit_chain(
    db_pool: asyncpg.Pool,
) -> None:
    """Tests ConversationRepository, IdempotencyRepository, and AuditRepository SHA-256 chain."""
    tenant = await _seed_tenant(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    conv_repo = ConversationRepository(db_pool)
    idem_repo = IdempotencyRepository(db_pool)
    audit_repo = AuditRepository(db_pool)

    # Conversations & idempotent client_request_id
    conv = await conv_repo.create_conversation(
        workspace_id=ws_id, user_id=uid, title="RAG Architecture Chat"
    )
    await conv_repo.append_message(
        conversation_id=conv["id"],
        workspace_id=ws_id,
        user_id=uid,
        role="user",
        content="What is the vector size?",
        client_request_id="req-123",
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=ws_id,
            user_id=uid,
            role="user",
            content="Duplicate",
            client_request_id="req-123",
        )
    assistant_msg = await conv_repo.append_message(
        conversation_id=conv["id"],
        workspace_id=ws_id,
        user_id=uid,
        role="assistant",
        content="",
        status="streaming",
    )
    await conv_repo.update_message_completion(
        message_id=assistant_msg["id"],
        content="The vector size is 2048.",
        status="completed",
        citations=[{"item_id": str(uuid.uuid4()), "chunk_index": 0}],
    )
    loaded = await conv_repo.get_conversation(
        conversation_id=conv["id"], workspace_id=ws_id, user_id=uid
    )
    assert loaded is not None
    assert len(loaded["messages"]) == 2
    assert loaded["messages"][1]["content"] == "The vector size is 2048."

    # Idempotency repository
    req_hash = compute_request_hash({"query": "hello"})
    first = await idem_repo.get_or_reserve(
        user_id=uid,
        workspace_id=ws_id,
        scope="ingest",
        idempotency_key="idem-1",
        request_hash=req_hash,
    )
    assert first.status == "new"
    await idem_repo.store_response(
        user_id=uid,
        workspace_id=ws_id,
        scope="ingest",
        idempotency_key="idem-1",
        response_status=202,
        response_body={"ingest_id": "abc"},
    )
    replay = await idem_repo.get_or_reserve(
        user_id=uid,
        workspace_id=ws_id,
        scope="ingest",
        idempotency_key="idem-1",
        request_hash=req_hash,
    )
    assert replay.status == "replay"
    assert replay.record["response_status"] == 202

    conflict = await idem_repo.get_or_reserve(
        user_id=uid,
        workspace_id=ws_id,
        scope="ingest",
        idempotency_key="idem-1",
        request_hash=compute_request_hash({"query": "different"}),
    )
    assert conflict.status == "conflict"

    # Audit SHA-256 hash chain
    e1 = await audit_repo.append_event(
        action="INGEST_CREATED",
        workspace_id=ws_id,
        actor_id=uid,
        resource_type="ingest_draft",
        resource_id="d1",
        payload={"files": 1},
    )
    e2 = await audit_repo.append_event(
        action="MEMORY_PUBLISHED",
        workspace_id=ws_id,
        actor_id=uid,
        resource_type="item",
        resource_id="i1",
        payload={"version": 1},
    )
    assert e2["prev_hash"] == e1["current_hash"]
    valid, count, broken_id = await audit_repo.verify_chain()
    assert valid is True
    assert count == 2
    assert broken_id is None

    # Tampering breaks chain verification
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE audit_logs SET action = 'TAMPERED' WHERE id = $1;",
            e1["id"],
        )
    valid_after, _, broken_after = await audit_repo.verify_chain()
    assert valid_after is False
    assert broken_after == e1["id"]


@pytest.mark.asyncio
async def test_cli_ensure_qdrant_parser_and_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """main.py ensure-qdrant parses CLI flags and fails fast on dimension mismatch."""
    import main as db_main
    import wikime_db.vector_store as vs_mod

    parser = db_main.build_parser()
    parsed = parser.parse_args(
        [
            "ensure-qdrant",
            "--qdrant-url",
            "http://localhost:6333",
            "--collection-name",
            "custom_col",
            "--dimension",
            "2048",
        ]
    )
    assert parsed.command == "ensure-qdrant"
    assert parsed.qdrant_url == "http://localhost:6333"
    assert parsed.collection_name == "custom_col"
    assert parsed.dimension == 2048

    fake = FakeAsyncQdrantClient(exists=False)
    monkeypatch.setattr(
        vs_mod,
        "QdrantVectorStore",
        lambda **kwargs: QdrantVectorStore(client=fake, **kwargs),
    )
    await db_main.run_ensure_qdrant(
        qdrant_url="http://localhost:6333",
        collection_name="wikime_memories_v1_2048",
        dimension=2048,
        max_retries=2,
        retry_delay_seconds=0.01,
    )
    assert fake.exists is True

    bad_fake = FakeAsyncQdrantClient(exists=True, existing_size=1536)
    monkeypatch.setattr(
        vs_mod,
        "QdrantVectorStore",
        lambda **kwargs: QdrantVectorStore(client=bad_fake, **kwargs),
    )
    with pytest.raises(ValueError, match="dimension mismatch"):
        await db_main.run_ensure_qdrant(
            qdrant_url="http://localhost:6333",
            collection_name="wikime_memories_v1_2048",
            dimension=2048,
            max_retries=3,
            retry_delay_seconds=0.01,
        )


@pytest.mark.asyncio
async def test_token_usage_repository_upsert_accumulation_and_range_query(
    db_pool: asyncpg.Pool,
) -> None:
    """TokenUsageRepository atomically accumulates daily usage and queries ascending ranges."""
    from datetime import date

    tenant_a = await _seed_tenant(db_pool, email="usage-a@wikime.dev")
    tenant_b = await _seed_tenant(db_pool, email="usage-b@wikime.dev")
    repo = TokenUsageRepository(db_pool)

    day_1 = date(2026, 12, 10)
    day_2 = date(2026, 12, 12)
    day_out = date(2026, 12, 15)

    first = await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=day_2,
        prompt_tokens=100,
        completion_tokens=40,
        total_tokens=140,
        request_increment=1,
    )
    assert first["total_tokens"] == 140
    assert first["request_count"] == 1

    # Second call on same date accumulates atomically
    second = await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=day_2,
        prompt_tokens=60,
        completion_tokens=30,
        total_tokens=90,
        request_increment=1,
    )
    assert second["prompt_tokens"] == 160
    assert second["completion_tokens"] == 70
    assert second["total_tokens"] == 230
    assert second["request_count"] == 2

    await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=day_1,
        prompt_tokens=50,
        completion_tokens=25,
        total_tokens=75,
        request_increment=1,
    )
    await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=day_out,
        prompt_tokens=999,
        completion_tokens=1,
        total_tokens=1000,
        request_increment=1,
    )
    # Other user isolation check
    await repo.record_daily_usage(
        user_id=tenant_b["user_id"],
        usage_date=day_2,
        prompt_tokens=500,
        completion_tokens=500,
        total_tokens=1000,
        request_increment=1,
    )

    rows = await repo.get_daily_usage(
        user_id=tenant_a["user_id"],
        start_date=date(2026, 12, 10),
        end_date=date(2026, 12, 13),
    )
    assert [r["usage_date"] for r in rows] == [day_1, day_2]
    assert rows[0]["total_tokens"] == 75
    assert rows[1]["prompt_tokens"] == 160
    assert rows[1]["completion_tokens"] == 70
    assert rows[1]["total_tokens"] == 230
    assert rows[1]["request_count"] == 2


@pytest.mark.asyncio
async def test_token_usage_repository_rolling_window_events(
    db_pool: asyncpg.Pool,
) -> None:
    """record_daily_usage emits events when req_inc > 0 or t_tokens > 0 and get_window_usage aggregates windows."""
    tenant_a = await _seed_tenant(db_pool, email="window-a@wikime.dev")
    tenant_b = await _seed_tenant(db_pool, email="window-b@wikime.dev")
    repo = TokenUsageRepository(db_pool)

    now = datetime(2026, 12, 13, 16, 0, 0, tzinfo=UTC)
    t_8d_ago = now - timedelta(days=8)
    t_2d_ago = now - timedelta(days=2)
    t_4h_ago = now - timedelta(hours=4)
    t_30m_ago = now - timedelta(minutes=30)

    # Outside both 5h and 7d windows
    await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=t_8d_ago,
        prompt_tokens=900,
        completion_tokens=100,
        total_tokens=1000,
        request_increment=1,
        now=t_8d_ago,
    )
    # Inside 7d window, outside 5h window
    await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=t_2d_ago,
        prompt_tokens=300,
        completion_tokens=100,
        total_tokens=400,
        request_increment=1,
        now=t_2d_ago,
    )
    # Inside both 5h and 7d windows
    await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=t_4h_ago,
        prompt_tokens=120,
        completion_tokens=30,
        total_tokens=150,
        request_increment=1,
        now=t_4h_ago,
    )
    await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=t_30m_ago,
        prompt_tokens=40,
        completion_tokens=10,
        total_tokens=50,
        request_increment=1,
        now=t_30m_ago,
    )
    # Zero request_increment AND zero total_tokens must NOT emit an event row
    await repo.record_daily_usage(
        user_id=tenant_a["user_id"],
        usage_date=now,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        request_increment=0,
        now=now,
    )
    # Other user's events must remain isolated
    await repo.record_daily_usage(
        user_id=tenant_b["user_id"],
        usage_date=t_30m_ago,
        prompt_tokens=5000,
        completion_tokens=5000,
        total_tokens=10000,
        request_increment=1,
        now=t_30m_ago,
    )

    five_h = await repo.get_window_usage(
        user_id=tenant_a["user_id"],
        window_start=now - timedelta(hours=5),
        now=now,
    )
    assert five_h == {
        "used_tokens": 200,
        "oldest_event_at": t_4h_ago,
        "request_count": 2,
    }

    weekly = await repo.get_window_usage(
        user_id=tenant_a["user_id"],
        window_start=now - timedelta(days=7),
        now=now,
    )
    assert weekly == {
        "used_tokens": 600,
        "oldest_event_at": t_2d_ago,
        "request_count": 3,
    }

    # Empty window returns zeroed summary and None oldest_event_at
    empty_win = await repo.get_window_usage(
        user_id=tenant_a["user_id"],
        window_start=now - timedelta(minutes=5),
        now=now,
    )
    assert empty_win == {
        "used_tokens": 0,
        "oldest_event_at": None,
        "request_count": 0,
    }


@pytest.mark.asyncio
async def test_ingest_conversation_association_and_chunk_line_provenance(
    db_pool: asyncpg.Pool,
) -> None:
    """Ingest drafts filter cleanly by conversation_id and memory_chunks preserve line_start/line_end."""
    tenant = await _seed_tenant(db_pool, email="conv-ingest@wikime.dev")
    conv_repo = ConversationRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)

    conv_a = await conv_repo.create_conversation(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Chat A",
    )
    conv_b = await conv_repo.create_conversation(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Chat B",
    )

    draft_a = await ingest_repo.create_draft(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        raw_text_input="alpha note",
        conversation_id=conv_a["id"],
    )
    await ingest_repo.create_draft(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        raw_text_input="beta note",
        conversation_id=conv_b["id"],
    )
    await ingest_repo.create_draft(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        raw_text_input="triage note",
    )

    scoped_a = await ingest_repo.list_drafts(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        status_filter="all",
        conversation_id=conv_a["id"],
    )
    assert [d["id"] for d in scoped_a] == [draft_a["id"]]
    assert scoped_a[0]["conversation_id"] == conv_a["id"]

    published = await mem_repo.publish_item_version(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        org_id=tenant["org_id"],
        title="sample.py",
        summary="Python helper",
        extracted_text="def hello():\n    return 'world'\n",
        source_kind="file",
        chunks=[
            {
                "chunk_index": 0,
                "source_filename": "sample.py",
                "char_start": 0,
                "char_end": 33,
                "line_start": 1,
                "line_end": 2,
                "token_count": 8,
                "chunk_text": "def hello():\n    return 'world'\n",
            }
        ],
    )
    chunk_id = published["chunks"][0]["id"]
    verified = await mem_repo.verify_indexed_chunks(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        chunk_ids=[chunk_id],
    )
    assert len(verified) == 1
    assert verified[0]["line_start"] == 1
    assert verified[0]["line_end"] == 2

    fts_hits = await mem_repo.search_chunks_fts(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        query_text="hello world",
    )
    assert len(fts_hits) == 1
    assert fts_hits[0]["line_start"] == 1
    assert fts_hits[0]["line_end"] == 2
