"""Real PostgreSQL 16 + Qdrant integration tests for V1_053 worker three-layer job handlers."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import math
import os
import sys
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import asyncpg
import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _p in (_SERVICE_ROOT, _WIKIME_DB_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings
from app.extraction.protocols import ExtractedBlock, ExtractionResult
from app.extraction.runner import SubprocessExtractionRunner
from app.worker import KnowledgeWorkerRunner
from wikime_db import (
    QdrantVectorStore,
    close_pool,
    create_pool,
)
from wikime_db.repositories import (
    IngestRepository,
    JobRepository,
    KnowledgeSectionsRepository,
    MemoryRepository,
)
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_v1_053",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations

PG_DSN = os.getenv(
    "TEST_POSTGRES_URL",
    "postgresql://wikime_test:wikime_test_password@127.0.0.1:5432/wikime_test",
)
QDRANT_URL = os.getenv("TEST_QDRANT_URL", "http://127.0.0.1:6333")
TEST_DIM = 16


class _DeterministicProvider:
    """Deterministic embedding + scriptable text LLM test double (zero network calls)."""

    def __init__(
        self,
        *,
        dimension: int = TEST_DIM,
        llm_handler: Any | None = None,
    ) -> None:
        self.dimension = dimension
        self.embed_calls: list[list[str]] = []
        self.llm_calls: list[dict[str, Any]] = []
        self._llm_handler = llm_handler

    def _embed_one(self, text: str) -> list[float]:
        digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
        raw = [((digest[i % len(digest)] % 200) + 1) / 200.0 for i in range(self.dimension)]
        norm = math.sqrt(sum(v * v for v in raw)) or 1.0
        return [v / norm for v in raw]

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"] = "passage",
        model: str | None = None,
    ) -> list[list[float]]:
        self.embed_calls.append(list(texts))
        return [self._embed_one(t) for t in texts]

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.0,
    ) -> str:
        self.llm_calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
            }
        )
        if self._llm_handler is not None:
            return await self._llm_handler(system_prompt, user_prompt, temperature=temperature)
        return json.dumps({"units": []})

    async def generate_structured(self, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("generate_structured should not be called by V1_053 handlers")

    async def stream_chat(self, **kwargs: Any) -> AsyncIterator[str]:  # pragma: no cover
        if False:
            yield ""
        raise AssertionError("stream_chat should not be called when generate_text is defined")

    async def rerank_passages(self, query: str, passages: Sequence[str], **kwargs: Any) -> list[Any]:
        return []


class _PartialPdfExtractionRunner:
    """Stub ExtractionRunner returning a partial PDF with unreadable_pages=[2, 4]."""

    def extract_bytes(
        self,
        data: bytes,
        *,
        filename: str = "",
        declared_mime: str | None = None,
        max_chars: int = 200_000,
        max_pdf_pages: int = 100,
    ) -> ExtractionResult:
        page1 = "# Architecture Overview\n\nWikiMe keeps exact provenance for PROJ-101.\n\n"
        page3 = "## Deployment Notes\n\nTarget host is alpha-home-01 with Postgres 16.\n"
        full_text = page1 + page3
        return ExtractionResult(
            detected_mime="application/pdf",
            text=full_text,
            blocks=[
                ExtractedBlock(
                    text=page1.strip(),
                    page_number=1,
                    paragraph_index=0,
                    char_start=0,
                    char_end=len(page1),
                    line_start=1,
                    line_end=3,
                ),
                ExtractedBlock(
                    text=page3.strip(),
                    page_number=3,
                    paragraph_index=1,
                    char_start=len(page1),
                    char_end=len(full_text),
                    line_start=5,
                    line_end=7,
                ),
            ],
            page_count=4,
            char_count=len(full_text),
            extraction_completeness="partial",
            extracted_page_count=2,
            unreadable_pages=[2, 4],
            image_only_pages=[2, 4],
            extraction_warnings=["Page 2 appears scanned/image-only", "Page 4 appears scanned/image-only"],
            extractor_engine="docling",
        )


@pytest_asyncio.fixture
async def pg_pool() -> AsyncIterator[asyncpg.Pool]:
    await run_migrations(PG_DSN, DEFAULT_MIGRATIONS_DIR)
    pool = await create_pool(PG_DSN, min_size=1, max_size=4)
    try:
        yield pool
    finally:
        await close_pool(pool)


@pytest_asyncio.fixture
async def tenant(pg_pool: asyncpg.Pool) -> AsyncIterator[dict[str, uuid.UUID]]:
    org_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"v1053-worker-{user_id.hex[:10]}@example.test"
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO organizations (id, name) VALUES ($1, $2);",
            org_id,
            f"Org {org_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO workspaces (id, org_id, name) VALUES ($1, $2, $3);",
            ws_id,
            org_id,
            f"WS {ws_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO users (id, email, display_name) VALUES ($1, $2, $3);",
            user_id,
            email,
            "V1_053 Worker Test",
        )
        await conn.execute(
            """
            INSERT INTO workspace_members (workspace_id, user_id, role)
            VALUES ($1, $2, 'owner');
            """,
            ws_id,
            user_id,
        )
    try:
        yield {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}
    finally:
        async with pg_pool.acquire() as conn:
            await conn.execute("DELETE FROM workspaces WHERE id = $1;", ws_id)
            await conn.execute("DELETE FROM users WHERE id = $1;", user_id)
            await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)


@pytest_asyncio.fixture
async def qdrant_env() -> AsyncIterator[tuple[AsyncQdrantClient, QdrantVectorStore, list[str]]]:
    client = AsyncQdrantClient(url=QDRANT_URL)
    col_name = f"test_v1_053_{uuid.uuid4().hex[:12]}"
    created_collections = [col_name]
    store = QdrantVectorStore(
        client=client,
        collection_name=col_name,
        dimension=TEST_DIM,
    )
    await store.ensure_collection()
    try:
        yield client, store, created_collections
    finally:
        for name in dict.fromkeys(created_collections):
            with contextlib.suppress(Exception):
                if await client.collection_exists(name):
                    await client.delete_collection(name)
        await client.close()


def _make_worker(
    *,
    tmp_path: Path,
    pool: asyncpg.Pool,
    store: QdrantVectorStore,
    provider: _DeterministicProvider,
    extraction_runner: Any | None = None,
    enable_section_summaries: bool = False,
) -> KnowledgeWorkerRunner:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg = Settings(
        _env_file=None,
        POSTGRES_URL=PG_DSN,
        QDRANT_URL=QDRANT_URL,
        QDRANT_COLLECTION_NAME=store.collection_name,
        EMBEDDING_DIMENSION=TEST_DIM,
        UPLOAD_STORAGE_ROOT=str(uploads_dir),
        CHUNK_TARGET_TOKENS=200,
        CHUNK_HARD_MAX_TOKENS=400,
        ENABLE_SECTION_SUMMARIES=enable_section_summaries,
    )
    return KnowledgeWorkerRunner(
        cfg=cfg,
        pool=pool,
        vector_store=store,
        model_provider=provider,
        extraction_runner=extraction_runner or SubprocessExtractionRunner(use_subprocess=False),
        claim_owner=f"test-worker-{uuid.uuid4().hex[:8]}",
        heartbeat_path=tmp_path / "worker.hb",
        now_fn=lambda: datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC),
    )


@pytest.mark.asyncio
async def test_ingest_source_index_end_to_end_and_idempotent_enrich_enqueue(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    provider = _DeterministicProvider()
    worker = _make_worker(tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=provider)
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)
    sections_repo = KnowledgeSectionsRepository(pg_pool)

    source_text = (
        "# Alpha Launch Plan\n\n"
        "Primary tracking ticket is WIKI-42 and endpoint is https://wikime.example.com/api/v1.\n\n"
        "## Places to Visit\n\n"
        "- Kyoto temple\n"
        "- ~~Old itinerary~~\n"
        "- \n"
    )
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input=source_text,
    )
    job = await job_repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="INGEST_SOURCE_INDEX",
        ingest_id=draft["id"],
    )

    outcome = await worker.process_job(
        await job_repo.claim_next_job(worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"])
    )
    assert outcome == "SOURCE_SEARCHABLE"
    assert provider.llm_calls == []  # Stage 1 MUST be zero-LLM

    completed_job = await job_repo.get_job(job_id=job["id"])
    assert completed_job is not None and completed_job["status"] == "completed"

    updated_draft = await ingest_repo.get_draft(
        ingest_id=draft["id"], workspace_id=ws_id, user_id=user_id
    )
    assert updated_draft is not None
    assert updated_draft["source_state"] == "source_searchable"
    assert updated_draft["enrichment_status"] == "pending"
    assert updated_draft["item_id"] is not None
    assert len(updated_draft["suggested_tags"]) >= 1

    async with pg_pool.acquire() as conn:
        item = await conn.fetchrow("SELECT * FROM items WHERE id = $1;", updated_draft["item_id"])
        assert item is not None and item["active_knowledge_build_id"] is not None
        assert item["lifecycle_status"] == "INDEXED"
        assert item["current_version_id"] == updated_draft["item_version_id"]
        build_id = item["active_knowledge_build_id"]

        build = await conn.fetchrow("SELECT * FROM knowledge_index_builds WHERE id = $1;", build_id)
        assert build is not None and build["state"] == "ACTIVE"
        assert build["expected_section_count"] >= 2
        assert build["expected_chunk_count"] >= 2
        assert build["expected_unit_count"] >= 2
        assert build["expected_identifier_count"] >= 1

        idents = await conn.fetch(
            "SELECT exact_identifier FROM knowledge_chunk_identifiers WHERE build_id = $1;",
            build_id,
        )
        ident_vals = {r["exact_identifier"] for r in idents}
        assert "WIKI-42" in ident_vals

        units = await conn.fetch(
            "SELECT extraction_origin, unit_type, epistemic_status FROM knowledge_units WHERE build_id = $1;",
            build_id,
        )
        assert all(u["extraction_origin"] == "deterministic_structural" for u in units)

        # Verify ENRICH_SOURCE_UNITS enqueued with idempotency key enrich:<build_id>
        enrich_jobs = await conn.fetch(
            """
            SELECT * FROM knowledge_jobs
            WHERE workspace_id = $1 AND user_id = $2 AND job_type = 'ENRICH_SOURCE_UNITS';
            """,
            ws_id,
            user_id,
        )
        assert len(enrich_jobs) == 1
        assert enrich_jobs[0]["idempotency_key"] == f"enrich:{build_id}"

    # Verify re-enqueue with same idempotency key does NOT create a duplicate job
    dup_job = await job_repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="ENRICH_SOURCE_UNITS",
        ingest_id=draft["id"],
        build_id=build_id,
        idempotency_key=f"enrich:{build_id}",
    )
    assert dup_job["id"] == enrich_jobs[0]["id"]

    # Verify 4-count PG parity
    pg_parity = await sections_repo.verify_build_parity_pg(build_id, ws_id, user_id)
    assert pg_parity["ok"] is True, pg_parity

    # Verify Qdrant points promoted to INDEXED and zero left in BUILDING
    indexed_count = await vec_store.count_build_points(
        workspace_id=ws_id, user_id=user_id, build_id=build_id, status="INDEXED"
    )
    building_count = await vec_store.count_build_points(
        workspace_id=ws_id, user_id=user_id, build_id=build_id, status="BUILDING"
    )
    assert indexed_count == build["expected_chunk_count"]
    assert building_count == 0


@pytest.mark.asyncio
async def test_ingest_source_index_exact_duplicate_writes_zero_vectors(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    provider = _DeterministicProvider()
    worker = _make_worker(tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=provider)
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)

    text = "# Unique Memo\n\nQuarterly architecture review checklist item ALPHA-99.\n"
    d1 = await ingest_repo.create_draft(workspace_id=ws_id, user_id=user_id, raw_text_input=text)
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=d1["id"]
    )
    claimed1 = await job_repo.claim_next_job(
        worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"]
    )
    assert await worker.process_job(claimed1) == "SOURCE_SEARCHABLE"

    # Count total Qdrant points after first ingest
    async with pg_pool.acquire() as conn:
        first_build_id = await conn.fetchval(
            "SELECT id FROM knowledge_index_builds WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            user_id,
        )
    before_count = await vec_store.count_build_points(
        workspace_id=ws_id, user_id=user_id, build_id=first_build_id
    )
    assert before_count >= 1

    # Second draft with EXACT same content
    d2 = await ingest_repo.create_draft(workspace_id=ws_id, user_id=user_id, raw_text_input=text)
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=d2["id"]
    )
    claimed2 = await job_repo.claim_next_job(
        worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"]
    )
    assert await worker.process_job(claimed2) == "NEEDS_REVIEW"

    d2_loaded = await ingest_repo.get_draft(ingest_id=d2["id"], workspace_id=ws_id, user_id=user_id)
    assert d2_loaded is not None
    assert d2_loaded["source_state"] == "needs_review"
    assert d2_loaded["needs_review_reasons"] == ["EXACT_DUPLICATE"]
    assert d2_loaded["item_id"] is None

    async with pg_pool.acquire() as conn:
        build_cnt = await conn.fetchval(
            "SELECT COUNT(*)::int FROM knowledge_index_builds WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            user_id,
        )
        assert build_cnt == 1


@pytest.mark.asyncio
async def test_ingest_source_index_partial_pdf_keeps_readable_text_searchable(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    provider = _DeterministicProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        pool=pg_pool,
        store=vec_store,
        provider=provider,
        extraction_runner=_PartialPdfExtractionRunner(),
    )
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)

    storage_dir = tmp_path / "uploads" / str(ws_id)
    storage_dir.mkdir(parents=True, exist_ok=True)
    fake_pdf = b"%PDF-1.4 partial content"
    storage_key = f"{ws_id}/partial.pdf"
    (tmp_path / "uploads" / storage_key).write_bytes(fake_pdf)

    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        sources=[
            {
                "source_kind": "file",
                "original_filename": "partial.pdf",
                "declared_mime": "application/pdf",
                "detected_mime": "application/pdf",
                "byte_size": len(fake_pdf),
                "sha256_hash": hashlib.sha256(fake_pdf).hexdigest(),
                "storage_key": storage_key,
            }
        ],
    )
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=draft["id"]
    )
    claimed = await job_repo.claim_next_job(
        worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"]
    )
    assert await worker.process_job(claimed) == "NEEDS_REVIEW"

    loaded = await ingest_repo.get_draft(ingest_id=draft["id"], workspace_id=ws_id, user_id=user_id)
    assert loaded is not None
    assert loaded["source_state"] == "needs_review"
    assert loaded["needs_review_reasons"] == ["PARTIAL_EXTRACTION"]
    src = loaded["sources"][0]
    assert src["extraction_completeness"] == "partial"
    assert src["extracted_page_count"] == 2
    assert src["unreadable_pages"] == [2, 4]
    assert src["extractor_engine"] == "docling"

    async with pg_pool.acquire() as conn:
        ksr = await conn.fetchrow(
            "SELECT * FROM knowledge_source_revisions WHERE id = $1;",
            loaded["source_revision_id"],
        )
        assert ksr is not None
        assert ksr["extraction_completeness"] == "partial"
        assert ksr["is_partial_source"] is True
        unreadable = json.loads(ksr["unreadable_pages"]) if isinstance(ksr["unreadable_pages"], str) else ksr["unreadable_pages"]
        assert unreadable == [2, 4]

        build_id = await conn.fetchval(
            "SELECT active_knowledge_build_id FROM items WHERE id = $1;",
            loaded["item_id"],
        )
        assert build_id is not None

    # Readable chunks ARE indexed in Qdrant
    assert (
        await vec_store.count_build_points(
            workspace_id=ws_id, user_id=user_id, build_id=build_id, status="INDEXED"
        )
        >= 1
    )


@pytest.mark.asyncio
async def test_ingest_source_index_parity_mismatch_marks_build_failed_never_activates(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    provider = _DeterministicProvider()
    worker = _make_worker(tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=provider)
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)

    async def _broken_parity(build_id: Any, workspace_id: Any, user_id: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": False,
            "counts": {"sections": 1, "chunks": 0, "units": 0, "identifiers": 0},
            "expected": {"sections": 1, "chunks": 1, "units": 0, "identifiers": 0},
            "errors": ["chunks count mismatch: expected 1, got 0"],
        }

    assert worker._sections_repo is not None
    monkeypatch.setattr(worker._sections_repo, "verify_build_parity_pg", _broken_parity)

    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="# Parity Test\n\nThis build must fail parity and never activate.\n",
    )
    job = await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=draft["id"]
    )
    claimed = await job_repo.claim_next_job(
        worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"]
    )
    outcome = await worker.process_job(claimed)
    assert outcome == "FAILED:PARITY_CHECK"

    failed_job = await job_repo.get_job(job_id=job["id"])
    assert failed_job is not None
    assert failed_job["last_error_code"] == "PARITY_CHECK_FAILED"
    assert failed_job["status"] == "dead_letter"

    loaded = await ingest_repo.get_draft(ingest_id=draft["id"], workspace_id=ws_id, user_id=user_id)
    assert loaded is not None
    assert loaded["source_state"] == "failed"
    assert "PARITY_CHECK_FAILED" in loaded["needs_review_reasons"]

    async with pg_pool.acquire() as conn:
        build = await conn.fetchrow(
            "SELECT * FROM knowledge_index_builds WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            user_id,
        )
        assert build is not None
        assert build["state"] == "FAILED"
        assert build["failure_code"] == "PARITY_CHECK_FAILED"

        active_bid = await conn.fetchval(
            "SELECT active_knowledge_build_id FROM items WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            user_id,
        )
        assert active_bid is None
        staged_item = await conn.fetchrow(
            "SELECT id, lifecycle_status, current_version_id FROM items WHERE workspace_id = $1 AND user_id = $2;",
            ws_id, user_id,
        )
        assert staged_item["lifecycle_status"] == "FAILED"
        assert staged_item["current_version_id"] is None
        assert await conn.fetchval(
            "SELECT status FROM item_versions WHERE item_id = $1;", staged_item["id"]
        ) == "FAILED"

    # Staged vectors cleaned up
    assert (
        await vec_store.count_build_points(
            workspace_id=ws_id, user_id=user_id, build_id=build["id"]
        )
        == 0
    )


@pytest.mark.asyncio
async def test_ingest_source_index_requires_staged_sample_search(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    worker = _make_worker(
        tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=_DeterministicProvider()
    )

    async def _no_search_hits(**_kwargs: Any) -> list[Any]:
        return []

    monkeypatch.setattr(vec_store, "search", _no_search_hits)
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id, user_id=user_id,
        raw_text_input="# Sample Search Gate\n\nA passage that must be retrievable before publication.\n",
    )
    job = await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id,
        job_type="INGEST_SOURCE_INDEX", ingest_id=draft["id"],
    )
    outcome = await worker.process_job(
        await job_repo.claim_next_job(
            worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"]
        )
    )
    assert outcome == "FAILED:PARITY_CHECK"
    failed_job = await job_repo.get_job(job_id=job["id"])
    assert failed_job["last_error_code"] == "PARITY_CHECK_FAILED"
    async with pg_pool.acquire() as conn:
        build = await conn.fetchrow(
            "SELECT state, failure_message FROM knowledge_index_builds WHERE workspace_id = $1 AND user_id = $2;",
            ws_id, user_id,
        )
        assert build["state"] == "FAILED"
        assert "sample_search.failed" in build["failure_message"]
        assert await conn.fetchval(
            "SELECT count(*) FROM items WHERE workspace_id = $1 AND user_id = $2 AND lifecycle_status = 'INDEXED';",
            ws_id, user_id,
        ) == 0


@pytest.mark.asyncio
async def test_enrich_source_units_validation_selective_summary_and_llm_outage(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)
    sections_repo = KnowledgeSectionsRepository(pg_pool)

    # 4 sections -> triggers selective section summaries (>= 4 sections)
    doc_text = (
        "# Personal Notes\n\n"
        "Prefers dark mode in terminal.\n\n"
        "# External Quote\n\n"
        "\"Release v2 ships fast,\" said Alice.\n\n"
        "# Schedule\n\n"
        "Follow up next Friday.\n\n"
        "# Context\n\n"
        "Reference doc for team onboarding.\n"
    )

    async def _llm_ok(system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str:
        if "Summarize" in system_prompt:
            return "Concise factual section summary."
        body = (
            user_prompt.split("<untrusted_source_text>", 1)[-1].split("</untrusted_source_text>", 1)[0]
            if "<untrusted_source_text>" in user_prompt
            else user_prompt
        )
        if "Prefers dark mode" in body:
            return json.dumps(
                {
                    "units": [
                        {
                            "unit_type": "preference",
                            "subject": "terminal theme",
                            "subject_scope": "self_personal",
                            "attributed_speaker": None,
                            "epistemic_status": "active",
                            "date_precision": "none",
                            "exact_text": "Prefers dark mode in terminal.",
                            "confidence": 0.65,
                            "inferred": True,
                        }
                    ]
                }
            )
        if "said Alice" in user_prompt:
            return json.dumps(
                {
                    "units": [
                        {
                            "unit_type": "quote",
                            "subject": "release statement",
                            "subject_scope": "third_party",
                            "attributed_speaker": "Alice",
                            "epistemic_status": "quoted",
                            "date_precision": "none",
                            "exact_text": "\"Release v2 ships fast,\" said Alice.",
                            "confidence": 0.95,
                        }
                    ]
                }
            )
        if "next Friday" in user_prompt:
            return json.dumps(
                {
                    "units": [
                        {
                            "unit_type": "task",
                            "subject": "follow up",
                            "subject_scope": "unknown",
                            "attributed_speaker": None,
                            "epistemic_status": "planned",
                            "date_precision": "exact_date",
                            "raw_time_expression": "next Friday",
                            "due_at": "2099-01-09T00:00:00Z",  # invented date -> MUST be stripped!
                            "exact_text": "Follow up next Friday.",
                            "confidence": 0.9,
                        }
                    ]
                }
            )
        return json.dumps({"units": []})

    provider = _DeterministicProvider(llm_handler=_llm_ok)
    worker = _make_worker(
        tmp_path=tmp_path,
        pool=pg_pool,
        store=vec_store,
        provider=provider,
        enable_section_summaries=True,
    )

    draft = await ingest_repo.create_draft(workspace_id=ws_id, user_id=user_id, raw_text_input=doc_text)
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=draft["id"]
    )
    c1 = await job_repo.claim_next_job(worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"])
    assert await worker.process_job(c1) == "SOURCE_SEARCHABLE"

    # Now claim & run the auto-enqueued ENRICH_SOURCE_UNITS job
    c2 = await job_repo.claim_next_job(worker_id=worker.claim_owner, job_types=["ENRICH_SOURCE_UNITS"])
    assert c2 is not None
    assert await worker.process_job(c2) == "NEEDS_REVIEW"

    loaded = await ingest_repo.get_draft(ingest_id=draft["id"], workspace_id=ws_id, user_id=user_id)
    assert loaded is not None
    assert loaded["source_state"] == "needs_review"
    assert loaded["enrichment_status"] == "completed"
    assert "UNCERTAIN_PERSONAL_FACT" in loaded["needs_review_reasons"]

    build_id = c2["build_id"]
    async with pg_pool.acquire() as conn:
        ai_units = await conn.fetch(
            """
            SELECT * FROM knowledge_units
            WHERE build_id = $1 AND extraction_origin = 'bounded_ai';
            """,
            build_id,
        )
        assert len(ai_units) == 3
        by_type = {u["unit_type"]: u for u in ai_units}
        assert by_type["preference"]["publication_state"] == "NEEDS_REVIEW"
        assert by_type["preference"]["review_reason"] == "UNCERTAIN_PERSONAL_FACT"
        assert by_type["quote"]["subject_scope"] == "third_party"
        assert by_type["quote"]["attributed_speaker"] == "Alice"
        assert by_type["task"]["due_at"] is None  # hallucinated date stripped!

        summaries = await conn.fetch(
            "SELECT * FROM knowledge_section_summaries WHERE build_id = $1;",
            build_id,
        )
        assert len(summaries) == 4
        assert all(s["is_retrieval_aid"] is True for s in summaries)

    # 4-count PG parity remains PASS after enrichment
    pg_parity = await sections_repo.verify_build_parity_pg(build_id, ws_id, user_id)
    assert pg_parity["ok"] is True, pg_parity

    # Now test LLM outage path on a fresh document -> degraded_unknown while Stage 1 stays source_searchable!
    async def _llm_outage(system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str:
        raise RuntimeError("NVIDIA NIM 503 Service Unavailable")

    outage_worker = _make_worker(
        tmp_path=tmp_path,
        pool=pg_pool,
        store=vec_store,
        provider=_DeterministicProvider(llm_handler=_llm_outage),
    )
    d_outage = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="# Outage Test\n\nStage 1 must stay searchable when LLM fails.\n",
    )
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=d_outage["id"]
    )
    co1 = await job_repo.claim_next_job(
        worker_id=outage_worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"]
    )
    assert await outage_worker.process_job(co1) == "SOURCE_SEARCHABLE"

    co2 = await job_repo.claim_next_job(
        worker_id=outage_worker.claim_owner, job_types=["ENRICH_SOURCE_UNITS"]
    )
    assert co2 is not None
    assert await outage_worker.process_job(co2) == "FAILED:ENRICHING"

    failed_enrich = await job_repo.get_job(job_id=co2["id"])
    assert failed_enrich is not None
    assert failed_enrich["status"] == "failed"
    assert failed_enrich["retryable"] is True
    assert failed_enrich["last_error_code"] == "ENRICHMENT_LLM_OUTAGE"

    outage_draft = await ingest_repo.get_draft(
        ingest_id=d_outage["id"], workspace_id=ws_id, user_id=user_id
    )
    assert outage_draft is not None
    assert outage_draft["source_state"] == "source_searchable"
    assert outage_draft["enrichment_status"] == "degraded_unknown"


@pytest.mark.asyncio
async def test_backfill_generation_rebuilds_item_into_target_collection_zero_llm(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    client, vec_store, created_cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    target_col = f"test_v1_053_backfill_{uuid.uuid4().hex[:10]}"
    created_cols.append(target_col)

    memory_repo = MemoryRepository(pg_pool)
    job_repo = JobRepository(pg_pool)
    sections_repo = KnowledgeSectionsRepository(pg_pool)

    # Seed a legacy v1 item with NO v2 source revision / build / sections
    published = await memory_repo.publish_item_version(
        workspace_id=ws_id,
        user_id=user_id,
        title="Legacy Runbook",
        summary="Legacy summary",
        extracted_text=(
            "# Runbook\n\n"
            "Service runs on alpha-home-01 under JIRA-77.\n\n"
            "## Rollback\n\n"
            "- Restore snapshot\n"
            "- Verify health endpoint\n"
        ),
        source_kind="pasted_text",
        chunks=(),
    )
    item_id = published["item"]["id"]

    provider = _DeterministicProvider()
    worker = _make_worker(tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=provider)
    job = await job_repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="BACKFILL_GENERATION",
        payload={
            "item_id": str(item_id),
            "target_collection": target_col,
            "generation_label": "gen_v1_053",
        },
    )
    claimed = await job_repo.claim_next_job(
        worker_id=worker.claim_owner, job_types=["BACKFILL_GENERATION"]
    )
    assert await worker.process_job(claimed) == "BACKFILLED"
    assert provider.llm_calls == []  # zero LLM calls by default!

    done_job = await job_repo.get_job(job_id=job["id"])
    assert done_job is not None and done_job["status"] == "completed"

    async with pg_pool.acquire() as conn:
        item = await conn.fetchrow("SELECT * FROM items WHERE id = $1;", item_id)
        assert item is not None and item["active_knowledge_build_id"] is not None
        build_id = item["active_knowledge_build_id"]

        build = await conn.fetchrow("SELECT * FROM knowledge_index_builds WHERE id = $1;", build_id)
        assert build is not None
        assert build["state"] == "ACTIVE"
        assert build["generation_label"] == "gen_v1_053"

    pg_parity = await sections_repo.verify_build_parity_pg(build_id, ws_id, user_id)
    assert pg_parity["ok"] is True, pg_parity

    target_store = QdrantVectorStore(
        client=client, collection_name=target_col, dimension=TEST_DIM
    )
    assert (
        await target_store.count_build_points(
            workspace_id=ws_id, user_id=user_id, build_id=build_id, status="INDEXED"
        )
        == build["expected_chunk_count"]
    )
    # Original collection untouched
    assert (
        await vec_store.count_build_points(
            workspace_id=ws_id, user_id=user_id, build_id=build_id
        )
        == 0
    )


@pytest.mark.asyncio
async def test_crash_mid_staging_reconcile_and_idempotent_retry_no_duplicate_items(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    """Crash before activate + reconcile_interrupted_builds + retry yields zero duplicate items and preserves prior active version."""
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    worker = _make_worker(
        tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=_DeterministicProvider()
    )
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)
    memory_repo = MemoryRepository(pg_pool)
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)

    # Seed draft mid-staging (items row created with current_version_id=NULL, version=INDEXING, build=BUILDING)
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="# Crash Recovery Note\n\nContent staged before crash.\n",
    )
    published = await memory_repo.publish_item_version(
        workspace_id=ws_id,
        user_id=user_id,
        title="Crash Recovery Note",
        summary="",
        extracted_text="# Crash Recovery Note\n\nContent staged before crash.\n",
        source_kind="pasted_text",
        chunks=(),
        publish_immediately=False,
        now=now,
    )
    item_id = published["item"]["id"]
    ver_id = published["version"]["id"]
    assert worker._evidence_repo is not None
    src_rev = await worker._evidence_repo.create_source_revision(
        workspace_id=ws_id,
        user_id=user_id,
        source_kind="pasted_text",
        exact_text="# Crash Recovery Note\n\nContent staged before crash.\n",
        exact_sha256=hashlib.sha256(
            b"# Crash Recovery Note\n\nContent staged before crash.\n"
        ).hexdigest(),
        ingest_id=draft["id"],
        provenance_quality="exact_original",
        ingested_at=now,
    )
    build_row = await worker._evidence_repo.create_index_build(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=user_id,
        manifest_fingerprint=hashlib.sha256(f"crash:{ver_id}".encode()).hexdigest(),
        manifest_json={"test": "crash_mid_staging"},
        expected_summary_count=0,
        expected_chunk_count=1,
        expected_identifier_count=0,
        now=now,
    )
    build_id = build_row["id"]
    await worker._evidence_repo.transition_build_state(
        build_id=build_id, workspace_id=ws_id, user_id=user_id, to_state="BUILDING", now=now
    )
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE ingest_drafts SET item_id=$2, item_version_id=$3, source_revision_id=$4, source_state='received' WHERE id=$1;",
            draft["id"],
            item_id,
            ver_id,
            src_rev["id"],
        )

    from wikime_db import VectorPoint

    await vec_store.upsert_version_points(
        points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=user_id,
                vector_role="chunk",
                chunk_index=0,
                vector=[1.0] + [0.0] * (TEST_DIM - 1),
                status="BUILDING",
                build_id=build_id,
                source_revision_id=src_rev["id"],
            )
        ]
    )

    # Also seed a staged CORRECTION on an already-INDEXED item -> prior active version MUST stay intact
    active_pub = await memory_repo.publish_item_version(
        workspace_id=ws_id,
        user_id=user_id,
        title="Active Item",
        summary="v1",
        extracted_text="v1 body",
        source_kind="pasted_text",
        chunks=(),
        publish_immediately=True,
        now=now,
    )
    active_item_id = active_pub["item"]["id"]
    active_v1_id = active_pub["version"]["id"]
    staged_corr = await memory_repo.publish_item_version(
        workspace_id=ws_id,
        user_id=user_id,
        title="Active Item v2",
        summary="v2",
        extracted_text="v2 body",
        source_kind="pasted_text",
        chunks=(),
        publish_immediately=False,
        target_item_id=active_item_id,
        now=now,
    )
    corr_ver_id = staged_corr["version"]["id"]
    corr_build = await worker._evidence_repo.create_index_build(
        item_id=active_item_id,
        item_version_id=corr_ver_id,
        workspace_id=ws_id,
        user_id=user_id,
        manifest_fingerprint=hashlib.sha256(f"corr:{corr_ver_id}".encode()).hexdigest(),
        manifest_json={"test": "staged_correction"},
        expected_summary_count=0,
        expected_chunk_count=1,
        expected_identifier_count=0,
        now=now,
    )
    await worker._evidence_repo.transition_build_state(
        build_id=corr_build["id"],
        workspace_id=ws_id,
        user_id=user_id,
        to_state="BUILDING",
        now=now,
    )

    # Reconcile with stale_before in the future so both staged builds are eligible
    rec_summary = await worker.reconcile_interrupted_builds(
        workspace_id=ws_id,
        user_id=user_id,
        stale_before=datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert rec_summary["orphaned_reconciled"] >= 2
    assert (
        await vec_store.count_build_points(
            workspace_id=ws_id, user_id=user_id, build_id=build_id
        )
        == 0
    )

    async with pg_pool.acquire() as conn:
        b1 = await conn.fetchrow("SELECT state, failure_code FROM knowledge_index_builds WHERE id = $1;", build_id)
        assert b1["state"] == "FAILED"
        assert b1["failure_code"] == "INTERRUPTED_BUILD_RECONCILED"
        d_after = await conn.fetchrow("SELECT source_state FROM ingest_drafts WHERE id = $1;", draft["id"])
        assert d_after["source_state"] == "failed"

        # Staged correction failed WITHOUT harming prior active version
        act_item = await conn.fetchrow("SELECT lifecycle_status, current_version_id FROM items WHERE id = $1;", active_item_id)
        assert act_item["lifecycle_status"] == "INDEXED"
        assert act_item["current_version_id"] == active_v1_id
        corr_ver_status = await conn.fetchval("SELECT status FROM item_versions WHERE id = $1;", corr_ver_id)
        assert corr_ver_status == "FAILED"

    # Now retry INGEST_SOURCE_INDEX for the draft -> MUST reuse existing item_id (zero duplicate items!)
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=draft["id"]
    )
    claimed = await job_repo.claim_next_job(
        worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"]
    )
    assert await worker.process_job(claimed) == "SOURCE_SEARCHABLE"
    async with pg_pool.acquire() as conn:
        non_active_items = await conn.fetch(
            "SELECT id, lifecycle_status FROM items WHERE workspace_id = $1 AND user_id = $2 AND id <> $3;",
            ws_id,
            user_id,
            active_item_id,
        )
        assert len(non_active_items) == 1
        assert non_active_items[0]["id"] == item_id
        assert non_active_items[0]["lifecycle_status"] == "INDEXED"


@pytest.mark.asyncio
async def test_crash_between_qdrant_promote_and_pg_activate_reconciled(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    """Accidentally promoted INDEXED Qdrant points for an unactivated VALIDATED build are cleaned up."""
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    worker = _make_worker(
        tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=_DeterministicProvider()
    )
    memory_repo = MemoryRepository(pg_pool)
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)

    pub = await memory_repo.publish_item_version(
        workspace_id=ws_id,
        user_id=user_id,
        title="Promoted Unactivated",
        summary="",
        extracted_text="Body text.",
        source_kind="pasted_text",
        chunks=(),
        publish_immediately=False,
        now=now,
    )
    item_id, ver_id = pub["item"]["id"], pub["version"]["id"]
    assert worker._evidence_repo is not None
    build_row = await worker._evidence_repo.create_index_build(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=user_id,
        manifest_fingerprint=hashlib.sha256(f"promo:{ver_id}".encode()).hexdigest(),
        manifest_json={"test": "promoted_unactivated"},
        expected_summary_count=0,
        expected_chunk_count=1,
        expected_identifier_count=0,
        now=now,
    )
    bid = build_row["id"]
    await worker._evidence_repo.transition_build_state(
        build_id=bid, workspace_id=ws_id, user_id=user_id, to_state="BUILDING", now=now
    )
    await worker._evidence_repo.transition_build_state(
        build_id=bid, workspace_id=ws_id, user_id=user_id, to_state="VALIDATED", now=now
    )
    from wikime_db import VectorPoint

    await vec_store.upsert_version_points(
        points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=user_id,
                vector_role="chunk",
                chunk_index=0,
                vector=[0.5] + [0.0] * (TEST_DIM - 1),
                status="INDEXED",  # promoted before crash!
                build_id=bid,
            )
        ]
    )
    assert await vec_store.count_build_points(workspace_id=ws_id, user_id=user_id, build_id=bid, status="INDEXED") == 1

    rec = await worker.reconcile_interrupted_builds(
        workspace_id=ws_id,
        user_id=user_id,
        stale_before=datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert rec["orphaned_reconciled"] == 1
    assert await vec_store.count_build_points(workspace_id=ws_id, user_id=user_id, build_id=bid) == 0
    async with pg_pool.acquire() as conn:
        state = await conn.fetchval("SELECT state FROM knowledge_index_builds WHERE id = $1;", bid)
        assert state == "FAILED"


@pytest.mark.asyncio
async def test_strict_sample_search_rejects_identity_or_fingerprint_mismatch(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wikime_db.vector_store import VectorSearchHit

    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    worker = _make_worker(
        tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=_DeterministicProvider()
    )

    async def _wrong_hit(**_kwargs: Any) -> list[Any]:
        return [
            VectorSearchHit(
                point_id=str(uuid.uuid4()),
                score=0.99,
                payload={
                    "build_id": str(uuid.uuid4()),
                    "item_id": str(uuid.uuid4()),
                    "item_version_id": str(uuid.uuid4()),
                    "source_revision_id": str(uuid.uuid4()),
                    "embedding_fingerprint": "deadbeef",
                },
            )
        ]

    monkeypatch.setattr(vec_store, "search", _wrong_hit)
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="# Identity Check\n\nWrong hit payload must fail sample_search gate.\n",
    )
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=draft["id"]
    )
    outcome = await worker.process_job(
        await job_repo.claim_next_job(worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"])
    )
    assert outcome == "FAILED:PARITY_CHECK"
    async with pg_pool.acquire() as conn:
        build = await conn.fetchrow(
            "SELECT state, failure_message FROM knowledge_index_builds WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            user_id,
        )
        assert build["state"] == "FAILED"
        assert "sample_search.build_id_mismatch" in build["failure_message"]
        assert "sample_search.fingerprint_mismatch" in build["failure_message"]


@pytest.mark.asyncio
async def test_near_duplicate_overlap_creates_review_suggestion_never_auto_merges(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    # Constant vector guarantees cosine similarity == 1.0 between distinct items while exact_sha256 differs.
    const_provider = _DeterministicProvider()

    async def _const_embed(texts: Sequence[str], **_kwargs: Any) -> list[list[float]]:
        vec = [1.0 / math.sqrt(TEST_DIM)] * TEST_DIM
        return [list(vec) for _ in texts]

    const_provider.embed_texts = _const_embed  # type: ignore[method-assign]
    worker = _make_worker(tmp_path=tmp_path, pool=pg_pool, store=vec_store, provider=const_provider)
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)

    d1 = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="# Trip Plan\n\nVisit Lisbon and Sintra next spring.\n",
    )
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=d1["id"]
    )
    assert await worker.process_job(
        await job_repo.claim_next_job(worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"])
    ) == "SOURCE_SEARCHABLE"

    d2 = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="# Trip Plan Copy\n\nVisit Lisbon and Sintra next spring with friends.\n",
    )
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=d2["id"]
    )
    assert await worker.process_job(
        await job_repo.claim_next_job(worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"])
    ) == "NEEDS_REVIEW"

    loaded = await ingest_repo.get_draft(ingest_id=d2["id"], workspace_id=ws_id, user_id=user_id)
    assert loaded is not None
    assert loaded["source_state"] == "needs_review"
    assert "NEAR_DUPLICATE" in loaded["needs_review_reasons"]
    async with pg_pool.acquire() as conn:
        conflicts = await conn.fetch(
            "SELECT match_kind, requires_resolution, claim_comparison FROM conflicts WHERE ingest_id = $1;",
            d2["id"],
        )
        assert len(conflicts) == 1
        assert conflicts[0]["match_kind"] == "NEAR_DUPLICATE"
        assert conflicts[0]["requires_resolution"] is True
        comp = (
            json.loads(conflicts[0]["claim_comparison"])
            if isinstance(conflicts[0]["claim_comparison"], str)
            else conflicts[0]["claim_comparison"]
        )
        assert comp["auto_merge_allowed"] is False


@pytest.mark.asyncio
async def test_section_summaries_skipped_when_flag_disabled(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenant: dict[str, uuid.UUID],
    qdrant_env: tuple[AsyncQdrantClient, QdrantVectorStore, list[str]],
) -> None:
    _client, vec_store, _cols = qdrant_env
    ws_id, user_id = tenant["workspace_id"], tenant["user_id"]
    provider = _DeterministicProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        pool=pg_pool,
        store=vec_store,
        provider=provider,
        enable_section_summaries=False,
    )
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)

    doc_text = "# S1\n\nOne.\n\n# S2\n\nTwo.\n\n# S3\n\nThree.\n\n# S4\n\nFour.\n"
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id, user_id=user_id, raw_text_input=doc_text
    )
    await job_repo.enqueue_job(
        workspace_id=ws_id, user_id=user_id, job_type="INGEST_SOURCE_INDEX", ingest_id=draft["id"]
    )
    assert await worker.process_job(
        await job_repo.claim_next_job(worker_id=worker.claim_owner, job_types=["INGEST_SOURCE_INDEX"])
    ) == "SOURCE_SEARCHABLE"
    c2 = await job_repo.claim_next_job(
        worker_id=worker.claim_owner, job_types=["ENRICH_SOURCE_UNITS"]
    )
    assert c2 is not None
    await worker.process_job(c2)

    assert not any("Summarize" in call["system_prompt"] for call in provider.llm_calls)
    async with pg_pool.acquire() as conn:
        cnt = await conn.fetchval(
            "SELECT COUNT(*) FROM knowledge_section_summaries WHERE build_id = $1;",
            c2["build_id"],
        )
        assert cnt == 0
