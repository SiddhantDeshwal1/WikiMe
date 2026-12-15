"""Unit and PG18+Qdrant integration tests for V1_044 A2.2 & A2.3 embedding compatibility."""

from __future__ import annotations

import importlib.util
import os
import sys
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import asyncpg
import pytest
import pytest_asyncio

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _path in (_SERVICE_ROOT, _WIKIME_DB_ROOT, _TESTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.chunking.contextualizer import ArtifactSourceSpan, ManifestChunkArtifact
from app.config import Settings, embedding_fingerprint_from_settings, settings
from app.nvidia.schemas import RerankResult
from app.publication.legacy_backfill import LegacyBackfillRunner
from app.publication.v2_builder import V2BuildArtifactBuilder
from app.rag.v2_answer_composer import V2AnswerComposer
from app.rag.v2_answer_verifier import V2AnswerVerificationGate
from app.rag.v2_evidence_pack import V2EvidencePackBuilder
from app.rag.v2_pipeline import V2RagPipeline
from app.rag.v2_reranker import V2Reranker
from app.rag.v2_retriever import EmbeddingCompatibilityError, V2HybridRetriever
from app.rag.v2_sufficiency import EvidenceSufficiencyAssessor
from conftest import FakeVectorIndex
from wikime_db import (
    EMBEDDING_DIMENSION,
    QdrantVectorStore,
    close_pool,
    create_pool,
)
from wikime_db.contracts import ProcessingManifest, QueryPlan
from wikime_db.embedding_fingerprint import EmbeddingFingerprint
from wikime_db.hashing import compute_exact_source_sha256
from wikime_db.repositories import IngestRepository, KnowledgeEvidenceRepository
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_a2_compat",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations

TEST_DIM = 8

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


def _basis_vector(hot_index: int, *, dim: int = EMBEDDING_DIMENSION) -> list[float]:
    vec = [0.0] * dim
    vec[hot_index % dim] = 1.0
    return vec


class _RecordingEmbedder:
    def __init__(self, *, dim: int = TEST_DIM) -> None:
        self.dim = dim
        self.calls: list[dict[str, Any]] = []

    def _embed_text(self, text: str) -> list[float]:
        digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
        hot = int.from_bytes(digest[:2], "big") % self.dim
        return _basis_vector(hot, dim=self.dim)

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"] = "passage",
        model: str | None = None,
    ) -> list[list[float]]:
        self.calls.append({"texts": list(texts), "input_type": input_type, "model": model})
        return [self._embed_text(t) for t in texts]


