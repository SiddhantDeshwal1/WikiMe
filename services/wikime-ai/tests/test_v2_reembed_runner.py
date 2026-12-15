"""Unit and PG18+Qdrant integration tests for V1_044 A2.4 ReembedGenerationRunner."""

from __future__ import annotations

import importlib.util
import math
import os
import sys
import uuid
from collections.abc import AsyncIterator, Sequence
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
from app.config import embedding_fingerprint_from_settings, settings
from app.publication.reembed import (
    ReembedError,
    ReembedGenerationRunner,
    UnsafeBuildRollbackError,
)
from app.publication.v2_builder import V2BuildArtifactBuilder
from app.rag.v2_retriever import EmbeddingCompatibilityError, V2HybridRetriever
from wikime_db import (
    EMBEDDING_DIMENSION,
    QdrantVectorStore,
    close_pool,
    compute_exact_source_sha256,
    create_pool,
)
from wikime_db.contracts import ProcessingManifest
from wikime_db.embedding_fingerprint import EmbeddingFingerprint
from wikime_db.repositories import IngestRepository, KnowledgeEvidenceRepository
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_a2_reembed",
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


class _ScriptedGenerationEmbedder:
    """Deterministic embedder producing distinct vectors per generation/model and supporting fault injection."""

    def __init__(
        self,
        *,
        dimension: int = EMBEDDING_DIMENSION,
        seed_salt: str = "gen1",
        fail_on_call: int | None = None,
        return_bad_dim_on_call: int | None = None,
    ) -> None:
        self.dimension = dimension
        self.seed_salt = seed_salt
        self.fail_on_call = fail_on_call
        self.return_bad_dim_on_call = return_bad_dim_on_call
        self.calls: list[dict[str, Any]] = []

    def _vec(self, text: str, dim: int) -> list[float]:
        digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, f"{self.seed_salt}:{text}").bytes
        raw = [
            ((digest[i % len(digest)] % 200) + 1) / 200.0
            for i in range(dim)
        ]
        norm = math.sqrt(sum(v * v for v in raw)) or 1.0
        return [v / norm for v in raw]

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"] = "passage",
        model: str | None = None,
    ) -> list[list[float]]:
        call_num = len(self.calls) + 1
        self.calls.append(
            {"texts": list(texts), "input_type": input_type, "model": model}
        )
        if self.fail_on_call is not None and call_num == self.fail_on_call:
            raise RuntimeError("Simulated mid-batch embedding outage.")
        dim = (
            max(1, self.dimension - 1)
            if self.return_bad_dim_on_call is not None
            and call_num == self.return_bad_dim_on_call
            else self.dimension
        )
        return [self._vec(t, dim) for t in texts]


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for A2 reembed tests.")
        pytest.skip("POSTGRES_URL is not set; skipping A2 PG reembed tests.")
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
            pytest.fail("QDRANT_URL must be set in CI for A2 Qdrant reembed tests.")
        pytest.skip("QDRANT_URL is not set; skipping A2 Qdrant reembed tests.")
    collection_name = f"wikime_test_a2_reembed_{uuid.uuid4().hex[:12]}"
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