class _CompatMockEvidenceStore:
    """In-memory retrieval store implementing list_active_build_embedding_fingerprints."""

    def __init__(self, groups: list[dict[str, Any]]) -> None:
        self._groups = groups
        self.fts_calls = 0
        self.identifier_calls = 0
        self.verify_calls = 0

    async def list_active_build_embedding_fingerprints(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> list[dict[str, Any]]:
        del workspace_id, user_id
        return list(self._groups)

    async def search_active_chunks_fts(self, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        self.fts_calls += 1
        return [
            {
                "id": str(uuid.uuid4()),
                "chunk_id": str(uuid.uuid4()),
                "item_id": str(uuid.uuid4()),
                "item_version_id": str(uuid.uuid4()),
                "source_revision_id": str(uuid.uuid4()),
                "build_id": str(uuid.uuid4()),
                "chunk_index": 0,
                "exact_text": "Lexical fallback must never mask incompatibility.",
            }
        ]

    async def search_exact_identifiers(self, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        self.identifier_calls += 1
        return []

    async def search_child_chunks_for_versions(
        self, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del kwargs
        return []

    async def verify_v2_chunks(self, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        self.verify_calls += 1
        return []

    async def search_historical_assertions(
        self, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del kwargs
        return []


class _NoopPlanner:
    model = "planner-test"

    async def plan(self, query: str, history: Sequence[Mapping[str, Any]] = ()) -> Any:
        del history
        from app.rag.query_planner import QueryPlanResult

        return QueryPlanResult(
            plan=QueryPlan(
                original_query=query,
                standalone_query=query,
                intent="lookup",
                retrieval_variants=[query],
            ),
            prompt_version="test_v1",
        )


class _DummyProvider:
    async def generate_structured(self, **kwargs: Any) -> Any:
        raise AssertionError("No LLM call should run after embedding compatibility failure.")

    async def rerank_passages(
        self, query: str, passages: Sequence[str], **kwargs: Any
    ) -> list[RerankResult]:
        del query, passages, kwargs
        raise AssertionError("Reranker must not run when compatibility check fails.")


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for A2 compatibility tests.")
        pytest.skip("POSTGRES_URL is not set; skipping A2 PG integration tests.")
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def clean_pg_url() -> AsyncIterator[str]:
    postgres_url = _get_test_postgres_url()
    conn = await asyncpg.connect(postgres_url, timeout=5.0)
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
async def db_pool(clean_pg_url: str) -> AsyncIterator[asyncpg.Pool]:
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


@pytest_asyncio.fixture
async def qdrant_store() -> AsyncIterator[QdrantVectorStore]:
    qdrant_url = os.getenv("QDRANT_URL", "").strip()
    if not qdrant_url:
        if os.getenv("CI"):
            pytest.fail("QDRANT_URL must be set in CI for A2 Qdrant integration tests.")
        pytest.skip("QDRANT_URL is not set; skipping A2 Qdrant integration tests.")
    collection_name = f"wikime_test_a2_compat_{uuid.uuid4().hex[:12]}"
    store = QdrantVectorStore(
        url=qdrant_url,
        collection_name=collection_name,
        dimension=EMBEDDING_DIMENSION,
    )
    await store.ensure_collection()
    try:
        yield store
    finally:
        try:
            await store._client.delete_collection(collection_name=collection_name)
        finally:
            await store.close()


async def _seed_tenant(pool: asyncpg.Pool) -> dict[str, uuid.UUID]:
    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('A2 Org') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'A2 Workspace') RETURNING id;",
            org_id,
        )
        user_id = await conn.fetchval(
            "INSERT INTO users (email, display_name, email_verified_at) "
            "VALUES ('a2@wikime.dev', 'A2 Tester', CURRENT_TIMESTAMP) RETURNING id;"
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )
    return {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}


def test_embedding_fingerprint_from_settings_and_builder_records_fingerprint() -> None:
    custom_cfg = Settings(
        EMBEDDING_MODEL="nvidia/nemotron-3.5-embed-1b",
        EMBEDDING_DIMENSION=2048,
    )
    fp = embedding_fingerprint_from_settings(custom_cfg)
    assert fp.provider == "nvidia-nim"
    assert fp.model == "nvidia/nemotron-3.5-embed-1b"
    assert fp.model_version == "nvidia/nemotron-3.5-embed-1b"
    assert fp.dimension == 2048
    assert fp.passage_input_type == "passage"
    assert fp.query_input_type == "query"
    assert fp.normalization == "l2"
    assert len(fp.generation_fingerprint) == 64


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_name,active_override",
    [
        ("model_mismatch", {"model": "nvidia/other-embed-model"}),
        ("dimension_mismatch", {"dimension": 1024}),
        ("model_version_mismatch", {"model_version": "nvidia/nemotron-3.5-embed-1b@v2"}),
        ("query_input_type_mismatch", {"query_input_type": "search_query"}),
        ("missing_null_fingerprint", None),
    ],
)
async def test_unit_fail_closed_on_incompatible_or_null_fingerprint_no_lexical_fallback(
    case_name: str,
    active_override: dict[str, Any] | None,
) -> None:
    del case_name
    expected_fp = embedding_fingerprint_from_settings(settings, dimension=TEST_DIM)
    if active_override is None:
        groups = [
            {
                "embedding_fingerprint": None,
                "build_count": 1,
                "sample_build_id": str(uuid.uuid4()),
                "manifest_embedding": None,
            }
        ]
    else:
        payload = expected_fp.model_dump(mode="json")
        payload.update(active_override)
        active_fp = EmbeddingFingerprint(**payload)
        groups = [
            {
                "embedding_fingerprint": active_fp.generation_fingerprint,
                "build_count": 1,
                "sample_build_id": str(uuid.uuid4()),
                "manifest_embedding": active_fp.to_manifest_dict(),
            }
        ]

    store = _CompatMockEvidenceStore(groups)
    vec_index = FakeVectorIndex(dimension=TEST_DIM)
    embedder = _RecordingEmbedder(dim=TEST_DIM)

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vec_index,
        evidence_store=store,
        expected_embedding_fingerprint=expected_fp,
    )

    with pytest.raises(EmbeddingCompatibilityError) as exc_info:
        await retriever.retrieve(
            workspace_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            query="What is the API port?",
        )

    assert exc_info.value.code == "EMBEDDING_INCOMPATIBLE"
    # Must fail before dense Qdrant search, embedding calls, or lexical fallback.
    assert vec_index.search_calls == []
    assert embedder.calls == []
    assert store.fts_calls == 0
    assert store.identifier_calls == 0

    # V2RagPipeline surfaces RETRIEVAL_FAILED + done without lexical fallback or tokens.
    dummy_provider = _DummyProvider()
    pipeline = V2RagPipeline(
        query_planner=_NoopPlanner(),  # type: ignore[arg-type]
        retriever=retriever,
        reranker=V2Reranker(dummy_provider, relevance_threshold=0.5),  # type: ignore[arg-type]
        evidence_pack_builder=V2EvidencePackBuilder(expansion_store=store),  # type: ignore[arg-type]
        sufficiency_assessor=EvidenceSufficiencyAssessor(dummy_provider),  # type: ignore[arg-type]
        answer_composer=V2AnswerComposer(dummy_provider),  # type: ignore[arg-type]
        verification_gate=V2AnswerVerificationGate(dummy_provider),  # type: ignore[arg-type]
    )

    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            query="What is the API port?",
        )
    ]
    event_names = [ev.event for ev in events]
    assert "token" not in event_names
    assert "no_answer" not in event_names
    assert event_names[-2:] == ["error", "done"]
    err_ev = events[-2]
    done_ev = events[-1]
    assert err_ev.data["code"] == "RETRIEVAL_FAILED"
    assert err_ev.data["compatibility_code"] == "EMBEDDING_INCOMPATIBLE"
    assert err_ev.data["retryable"] is False
    assert done_ev.data["finish_reason"] == "error"
    assert done_ev.data["retrieval_metadata"]["error_code"] == "RETRIEVAL_FAILED"
    assert store.fts_calls == 0


@pytest.mark.asyncio
async def test_unit_empty_active_index_proceeds_without_error() -> None:
    store = _CompatMockEvidenceStore(groups=[])
    vec_index = FakeVectorIndex(dimension=TEST_DIM)
    embedder = _RecordingEmbedder(dim=TEST_DIM)
    expected_fp = embedding_fingerprint_from_settings(settings, dimension=TEST_DIM)

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vec_index,
        evidence_store=store,
        expected_embedding_fingerprint=expected_fp,
    )
    res = await retriever.retrieve(
        workspace_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        query="Empty index query",
    )
    assert res.candidates == []
    assert len(embedder.calls) == 1
    assert len(vec_index.search_calls) >= 1


@pytest.mark.asyncio
async def test_pg_and_qdrant_builder_and_retriever_compatibility_guard(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    tenant = await _seed_tenant(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]

    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    text = "Service alpha runs on port 9090 with token ALPHA_9090."
    src = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=None,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
    )
    blocks = await repo.insert_blocks(
        source_revision_id=src["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "heading_path": [],
                "char_start": 0,
                "char_end": len(text),
                "exact_text": text,
            }
        ],
    )
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=text,
        source_revision_id=src["id"],
    )
    async with db_pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "UPDATE ingest_drafts SET status = 'AWAITING_REVIEW', proposed_title = 'Alpha' WHERE id = $1;",
            draft["id"],
        )
        item_id = await conn.fetchval(
            """
            INSERT INTO items (user_id, org_id, workspace_id, title, summary, status, source_kind, lifecycle_status)
            VALUES ($1, $2, $3, 'Alpha', 'Alpha port 9090', 'pending', 'pasted_text', 'INDEXING')
            RETURNING id;
            """,
            uid,
            oid,
            ws_id,
        )
        ver_id = await conn.fetchval(
            """
            INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status)
            VALUES ($1, $2, $3, 1, 'Alpha', 'Alpha port 9090', $4, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            text,
        )
    await repo.record_memory_version_sources(
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": src["id"], "source_role": "primary"}],
    )

    builder_fp = embedding_fingerprint_from_settings(settings)
    manifest = ProcessingManifest(
        schema_version="1.0.0",
        parser_version="lossless_v1",
        tokenizer_version="tiktoken-0.14.0:cl100k_base",
        chunker_version="v2_chunker_400_600_50",
        prompt_versions={"contextualizer": "deterministic_only"},
        model_versions={"embedding": builder_fp.model_version},
        embedding_dimension=builder_fp.dimension,
        source_revision_id=str(src["id"]),
        source_sha256=src["exact_sha256"],
        config_checksum="a" * 64,
        embedding_generation=builder_fp.generation_fingerprint,
    )
    chunks = [
        ManifestChunkArtifact(
            chunk_id="c0",
            manifest_fingerprint=manifest.manifest_fingerprint,
            source_revision_id=str(src["id"]),
            chunk_index=0,
            exact_text=text,
            deterministic_prefix="Alpha",
            contextual_prefix="Alpha",
            retrieval_text=f"Alpha\n{text}",
            exact_token_count=10,
            retrieval_token_count=12,
            heading_path=["Alpha"],
            parent_block_id=str(blocks[0]["id"]),
            source_spans=[
                ArtifactSourceSpan(
                    block_id=str(blocks[0]["id"]),
                    block_type="paragraph",
                    heading_path=[],
                    start=0,
                    end=len(text),
                )
            ],
            contextualizer_status="deterministic_only",
        )
    ]

    embedder = _RecordingEmbedder(dim=EMBEDDING_DIMENSION)
    builder = V2BuildArtifactBuilder(
        evidence_repo=repo,
        embedding_model=embedder,
        vector_store=qdrant_store,
        expected_dimension=EMBEDDING_DIMENSION,
        embedding_fingerprint=builder_fp,
    )
    stage_res = await builder.run_build(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest=manifest,
        chunks=chunks,
        summary_text="Alpha port 9090",
    )
    assert stage_res.state == "VALIDATED"

    stored_build = await repo.get_index_build(
        build_id=stage_res.build_id,
        workspace_id=ws_id,
        user_id=uid,
    )
    assert stored_build is not None
    assert stored_build["embedding_fingerprint"] == builder_fp.generation_fingerprint
    assert stored_build["generation_label"] == builder_fp.generation_label
    assert stored_build["manifest_json"]["embedding"] == builder_fp.to_manifest_dict()

    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    await repo.atomic_activate_version_and_build(
        ingest_id=draft["id"],
        build_id=stage_res.build_id,
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=src["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        title="Alpha",
    )
    await qdrant_store.set_build_points_status(
        workspace_id=ws_id,
        user_id=uid,
        build_id=stage_res.build_id,
        status="INDEXED",
    )

    # Matching query fingerprint retrieves verified candidate cleanly.
    matching_retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=qdrant_store,
        evidence_store=repo,
        expected_embedding_fingerprint=builder_fp,
    )
    ok_res = await matching_retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        query="ALPHA_9090",
    )
    assert len(ok_res.candidates) == 1
    assert "9090" in ok_res.candidates[0].exact_text

    # Model mismatch, dimension mismatch, model_version mismatch all fail closed!
    for mismatch_kwargs in (
        {"model": "nvidia/different-embed"},
        {"dimension": 1024},
        {"model_version": "nvidia/nemotron-3.5-embed-1b@2026-12"},
    ):
        bad_payload = builder_fp.model_dump(mode="json")
        bad_payload.update(mismatch_kwargs)
        bad_fp = EmbeddingFingerprint(**bad_payload)
        bad_retriever = V2HybridRetriever(
            embedding_model=embedder,
            vector_index=qdrant_store,
            evidence_store=repo,
            expected_embedding_fingerprint=bad_fp,
        )
        calls_before = len(embedder.calls)
        with pytest.raises(EmbeddingCompatibilityError) as exc_info:
            await bad_retriever.retrieve(
                workspace_id=ws_id,
                user_id=uid,
                query="ALPHA_9090",
            )
        assert exc_info.value.code == "EMBEDDING_INCOMPATIBLE"
        assert len(embedder.calls) == calls_before

    # NULL embedding_fingerprint in PG also fails closed!
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE knowledge_index_builds SET embedding_fingerprint = NULL WHERE id = $1;",
            stage_res.build_id,
        )
    with pytest.raises(EmbeddingCompatibilityError) as null_exc:
        await matching_retriever.retrieve(
            workspace_id=ws_id,
            user_id=uid,
            query="ALPHA_9090",
        )
    assert null_exc.value.code == "EMBEDDING_INCOMPATIBLE"

    # LegacyBackfillRunner records embedding_generation + embedding_fingerprint in PG.
    backfill_runner = LegacyBackfillRunner(
        store=repo,
        builder=builder,
        embedding_dimension=EMBEDDING_DIMENSION,
    )
    backfill_manifest = backfill_runner.build_manifest(
        source_revision_id=src["id"],
        source_sha256=src["exact_sha256"],
    )
    assert backfill_manifest.embedding_generation == builder_fp.generation_fingerprint


@pytest.mark.asyncio
async def test_pg_legacy_backfill_runner_records_fingerprint_in_db(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    tenant = await _seed_tenant(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]

    repo = KnowledgeEvidenceRepository(db_pool)
    text = "Legacy paste note with token LEGACY_42."
    async with db_pool.acquire() as conn, conn.transaction():
        item_id = await conn.fetchval(
            """
            INSERT INTO items (user_id, org_id, workspace_id, title, summary, status, source_kind, lifecycle_status)
            VALUES ($1, $2, $3, 'Legacy Title', 'Legacy Summary', 'ready', 'pasted_text', 'INDEXED')
            RETURNING id;
            """,
            uid,
            oid,
            ws_id,
        )
        ver_id = await conn.fetchval(
            """
            INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status)
            VALUES ($1, $2, $3, 1, 'Legacy Title', 'Legacy Summary', $4, 'INDEXED')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            text,
        )
        await conn.execute(
            "UPDATE items SET current_version_id = $2 WHERE id = $1;",
            item_id,
            ver_id,
        )
        await conn.execute(
            """
            INSERT INTO ingest_drafts (workspace_id, user_id, status, raw_text_input, item_id, item_version_id)
            VALUES ($1, $2, 'INDEXED', $3, $4, $5);
            """,
            ws_id,
            uid,
            text,
            item_id,
            ver_id,
        )

    fp = embedding_fingerprint_from_settings(settings)
    builder = V2BuildArtifactBuilder(
        evidence_repo=repo,
        embedding_model=_RecordingEmbedder(dim=EMBEDDING_DIMENSION),
        vector_store=qdrant_store,
        expected_dimension=EMBEDDING_DIMENSION,
        embedding_fingerprint=fp,
    )
    runner = LegacyBackfillRunner(
        store=repo,
        builder=builder,
        embedding_dimension=EMBEDDING_DIMENSION,
        embedding_fingerprint=fp,
    )
    report = await runner.backfill_workspace(workspace_id=ws_id, user_id=uid)
    assert report.staged_count == 1
    build_id = report.results[0].build_id
    assert build_id is not None

    stored_build = await repo.get_index_build(
        build_id=build_id,
        workspace_id=ws_id,
        user_id=uid,
    )
    assert stored_build is not None
    assert stored_build["embedding_fingerprint"] == fp.generation_fingerprint
    assert stored_build["generation_label"] == fp.generation_label
    assert stored_build["manifest_json"]["embedding"] == fp.to_manifest_dict()