async def _seed_active_item(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
    *,
    num_chunks: int = 5,
) -> dict[str, Any]:
    async with db_pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('Reembed Org') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Reembed WS') RETURNING id;",
            org_id,
        )
        uid = await conn.fetchval(
            "INSERT INTO users (email, display_name, email_verified_at) "
            "VALUES ('reembed@wikime.dev', 'Reembed Tester', CURRENT_TIMESTAMP) RETURNING id;"
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            uid,
        )

    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    chunk_texts = [
        f"Chunk {idx}: service_token=SVC_{idx:03d} runs on port {8000 + idx}."
        for idx in range(num_chunks)
    ]
    full_text = "\n\n".join(chunk_texts)
    src = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=None,
        source_kind="pasted_text",
        exact_text=full_text,
        exact_sha256=compute_exact_source_sha256(full_text),
    )
    blocks = await repo.insert_blocks(
        source_revision_id=src["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "heading_path": ["Runbook"],
                "char_start": 0,
                "char_end": len(full_text),
                "exact_text": full_text,
            }
        ],
    )
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=full_text,
        source_revision_id=src["id"],
    )
    async with db_pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "UPDATE ingest_drafts SET status = 'AWAITING_REVIEW', proposed_title = 'Runbook' WHERE id = $1;",
            draft["id"],
        )
        item_id = await conn.fetchval(
            """
            INSERT INTO items (user_id, org_id, workspace_id, title, summary, status, source_kind, lifecycle_status)
            VALUES ($1, $2, $3, 'Runbook', 'Service ports and tokens.', 'pending', 'pasted_text', 'INDEXING')
            RETURNING id;
            """,
            uid,
            org_id,
            ws_id,
        )
        ver_id = await conn.fetchval(
            """
            INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status)
            VALUES ($1, $2, $3, 1, 'Runbook', 'Service ports and tokens.', $4, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            full_text,
        )
    await repo.record_memory_version_sources(
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": src["id"], "source_role": "primary"}],
    )

    gen1_fp = embedding_fingerprint_from_settings(settings)
    manifest = ProcessingManifest(
        schema_version="1.0.0",
        parser_version="lossless_v1",
        tokenizer_version="tiktoken-0.14.0:cl100k_base",
        chunker_version="v2_chunker_400_600_50",
        prompt_versions={"contextualizer": "deterministic_only"},
        model_versions={"embedding": gen1_fp.model_version},
        embedding_dimension=gen1_fp.dimension,
        source_revision_id=str(src["id"]),
        source_sha256=src["exact_sha256"],
        config_checksum="b" * 64,
        embedding_generation=gen1_fp.generation_fingerprint,
    )
    chunks = [
        ManifestChunkArtifact(
            chunk_id=f"c{idx}",
            manifest_fingerprint=manifest.manifest_fingerprint,
            source_revision_id=str(src["id"]),
            chunk_index=idx,
            exact_text=ctext,
            deterministic_prefix="Runbook",
            contextual_prefix="Runbook",
            retrieval_text=f"Runbook\n{ctext}",
            exact_token_count=10,
            retrieval_token_count=12,
            heading_path=["Runbook"],
            parent_block_id=str(blocks[0]["id"]),
            source_spans=[
                ArtifactSourceSpan(
                    block_id=str(blocks[0]["id"]),
                    block_type="paragraph",
                    heading_path=["Runbook"],
                    start=0,
                    end=len(ctext),
                )
            ],
            contextualizer_status="deterministic_only",
        )
        for idx, ctext in enumerate(chunk_texts)
    ]

    gen1_embedder = _ScriptedGenerationEmbedder(seed_salt="gen1")
    builder = V2BuildArtifactBuilder(
        evidence_repo=repo,
        embedding_model=gen1_embedder,
        vector_store=qdrant_store,
        expected_dimension=EMBEDDING_DIMENSION,
        embedding_fingerprint=gen1_fp,
    )
    stage_res = await builder.run_build(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest=manifest,
        chunks=chunks,
        summary_text="Service ports and tokens.",
    )
    assert stage_res.state == "VALIDATED"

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
        title="Runbook",
    )
    await qdrant_store.set_build_points_status(
        workspace_id=ws_id,
        user_id=uid,
        build_id=stage_res.build_id,
        status="INDEXED",
    )

    return {
        "org_id": org_id,
        "workspace_id": ws_id,
        "user_id": uid,
        "item_id": item_id,
        "item_version_id": ver_id,
        "source_revision": src,
        "block_id": blocks[0]["id"],
        "gen1_build_id": stage_res.build_id,
        "gen1_manifest_fingerprint": manifest.manifest_fingerprint,
        "gen1_fp": gen1_fp,
        "gen1_embedder": gen1_embedder,
        "repo": repo,
        "ingest_repo": ingest_repo,
    }


@pytest.mark.asyncio
async def test_pg_and_qdrant_reembed_resumes_without_duplicates_and_switches_active_preserving_prior(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    seeded = await _seed_active_item(db_pool, qdrant_store, num_chunks=5)
    repo: KnowledgeEvidenceRepository = seeded["repo"]
    ws_id = seeded["workspace_id"]
    uid = seeded["user_id"]
    item_id = seeded["item_id"]
    gen1_bid = seeded["gen1_build_id"]
    gen1_fp: EmbeddingFingerprint = seeded["gen1_fp"]

    gen2_fp = EmbeddingFingerprint(
        provider="nvidia-nim",
        model="nvidia/nemotron-3.5-embed-1b",
        model_version="nvidia/nemotron-3.5-embed-1b@gen2",
        dimension=EMBEDDING_DIMENSION,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )

    # 1) Mid-batch interruption on batch 2 (batch_size=2 over 5 chunks -> 3 chunk batches).
    failing_embedder = _ScriptedGenerationEmbedder(seed_salt="gen2", fail_on_call=2)
    interrupted_runner = ReembedGenerationRunner(
        evidence_repo=repo,
        vector_index=qdrant_store,
        embedding_model=failing_embedder,
        target_fingerprint=gen2_fp,
        batch_size=2,
    )
    with pytest.raises(RuntimeError, match="Simulated mid-batch embedding outage"):
        await interrupted_runner.reembed_item(
            item_id=item_id,
            workspace_id=ws_id,
            user_id=uid,
        )

    # Active build remained gen1 untouched; new build is BUILDING with batch 1 checkpointed.
    still_active = await repo.get_active_index_build(
        item_id=item_id, workspace_id=ws_id, user_id=uid
    )
    assert still_active is not None
    assert still_active["id"] == gen1_bid

    # 2) Resume with healthy embedder -> skips already-checkpointed batch 1 (2 chunks), embeds remaining 3 chunks (2 batches) + 1 summary.
    resumed_embedder = _ScriptedGenerationEmbedder(seed_salt="gen2")
    quality_checks: list[dict[str, Any]] = []

    async def _passing_quality_validator(**ctx: Any) -> bool:
        quality_checks.append(ctx)
        return True

    resumed_runner = ReembedGenerationRunner(
        evidence_repo=repo,
        vector_index=qdrant_store,
        embedding_model=resumed_embedder,
        target_fingerprint=gen2_fp,
        batch_size=2,
        dev_quality_validator=_passing_quality_validator,
    )
    res = await resumed_runner.reembed_item(
        item_id=item_id,
        workspace_id=ws_id,
        user_id=uid,
    )
    assert res.resumed is True
    assert res.activated is True
    assert res.state == "ACTIVE"
    assert res.prior_build_id == gen1_bid
    assert res.build_id != gen1_bid
    assert res.reused_chunk_count == 5
    # Only 2 remaining chunk batches embedded on resume (batch 1 was NOT re-embedded!).
    assert res.embedded_chunk_batches == 2
    assert len(resumed_embedder.calls) == 3  # 2 chunk batches + 1 summary
    assert all(c["input_type"] == "passage" for c in resumed_embedder.calls)
    assert len(quality_checks) == 1

    # Verify exact PG chunks and identifiers with zero duplicates!
    gen1_chunks = await repo.list_build_chunks(
        build_id=gen1_bid, workspace_id=ws_id, user_id=uid
    )
    gen2_chunks = await repo.list_build_chunks(
        build_id=res.build_id, workspace_id=ws_id, user_id=uid
    )
    assert [c["exact_text"] for c in gen2_chunks] == [c["exact_text"] for c in gen1_chunks]
    assert [c["retrieval_text"] for c in gen2_chunks] == [
        c["retrieval_text"] for c in gen1_chunks
    ]

    gen1_idents = await repo.list_chunk_identifiers(
        build_id=gen1_bid, workspace_id=ws_id, user_id=uid
    )
    gen2_idents = await repo.list_chunk_identifiers(
        build_id=res.build_id, workspace_id=ws_id, user_id=uid
    )
    assert len(gen2_idents) == len(gen1_idents)

    # Verify Qdrant counts: 5 chunk points + 1 summary = 6 INDEXED on gen2; gen1 intact as VALIDATED!
    assert (
        await qdrant_store.count_build_points(
            workspace_id=ws_id, user_id=uid, build_id=res.build_id, status="INDEXED"
        )
        == 6
    )
    assert (
        await qdrant_store.count_build_points(
            workspace_id=ws_id, user_id=uid, build_id=gen1_bid, status="VALIDATED"
        )
        == 6
    )

    gen1_row = await repo.get_index_build(
        build_id=gen1_bid, workspace_id=ws_id, user_id=uid
    )
    gen2_row = await repo.get_index_build(
        build_id=res.build_id, workspace_id=ws_id, user_id=uid
    )
    assert gen1_row is not None and gen1_row["state"] == "VALIDATED"
    assert gen2_row is not None and gen2_row["state"] == "ACTIVE"
    assert gen2_row["item_version_id"] == gen1_row["item_version_id"]
    assert gen2_row["manifest_json"]["source_revision_id"] == gen1_row["manifest_json"]["source_revision_id"]
    assert gen2_row["manifest_json"]["source_sha256"] == gen1_row["manifest_json"]["source_sha256"]
    assert gen2_row["embedding_fingerprint"] == gen2_fp.generation_fingerprint

    # Retriever: gen1 fails closed; gen2 retrieves cleanly!
    retriever_old = V2HybridRetriever(
        embedding_model=seeded["gen1_embedder"],
        vector_index=qdrant_store,
        evidence_store=repo,
        expected_embedding_fingerprint=gen1_fp,
    )
    with pytest.raises(EmbeddingCompatibilityError):
        await retriever_old.retrieve(
            workspace_id=ws_id, user_id=uid, query="SVC_002"
        )

    retriever_new = V2HybridRetriever(
        embedding_model=resumed_embedder,
        vector_index=qdrant_store,
        evidence_store=repo,
        expected_embedding_fingerprint=gen2_fp,
    )
    ok_res = await retriever_new.retrieve(
        workspace_id=ws_id, user_id=uid, query="SVC_002"
    )
    assert any("SVC_002" in c.exact_text for c in ok_res.candidates)


@pytest.mark.asyncio
async def test_pg_and_qdrant_reembed_fails_closed_on_quality_or_dimension_error_and_safe_rollback(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    seeded = await _seed_active_item(db_pool, qdrant_store, num_chunks=3)
    repo: KnowledgeEvidenceRepository = seeded["repo"]
    ws_id = seeded["workspace_id"]
    uid = seeded["user_id"]
    item_id = seeded["item_id"]
    gen1_bid = seeded["gen1_build_id"]
    gen1_fp: EmbeddingFingerprint = seeded["gen1_fp"]

    # 1) Bad vector dimension transitions new build to FAILED, leaving gen1 active!
    bad_dim_fp = EmbeddingFingerprint(
        provider="nvidia-nim",
        model="nvidia/nemotron-3.5-embed-1b",
        model_version="nvidia/nemotron-3.5-embed-1b@bad_dim",
        dimension=EMBEDDING_DIMENSION,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )
    bad_dim_runner = ReembedGenerationRunner(
        evidence_repo=repo,
        vector_index=qdrant_store,
        embedding_model=_ScriptedGenerationEmbedder(
            seed_salt="bad_dim", return_bad_dim_on_call=1
        ),
        target_fingerprint=bad_dim_fp,
    )
    with pytest.raises(ReembedError) as dim_exc:
        await bad_dim_runner.reembed_item(
            item_id=item_id, workspace_id=ws_id, user_id=uid
        )
    assert dim_exc.value.code == "VECTOR_DIMENSION_MISMATCH"
    assert dim_exc.value.build_id is not None
    failed_dim_row = await repo.get_index_build(
        build_id=dim_exc.value.build_id, workspace_id=ws_id, user_id=uid
    )
    assert failed_dim_row is not None and failed_dim_row["state"] == "FAILED"
    active_after_dim = await repo.get_active_index_build(
        item_id=item_id, workspace_id=ws_id, user_id=uid
    )
    assert active_after_dim is not None and active_after_dim["id"] == gen1_bid

    # 2) Failed dev_quality_validator transitions new build to FAILED, leaving gen1 active!
    bad_qual_fp = EmbeddingFingerprint(
        provider="nvidia-nim",
        model="nvidia/nemotron-3.5-embed-1b",
        model_version="nvidia/nemotron-3.5-embed-1b@bad_qual",
        dimension=EMBEDDING_DIMENSION,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )
    qual_runner = ReembedGenerationRunner(
        evidence_repo=repo,
        vector_index=qdrant_store,
        embedding_model=_ScriptedGenerationEmbedder(seed_salt="bad_qual"),
        target_fingerprint=bad_qual_fp,
        dev_quality_validator=lambda: False,
    )
    with pytest.raises(ReembedError) as qual_exc:
        await qual_runner.reembed_item(
            item_id=item_id, workspace_id=ws_id, user_id=uid
        )
    assert qual_exc.value.code == "DEV_QUALITY_VALIDATION_FAILED"
    assert qual_exc.value.build_id is not None
    failed_qual_row = await repo.get_index_build(
        build_id=qual_exc.value.build_id, workspace_id=ws_id, user_id=uid
    )
    assert failed_qual_row is not None and failed_qual_row["state"] == "FAILED"
    active_after_qual = await repo.get_active_index_build(
        item_id=item_id, workspace_id=ws_id, user_id=uid
    )
    assert active_after_qual is not None and active_after_qual["id"] == gen1_bid

    # 3) Valid gen2 activation, followed by safe rollback back to gen1!
    gen2_fp = EmbeddingFingerprint(
        provider="nvidia-nim",
        model="nvidia/nemotron-3.5-embed-1b",
        model_version="nvidia/nemotron-3.5-embed-1b@gen2",
        dimension=EMBEDDING_DIMENSION,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )
    gen2_runner = ReembedGenerationRunner(
        evidence_repo=repo,
        vector_index=qdrant_store,
        embedding_model=_ScriptedGenerationEmbedder(seed_salt="gen2"),
        target_fingerprint=gen2_fp,
    )
    gen2_res = await gen2_runner.reembed_item(
        item_id=item_id, workspace_id=ws_id, user_id=uid
    )
    assert gen2_res.activated is True

    rolled = await gen2_runner.rollback_generation(
        workspace_id=ws_id,
        user_id=uid,
        target_build_id=gen1_bid,
        expected_manifest_fingerprint=seeded["gen1_manifest_fingerprint"],
    )
    assert rolled["id"] == gen1_bid
    assert rolled["state"] == "ACTIVE"
    assert (
        await qdrant_store.count_build_points(
            workspace_id=ws_id, user_id=uid, build_id=gen1_bid, status="INDEXED"
        )
        == 4
    )

    retriever_gen1 = V2HybridRetriever(
        embedding_model=seeded["gen1_embedder"],
        vector_index=qdrant_store,
        evidence_store=repo,
        expected_embedding_fingerprint=gen1_fp,
    )
    res_after_rollback = await retriever_gen1.retrieve(
        workspace_id=ws_id, user_id=uid, query="SVC_001"
    )
    assert any("SVC_001" in c.exact_text for c in res_after_rollback.candidates)

    # 4) Rollback MUST refuse pre-correction/superseded build after a user correction revision is added!
    corr_text = "Correction: SVC_001 now runs on port 9999."
    await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=None,
        source_kind="correction",
        exact_text=corr_text,
        exact_sha256=compute_exact_source_sha256(corr_text),
        predecessor_revision_id=seeded["source_revision"]["id"],
        provenance_quality="user_correction",
    )
    with pytest.raises(UnsafeBuildRollbackError):
        await gen2_runner.rollback_generation(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=gen2_res.build_id,
        )

    # 5) Re-embed refuses deleted source revision!
    await repo.mark_source_revision_deleted(
        source_revision_id=seeded["source_revision"]["id"],
        workspace_id=ws_id,
        user_id=uid,
    )
    gen3_fp = EmbeddingFingerprint(
        provider="nvidia-nim",
        model="nvidia/nemotron-3.5-embed-1b",
        model_version="nvidia/nemotron-3.5-embed-1b@gen3",
        dimension=EMBEDDING_DIMENSION,
        passage_input_type="passage",
        query_input_type="query",
        normalization="l2",
    )
    gen3_runner = ReembedGenerationRunner(
        evidence_repo=repo,
        vector_index=qdrant_store,
        embedding_model=_ScriptedGenerationEmbedder(seed_salt="gen3"),
        target_fingerprint=gen3_fp,
    )
    with pytest.raises(ReembedError) as del_exc:
        await gen3_runner.reembed_item(
            item_id=item_id, workspace_id=ws_id, user_id=uid
        )
    assert del_exc.value.code == "SOURCE_REVISION_DELETED"
