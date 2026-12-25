"""Real FastAPI backend-to-worker handoff integration tests for V1_053.

Exercises the real boundary between:
- ``wikime-backend`` ``POST /api/v1/ingest`` (multipart batch upload, magic-byte
  partial rejection, ``Idempotency-Key`` replay, shared ``UPLOAD_STORAGE_ROOT``,
  ``ingest_batches`` / ``ingest_drafts`` / ``upload_sources`` / ``knowledge_jobs``), and
- ``wikime-ai`` ``KnowledgeWorkerRunner.run_once()`` (``INGEST_SOURCE_INDEX`` Stage 1
  zero-LLM indexing, PG + Qdrant ``vector_role="chunk"`` parity, ``ENRICH_SOURCE_UNITS``
  Stage 2 bounded enrichment with deterministic fake LLM, and per-source failure
  isolation).

Safety:
- Skips cleanly when ``POSTGRES_URL`` or ``QDRANT_URL`` is unset (also accepts
  ``TEST_POSTGRES_URL`` / ``TEST_QDRANT_URL`` fallback).
- Refuses to run against cloud URLs (``neon.tech``, ``qdrant.io``).
- Uses an isolated ``tmp_path`` upload root, synthetic tenant, and unique Qdrant
  collection, cleaning everything up on teardown.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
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
from httpx import ASGITransport, AsyncClient
from qdrant_client import AsyncQdrantClient

_TESTS_DIR = Path(__file__).resolve().parent
_AI_ROOT = _TESTS_DIR.parent
_SERVICES_ROOT = _AI_ROOT.parent
_BACKEND_ROOT = _SERVICES_ROOT / "wikime-backend"
_WIKIME_DB_ROOT = _SERVICES_ROOT / "wikime-db"
for _p in (_AI_ROOT, _WIKIME_DB_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings as AiSettings
from app.extraction.runner import SubprocessExtractionRunner
from app.nvidia.schemas import RerankResult
from app.publication.index_publisher import ParityCheckError
from app.worker import KnowledgeWorkerRunner
from wikime_db import (
    QdrantVectorStore,
    close_pool,
    compute_exact_source_sha256,
    create_pool,
)
from wikime_db.repositories import (
    IngestRepository,
    JobRepository,
    KnowledgeSectionsRepository,
)
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_v1_053_handoff",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations

PG_DSN = (os.getenv("POSTGRES_URL") or os.getenv("TEST_POSTGRES_URL") or "").strip()
QDRANT_URL = (os.getenv("QDRANT_URL") or os.getenv("TEST_QDRANT_URL") or "").strip()
TEST_DIM = 16

_CLOUD_HOST_MARKERS = ("neon.tech", "qdrant.io")

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not PG_DSN or not QDRANT_URL,
        reason=(
            "POSTGRES_URL and QDRANT_URL must be set to run backend-to-worker "
            "handoff integration tests."
        ),
    ),
]

PASTED_NOTE_TEXT = (
    "Maybe I should renew the studio lease next Friday after reviewing the budget."
)
MD_FILENAME = "architecture.md"
MD_CONTENT = (
    "# Service Handoff Notes\n\n"
    "The gateway tracks request correlation under ticket HANDOFF-404 on port 8080.\n"
)
TXT_FILENAME = "fieldlog.txt"
TXT_CONTENT = (
    "Field log entry FIELD-88 records successful cold restart verification on alpha-home-01.\n"
)
DISGUISED_FILENAME = "disguised.txt"
DISGUISED_BYTES = b"%PDF-1.7\n%fake binary PDF disguised as plain text\n"


def _is_cloud_url(url: str) -> bool:
    lowered = url.casefold()
    return any(marker in lowered for marker in _CLOUD_HOST_MARKERS)


def _deterministic_vec(text: str, dimension: int = TEST_DIM) -> list[float]:
    digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
    raw = [((digest[i % len(digest)] % 200) + 1) / 200.0 for i in range(dimension)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


def _load_backend_modules() -> dict[str, Any]:
    """Import ``wikime-backend`` ``app.*`` modules without clobbering ``wikime-ai``'s ``app``."""
    saved_sys_path = list(sys.path)
    saved_app_modules: dict[str, Any] = {
        name: mod
        for name, mod in list(sys.modules.items())
        if name == "app" or name.startswith("app.")
    }
    for name in list(saved_app_modules.keys()):
        del sys.modules[name]

    backend_str = str(_BACKEND_ROOT)
    sys.path.insert(0, backend_str)
    try:
        return {
            "main": importlib.import_module("app.main"),
            "config": importlib.import_module("app.config"),
            "db": importlib.import_module("app.db"),
            "cache": importlib.import_module("app.cache"),
            "auth_deps": importlib.import_module("app.auth.deps"),
            "ai_client": importlib.import_module("app.ai_client"),
            "knowledge_service": importlib.import_module("app.knowledge.service"),
        }
    finally:
        for name in list(sys.modules.keys()):
            if name == "app" or name.startswith("app."):
                del sys.modules[name]
        sys.modules.update(saved_app_modules)
        sys.path[:] = saved_sys_path


_BACKEND_MODULES_CACHE: dict[str, Any] | None = None


def _get_backend_modules() -> dict[str, Any]:
    global _BACKEND_MODULES_CACHE
    if _BACKEND_MODULES_CACHE is None:
        try:
            _BACKEND_MODULES_CACHE = _load_backend_modules()
        except ModuleNotFoundError as exc:
            pytest.skip(
                f"Backend-only dependency {exc.name!r} is not installed in this test environment."
            )
    return _BACKEND_MODULES_CACHE


class _NullCache:
    """No-op cache replacement so backend tests never touch Redis."""

    async def get_json(self, key: str) -> Any | None:
        del key
        return None

    async def set_json(self, key: str, value: Any, *, ttl_seconds: int = 60) -> None:
        del key, value, ttl_seconds

    async def delete(self, key: str) -> None:
        del key

    async def invalidate_conversations(
        self,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> None:
        del workspace_id, user_id


class _NoCallAiClient:
    """Fail-loud AI HTTP client double verifying batch upload makes zero AI calls."""

    def __getattr__(self, name: str) -> Any:
        async def _unexpected(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError(
                f"Unexpected backend AI client call during Stage 0 upload: {name}({args}, {kwargs})"
            )

        return _unexpected


class _DeterministicHandoffProvider:
    """Zero-network ModelProvider double producing deterministic embeddings and Stage 2 units."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self.dimension = dimension
        self.embed_calls: list[list[str]] = []
        self.llm_calls: list[dict[str, Any]] = []

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"] = "passage",
        model: str | None = None,
    ) -> list[list[float]]:
        del input_type, model
        self.embed_calls.append(list(texts))
        return [_deterministic_vec(t, self.dimension) for t in texts]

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
        if "Summarize" in system_prompt:
            return "Synthetic section summary."

        units: list[dict[str, Any]] = []
        if PASTED_NOTE_TEXT in user_prompt:
            # Intentionally proposes low-confidence self_personal + relative phrase
            # with a hallucinated event_at to verify the deterministic validator
            # drops fabricated dates and routes uncertain personal facts to NEEDS_REVIEW.
            units.append(
                {
                    "unit_type": "plan",
                    "subject": "studio lease renewal",
                    "subject_scope": "self_personal",
                    "attributed_speaker": None,
                    "epistemic_status": "planned",
                    "date_precision": "relative_unresolved",
                    "raw_time_expression": "next Friday",
                    "event_at": "2026-12-31T00:00:00Z",
                    "exact_text": PASTED_NOTE_TEXT,
                    "confidence": 0.62,
                    "inferred": True,
                }
            )
        if "HANDOFF-404" in user_prompt:
            units.append(
                {
                    "unit_type": "fact",
                    "subject": "gateway tracking ticket",
                    "subject_scope": "general_reference",
                    "attributed_speaker": None,
                    "epistemic_status": "active",
                    "date_precision": "none",
                    "exact_text": (
                        "The gateway tracks request correlation under ticket "
                        "HANDOFF-404 on port 8080."
                    ),
                    "confidence": 0.96,
                }
            )
        if "FIELD-88" in user_prompt:
            units.append(
                {
                    "unit_type": "fact",
                    "subject": "cold restart verification",
                    "subject_scope": "general_reference",
                    "attributed_speaker": None,
                    "epistemic_status": "completed",
                    "date_precision": "none",
                    "exact_text": TXT_CONTENT.strip(),
                    "confidence": 0.97,
                }
            )
        return json.dumps({"units": units})

    async def generate_structured(self, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError(f"Unexpected generate_structured call: {kwargs}")

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        del query, model
        out = [
            RerankResult(
                index=idx,
                text=p,
                raw_score=0.5,
                score=0.5,
                raw_score_kind="probability",
            )
            for idx, p in enumerate(passages)
        ]
        return out[:top_n] if top_n is not None else out


async def _fetch_qdrant_chunk_points(
    *,
    qdrant_url: str,
    collection_name: str,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    build_id: uuid.UUID,
) -> list[Any]:
    client = AsyncQdrantClient(url=qdrant_url)
    try:
        all_points: list[Any] = []
        offset = None
        while True:
            batch, next_offset = await client.scroll(
                collection_name=collection_name,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for pt in batch:
                payload = pt.payload or {}
                if (
                    str(payload.get("workspace_id")) == str(workspace_id)
                    and str(payload.get("user_id")) == str(user_id)
                    and str(payload.get("build_id")) == str(build_id)
                    and payload.get("vector_role") == "chunk"
                ):
                    all_points.append(pt)
            if next_offset is None:
                break
            offset = next_offset
        return all_points
    finally:
        await client.close()


async def _assert_pg_qdrant_chunk_parity(
    *,
    pg_pool: asyncpg.Pool,
    qdrant_url: str,
    collection_name: str,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    build_id: uuid.UUID,
    expected_item_id: uuid.UUID,
    expected_source_revision_id: uuid.UUID,
    expected_sha256: str,
) -> int:
    async with pg_pool.acquire() as conn:
        chunk_rows = await conn.fetch(
            """
            SELECT id, qdrant_point_id, item_id, source_revision_id, exact_text
            FROM knowledge_chunks
            WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3
            ORDER BY chunk_index ASC;
            """,
            build_id,
            workspace_id,
            user_id,
        )
    assert len(chunk_rows) >= 1, f"Expected >=1 knowledge_chunks for build {build_id}"
    pg_point_ids = {str(r["qdrant_point_id"]) for r in chunk_rows}
    assert all(r["qdrant_point_id"] for r in chunk_rows)
    assert all(r["item_id"] == expected_item_id for r in chunk_rows)
    assert all(r["source_revision_id"] == expected_source_revision_id for r in chunk_rows)

    qdrant_points = await _fetch_qdrant_chunk_points(
        qdrant_url=qdrant_url,
        collection_name=collection_name,
        workspace_id=workspace_id,
        user_id=user_id,
        build_id=build_id,
    )
    qdrant_point_ids = {str(pt.id) for pt in qdrant_points}
    assert qdrant_point_ids == pg_point_ids
    for pt in qdrant_points:
        payload = pt.payload or {}
        assert payload.get("vector_role") == "chunk"
        assert str(payload.get("item_id")) == str(expected_item_id)
        assert str(payload.get("source_revision_id")) == str(expected_source_revision_id)
        assert payload.get("status") == "INDEXED"
        assert payload.get("chunk_id") is not None
    async with pg_pool.acquire() as conn:
        build_row = await conn.fetchrow(
            """
            SELECT kib.state, ksr.exact_sha256
            FROM knowledge_index_builds kib
            JOIN knowledge_source_revisions ksr
              ON ksr.id = $4 AND ksr.workspace_id = kib.workspace_id AND ksr.user_id = kib.user_id
            WHERE kib.id = $1 AND kib.workspace_id = $2 AND kib.user_id = $3;
            """,
            build_id,
            workspace_id,
            user_id,
            expected_source_revision_id,
        )
    assert build_row is not None
    assert build_row["state"] == "ACTIVE"
    assert build_row["exact_sha256"] == expected_sha256
    return len(qdrant_points)


@pytest_asyncio.fixture
async def handoff_env(tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    if _is_cloud_url(PG_DSN) or _is_cloud_url(QDRANT_URL):
        pytest.skip("Refusing to run integration test against cloud PG/Qdrant URL.")

    await run_migrations(
        PG_DSN,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
    )
    pg_pool = await create_pool(PG_DSN, min_size=1, max_size=6)
    upload_root = tmp_path / "uploads"
    upload_root.mkdir(parents=True, exist_ok=True)
    collection_name = f"wikime_handoff_test_{uuid.uuid4().hex[:12]}"

    qdrant_store = QdrantVectorStore(
        url=QDRANT_URL,
        collection_name=collection_name,
        dimension=TEST_DIM,
    )
    await qdrant_store.ensure_collection()

    org_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"handoff-{user_id.hex[:10]}@example.test"

    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO organizations (id, name) VALUES ($1, $2);",
            org_id,
            f"Handoff Org {org_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO workspaces (id, org_id, name) VALUES ($1, $2, $3);",
            ws_id,
            org_id,
            f"Handoff WS {ws_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO users (id, email, display_name) VALUES ($1, $2, $3);",
            user_id,
            email,
            "Handoff Test User",
        )
        await conn.execute(
            """
            INSERT INTO workspace_members (workspace_id, user_id, role)
            VALUES ($1, $2, 'owner');
            """,
            ws_id,
            user_id,
        )

    backend = _get_backend_modules()
    backend_app = backend["main"].app
    backend_cfg = backend["config"].Settings(
        ENVIRONMENT="test",
        POSTGRES_URL=PG_DSN,
        QDRANT_URL=QDRANT_URL,
        QDRANT_COLLECTION_NAME=collection_name,
        EMBEDDING_DIMENSION=TEST_DIM,
        UPLOAD_STORAGE_ROOT=str(upload_root),
        KNOWLEDGE_RAG_ENABLED=True,
        REDIS_ENABLED=False,
        REDIS_WAKE_ENABLED=False,
        MAX_UPLOAD_FILES=5,
    )
    auth_ctx = backend["auth_deps"].AuthContext(
        user_id=user_id,
        email=email,
        display_name="Handoff Test User",
        workspace_id=ws_id,
        org_id=org_id,
        workspace_name=f"Handoff WS {ws_id.hex[:8]}",
        role="owner",
    )

    async def _override_conn() -> AsyncIterator[asyncpg.Connection]:
        async with pg_pool.acquire() as conn:
            yield conn

    async def _override_auth() -> Any:
        return auth_ctx

    backend_app.dependency_overrides[backend["db"].get_conn] = _override_conn
    backend_app.dependency_overrides[backend["config"].get_settings] = lambda: backend_cfg
    backend_app.dependency_overrides[backend["cache"].get_cache] = lambda: _NullCache()
    backend_app.dependency_overrides[backend["auth_deps"].get_auth_context] = _override_auth
    backend_app.dependency_overrides[backend["auth_deps"].require_knowledge_auth] = _override_auth
    backend_app.dependency_overrides[backend["ai_client"].get_ai_client] = (
        lambda: _NoCallAiClient()
    )
    backend_app.dependency_overrides[backend["knowledge_service"].get_qdrant_store] = (
        lambda: qdrant_store
    )

    ai_cfg = AiSettings(
        POSTGRES_URL=PG_DSN,
        QDRANT_URL=QDRANT_URL,
        QDRANT_COLLECTION_NAME=collection_name,
        EMBEDDING_DIMENSION=TEST_DIM,
        UPLOAD_STORAGE_ROOT=str(upload_root),
        ENABLE_SECTION_SUMMARIES=False,
        REDIS_URL="",
        REDIS_WAKE_ENABLED=False,
        WORKER_JOB_DEADLINE_SECONDS=60.0,
    )
    provider = _DeterministicHandoffProvider(dimension=TEST_DIM)
    worker = KnowledgeWorkerRunner(
        cfg=ai_cfg,
        pool=pg_pool,
        vector_store=qdrant_store,
        model_provider=provider,
        extraction_runner=SubprocessExtractionRunner(
            timeout_seconds=15.0,
            memory_limit_bytes=256 * 1024 * 1024,
        ),
        job_repo=JobRepository(pg_pool),
        ingest_repo=IngestRepository(pg_pool),
        sections_repo=KnowledgeSectionsRepository(pg_pool),
        heartbeat_path=tmp_path / "worker.heartbeat",
        now_fn=lambda: datetime.now(UTC),
    )

    try:
        async with AsyncClient(
            transport=ASGITransport(app=backend_app),
            base_url="http://testserver",
        ) as client:
            yield {
                "client": client,
                "pg_pool": pg_pool,
                "qdrant_store": qdrant_store,
                "collection_name": collection_name,
                "upload_root": upload_root,
                "workspace_id": ws_id,
                "org_id": org_id,
                "user_id": user_id,
                "worker": worker,
                "provider": provider,
                "ai_cfg": ai_cfg,
            }
    finally:
        backend_app.dependency_overrides.clear()
        with contextlib.suppress(Exception):
            raw_qdrant = AsyncQdrantClient(url=QDRANT_URL)
            try:
                await raw_qdrant.delete_collection(collection_name=collection_name)
            finally:
                await raw_qdrant.close()
        with contextlib.suppress(Exception):
            await qdrant_store.close()
        async with pg_pool.acquire() as conn:
            with contextlib.suppress(Exception):
                await conn.execute(
                    "DELETE FROM audit_events WHERE workspace_id = $1;",
                    ws_id,
                )
            with contextlib.suppress(Exception):
                await conn.execute("DELETE FROM workspaces WHERE id = $1;", ws_id)
            with contextlib.suppress(Exception):
                await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)
            with contextlib.suppress(Exception):
                await conn.execute("DELETE FROM users WHERE id = $1;", user_id)
        await close_pool(pg_pool)


async def _drain_jobs_matching(
    worker: KnowledgeWorkerRunner,
    *,
    max_steps: int = 20,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for _ in range(max_steps):
        step = await worker.run_once()
        if step is None:
            break
        results.append(step)
    return results


async def test_backend_batch_upload_to_worker_three_layer_handoff(
    handoff_env: dict[str, Any],
) -> None:
    """Real POST /api/v1/ingest batch -> idempotent replay -> worker Stage 1 + Stage 2."""
    client: AsyncClient = handoff_env["client"]
    pg_pool: asyncpg.Pool = handoff_env["pg_pool"]
    worker: KnowledgeWorkerRunner = handoff_env["worker"]
    ws_id: uuid.UUID = handoff_env["workspace_id"]
    user_id: uuid.UUID = handoff_env["user_id"]
    collection_name: str = handoff_env["collection_name"]

    md_bytes = MD_CONTENT.encode("utf-8")
    txt_bytes = TXT_CONTENT.encode("utf-8")
    idem_key = f"handoff-batch-{uuid.uuid4().hex}"

    form_data = {
        "text": PASTED_NOTE_TEXT,
        "title": "Handoff Pasted Note",
        "multi_source_batch": "true",
        "allow_partial": "true",
    }
    multipart_files = [
        ("files", (MD_FILENAME, md_bytes, "text/markdown")),
        ("files", (TXT_FILENAME, txt_bytes, "text/plain")),
        ("files", (DISGUISED_FILENAME, DISGUISED_BYTES, "text/plain")),
    ]

    first_resp = await client.post(
        "/api/v1/ingest",
        data=form_data,
        files=multipart_files,
        headers={"Idempotency-Key": idem_key},
    )
    assert first_resp.status_code == 202, first_resp.text
    first_body = first_resp.json()

    batch_id = uuid.UUID(first_body["batch_id"])
    items = first_body["items"]
    rejected = first_body["rejected_files"]
    assert len(items) == 3
    assert len(rejected) == 1
    assert rejected[0]["filename"] == DISGUISED_FILENAME
    assert rejected[0]["code"] == "BINARY_CONTENT_IN_TEXT_FILE"

    ingest_ids = [uuid.UUID(item["ingest_id"]) for item in items]
    job_ids = [uuid.UUID(item["job_id"]) for item in items]
    assert len(set(ingest_ids)) == 3
    assert len(set(job_ids)) == 3
    assert [item["source_kind"] for item in items] == ["pasted_text", "file", "file"]
    assert items[1]["source_filename"] == MD_FILENAME
    assert items[2]["source_filename"] == TXT_FILENAME

    # Duplicate Idempotency-Key must replay exact payload with zero extra DB rows
    replay_resp = await client.post(
        "/api/v1/ingest",
        data=form_data,
        files=multipart_files,
        headers={"Idempotency-Key": idem_key},
    )
    assert replay_resp.status_code == 202, replay_resp.text
    assert replay_resp.json() == first_body

    async with pg_pool.acquire() as conn:
        batch_count = await conn.fetchval(
            "SELECT COUNT(*)::int FROM ingest_batches WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            user_id,
        )
        draft_count = await conn.fetchval(
            "SELECT COUNT(*)::int FROM ingest_drafts WHERE batch_id = $1;",
            batch_id,
        )
        job_count = await conn.fetchval(
            "SELECT COUNT(*)::int FROM knowledge_jobs WHERE workspace_id = $1 AND user_id = $2;",
            ws_id,
            user_id,
        )
        queued_types = await conn.fetch(
            """
            SELECT job_type FROM knowledge_jobs
            WHERE workspace_id = $1 AND user_id = $2
            ORDER BY created_at ASC;
            """,
            ws_id,
            user_id,
        )
    assert batch_count == 1
    assert draft_count == 3
    assert job_count == 3
    assert [r["job_type"] for r in queued_types] == ["INGEST_SOURCE_INDEX"] * 3

    # Stage 1: drain strictly the 3 INGEST_SOURCE_INDEX jobs via real worker.run_once()
    stage1_steps = []
    for _ in range(3):
        step = await worker.run_once()
        assert step is not None
        stage1_steps.append(step)
    assert all(s["job_type"] == "INGEST_SOURCE_INDEX" for s in stage1_steps)
    assert all(s["outcome"] == "SOURCE_SEARCHABLE" for s in stage1_steps)

    expected_texts = {
        ingest_ids[0]: PASTED_NOTE_TEXT,
        ingest_ids[1]: MD_CONTENT,
        ingest_ids[2]: TXT_CONTENT,
    }
    expected_file_hashes = {
        ingest_ids[1]: hashlib.sha256(md_bytes).hexdigest(),
        ingest_ids[2]: hashlib.sha256(txt_bytes).hexdigest(),
    }
    sibling_markers = {
        ingest_ids[0]: ("HANDOFF-404", "FIELD-88"),
        ingest_ids[1]: ("studio lease", "FIELD-88"),
        ingest_ids[2]: ("studio lease", "HANDOFF-404"),
    }

    build_ids: list[uuid.UUID] = []
    async with pg_pool.acquire() as conn:
        for iid in ingest_ids:
            row = await conn.fetchrow(
                """
                SELECT d.id, d.source_state, d.enrichment_status, d.item_id,
                       d.item_version_id, d.source_revision_id,
                       i.active_knowledge_build_id,
                       ksr.exact_text, ksr.exact_sha256,
                       us.sha256_hash AS upload_sha256
                FROM ingest_drafts d
                JOIN items i ON i.id = d.item_id
                JOIN knowledge_source_revisions ksr ON ksr.id = d.source_revision_id
                JOIN upload_sources us ON us.ingest_id = d.id
                WHERE d.id = $1 AND d.workspace_id = $2 AND d.user_id = $3;
                """,
                iid,
                ws_id,
                user_id,
            )
            assert row is not None
            assert row["source_state"] == "source_searchable"
            assert row["enrichment_status"] == "pending"

            exact_text = str(row["exact_text"])
            expected_text = expected_texts[iid]
            assert exact_text == expected_text
            for marker in sibling_markers[iid]:
                assert marker not in exact_text, f"Source {iid} concatenated sibling marker {marker}"

            expected_sha = compute_exact_source_sha256(expected_text)
            assert row["exact_sha256"] == expected_sha
            if iid in expected_file_hashes:
                assert row["upload_sha256"] == expected_file_hashes[iid]

            build_id = row["active_knowledge_build_id"]
            assert build_id is not None
            build_ids.append(build_id)

            await _assert_pg_qdrant_chunk_parity(
                pg_pool=pg_pool,
                qdrant_url=QDRANT_URL,
                collection_name=collection_name,
                workspace_id=ws_id,
                user_id=user_id,
                build_id=build_id,
                expected_item_id=row["item_id"],
                expected_source_revision_id=row["source_revision_id"],
                expected_sha256=expected_sha,
            )

        enrich_jobs = await conn.fetch(
            """
            SELECT ingest_id, build_id, idempotency_key, status
            FROM knowledge_jobs
            WHERE workspace_id = $1 AND user_id = $2 AND job_type = 'ENRICH_SOURCE_UNITS'
            ORDER BY created_at ASC;
            """,
            ws_id,
            user_id,
        )
    assert len(set(build_ids)) == 3
    assert len(enrich_jobs) == 3
    assert {j["idempotency_key"] for j in enrich_jobs} == {f"enrich:{bid}" for bid in build_ids}

    # Stage 2: drain the 3 ENRICH_SOURCE_UNITS jobs
    stage2_steps = await _drain_jobs_matching(worker, max_steps=10)
    assert len(stage2_steps) == 3
    assert all(s["job_type"] == "ENRICH_SOURCE_UNITS" for s in stage2_steps)
    assert await worker.run_once() is None

    async with pg_pool.acquire() as conn:
        pasted_row = await conn.fetchrow(
            """
            SELECT source_state, enrichment_status, needs_review_reasons
            FROM ingest_drafts WHERE id = $1;
            """,
            ingest_ids[0],
        )
        assert pasted_row is not None
        assert pasted_row["source_state"] == "needs_review"
        assert pasted_row["enrichment_status"] == "completed"
        pasted_reasons = (
            json.loads(pasted_row["needs_review_reasons"])
            if isinstance(pasted_row["needs_review_reasons"], str)
            else list(pasted_row["needs_review_reasons"] or [])
        )
        assert "UNCERTAIN_PERSONAL_FACT" in pasted_reasons

        pasted_units = await conn.fetch(
            """
            SELECT publication_state, review_reason, date_precision, event_at, due_at,
                   valid_from, valid_to, stated_source_date
            FROM knowledge_units
            WHERE build_id = $1 AND extraction_origin = 'bounded_ai';
            """,
            build_ids[0],
        )
        assert len(pasted_units) == 1
        pu = pasted_units[0]
        assert pu["publication_state"] == "NEEDS_REVIEW"
        assert pu["review_reason"] == "UNCERTAIN_PERSONAL_FACT"
        # No fabricated dates permitted
        assert pu["date_precision"] == "relative_unresolved"
        assert pu["event_at"] is None
        assert pu["due_at"] is None
        assert pu["valid_from"] is None
        assert pu["valid_to"] is None
        assert pu["stated_source_date"] is None

        for file_idx, file_bid in ((1, build_ids[1]), (2, build_ids[2])):
            file_row = await conn.fetchrow(
                """
                SELECT source_state, enrichment_status
                FROM ingest_drafts WHERE id = $1;
                """,
                ingest_ids[file_idx],
            )
            assert file_row is not None
            assert file_row["source_state"] == "source_searchable"
            assert file_row["enrichment_status"] == "completed"
            file_units = await conn.fetch(
                """
                SELECT publication_state, event_at, due_at
                FROM knowledge_units
                WHERE build_id = $1 AND extraction_origin = 'bounded_ai';
                """,
                file_bid,
            )
            assert len(file_units) == 1
            assert file_units[0]["publication_state"] == "AUTO_PUBLISHED"
            assert file_units[0]["event_at"] is None
            assert file_units[0]["due_at"] is None

    # Confirm real backend GET /api/v1/ingest/{id} projects expected display states
    pasted_get = await client.get(f"/api/v1/ingest/{ingest_ids[0]}")
    assert pasted_get.status_code == 200
    assert pasted_get.json()["display_stage"] == "Needs review"

    md_get = await client.get(f"/api/v1/ingest/{ingest_ids[1]}")
    assert md_get.status_code == 200
    assert md_get.json()["display_stage"] == "Searchable"


async def test_batch_sibling_isolation_on_parity_failure_and_worker_crash(
    handoff_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parity failure or unexpected worker crash on one source never harms siblings."""
    client: AsyncClient = handoff_env["client"]
    pg_pool: asyncpg.Pool = handoff_env["pg_pool"]
    worker: KnowledgeWorkerRunner = handoff_env["worker"]
    ws_id: uuid.UUID = handoff_env["workspace_id"]
    user_id: uuid.UUID = handoff_env["user_id"]
    collection_name: str = handoff_env["collection_name"]

    # Sub-case A: simulated parity failure on parity_fail.md
    resp_a = await client.post(
        "/api/v1/ingest",
        data={
            "text": "Isolated sibling pasted note ALPHA-101.",
            "multi_source_batch": "true",
            "allow_partial": "true",
        },
        files=[
            ("files", ("parity_fail.md", b"# Fail\n\nParity target PARITY-999.\n", "text/markdown")),
            ("files", ("healthy.txt", b"Healthy sibling note HEALTHY-202.\n", "text/plain")),
        ],
        headers={"Idempotency-Key": f"iso-parity-{uuid.uuid4().hex}"},
    )
    assert resp_a.status_code == 202, resp_a.text
    items_a = resp_a.json()["items"]
    assert len(items_a) == 3
    ids_a = [uuid.UUID(it["ingest_id"]) for it in items_a]

    orig_stage_publish = worker._stage_and_publish_three_layer_build

    async def _fail_on_parity_target(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if kwargs.get("title") == "parity_fail":
            raise ParityCheckError("Simulated PG/Qdrant chunk mismatch")
        return await orig_stage_publish(*args, **kwargs)

    monkeypatch.setattr(worker, "_stage_and_publish_three_layer_build", _fail_on_parity_target)

    steps_a = await _drain_jobs_matching(worker, max_steps=10)
    failed_a = [s for s in steps_a if s["outcome"] == "FAILED:PARITY_CHECK"]
    assert len(failed_a) == 1

    async with pg_pool.acquire() as conn:
        fail_row = await conn.fetchrow(
            "SELECT source_state, enrichment_status, needs_review_reasons FROM ingest_drafts WHERE id = $1;",
            ids_a[1],
        )
        assert fail_row is not None
        assert fail_row["source_state"] == "failed"
        fail_reasons = (
            json.loads(fail_row["needs_review_reasons"])
            if isinstance(fail_row["needs_review_reasons"], str)
            else list(fail_row["needs_review_reasons"] or [])
        )
        assert "PARITY_CHECK_FAILED" in fail_reasons

        for ok_id in (ids_a[0], ids_a[2]):
            ok_row = await conn.fetchrow(
                """
                SELECT d.source_state, d.item_id, d.source_revision_id,
                       i.active_knowledge_build_id, ksr.exact_sha256
                FROM ingest_drafts d
                JOIN items i ON i.id = d.item_id
                JOIN knowledge_source_revisions ksr ON ksr.id = d.source_revision_id
                WHERE d.id = $1;
                """,
                ok_id,
            )
            assert ok_row is not None
            assert ok_row["source_state"] == "source_searchable"
            await _assert_pg_qdrant_chunk_parity(
                pg_pool=pg_pool,
                qdrant_url=QDRANT_URL,
                collection_name=collection_name,
                workspace_id=ws_id,
                user_id=user_id,
                build_id=ok_row["active_knowledge_build_id"],
                expected_item_id=ok_row["item_id"],
                expected_source_revision_id=ok_row["source_revision_id"],
                expected_sha256=ok_row["exact_sha256"],
            )

    monkeypatch.setattr(worker, "_stage_and_publish_three_layer_build", orig_stage_publish)

    # Sub-case B: unexpected worker crash (RuntimeError) on crash_me.txt
    resp_b = await client.post(
        "/api/v1/ingest",
        data={
            "text": "Isolated sibling pasted note BETA-303.",
            "multi_source_batch": "true",
            "allow_partial": "true",
        },
        files=[
            ("files", ("good.md", b"# Good\n\nGood sibling note GOOD-404.\n", "text/markdown")),
            ("files", ("crash_me.txt", b"Crash target note CRASH-505.\n", "text/plain")),
        ],
        headers={"Idempotency-Key": f"iso-crash-{uuid.uuid4().hex}"},
    )
    assert resp_b.status_code == 202, resp_b.text
    items_b = resp_b.json()["items"]
    assert len(items_b) == 3
    ids_b = [uuid.UUID(it["ingest_id"]) for it in items_b]

    orig_extract = worker._extraction_runner.extract_bytes

    def _crash_on_target(data: bytes, **kwargs: Any) -> Any:
        if kwargs.get("filename") == "crash_me.txt":
            raise RuntimeError("Simulated unexpected worker crash")
        return orig_extract(data, **kwargs)

    monkeypatch.setattr(worker._extraction_runner, "extract_bytes", _crash_on_target)

    # Run strictly the 3 Stage 1 jobs for batch B (and any queued Stage 2 jobs)
    steps_b = await _drain_jobs_matching(worker, max_steps=10)
    crashed_b = [s for s in steps_b if s["outcome"].startswith("FAILED:")]
    assert len(crashed_b) == 1
    assert crashed_b[0]["job_type"] == "INGEST_SOURCE_INDEX"

    async with pg_pool.acquire() as conn:
        crash_job = await conn.fetchrow(
            """
            SELECT status, last_error_code
            FROM knowledge_jobs
            WHERE ingest_id = $1 AND job_type = 'INGEST_SOURCE_INDEX';
            """,
            ids_b[2],
        )
        assert crash_job is not None
        assert crash_job["status"] == "failed"
        assert crash_job["last_error_code"] == "RUNTIMEERROR"

        crash_draft_retryable = await conn.fetchrow(
            "SELECT source_state FROM ingest_drafts WHERE id = $1;",
            ids_b[2],
        )
        assert crash_draft_retryable is not None
        assert crash_draft_retryable["source_state"] == "received"

        for ok_id in (ids_b[0], ids_b[1]):
            ok_row = await conn.fetchrow(
                """
                SELECT d.source_state, d.item_id, d.source_revision_id,
                       i.active_knowledge_build_id, ksr.exact_sha256
                FROM ingest_drafts d
                JOIN items i ON i.id = d.item_id
                JOIN knowledge_source_revisions ksr ON ksr.id = d.source_revision_id
                WHERE d.id = $1;
                """,
                ok_id,
            )
            assert ok_row is not None
            assert ok_row["source_state"] == "source_searchable"
            await _assert_pg_qdrant_chunk_parity(
                pg_pool=pg_pool,
                qdrant_url=QDRANT_URL,
                collection_name=collection_name,
                workspace_id=ws_id,
                user_id=user_id,
                build_id=ok_row["active_knowledge_build_id"],
                expected_item_id=ok_row["item_id"],
                expected_source_revision_id=ok_row["source_revision_id"],
                expected_sha256=ok_row["exact_sha256"],
            )

        # Exhaust final attempt on crash_me.txt so the next crash is terminal.
        await conn.execute(
            """
            UPDATE knowledge_jobs
            SET max_attempts = attempt_count + 1,
                next_attempt_at = NOW()
            WHERE ingest_id = $1 AND job_type = 'INGEST_SOURCE_INDEX';
            """,
            ids_b[2],
        )

    terminal_step = await worker.run_once()
    assert terminal_step is not None
    assert terminal_step["job_type"] == "INGEST_SOURCE_INDEX"
    assert terminal_step["outcome"].startswith("FAILED:")

    async with pg_pool.acquire() as conn:
        terminal_job = await conn.fetchrow(
            """
            SELECT status, last_error_code
            FROM knowledge_jobs
            WHERE ingest_id = $1 AND job_type = 'INGEST_SOURCE_INDEX';
            """,
            ids_b[2],
        )
        assert terminal_job is not None
        assert terminal_job["status"] == "dead_letter"
        assert terminal_job["last_error_code"] == "RUNTIMEERROR"

        terminal_draft = await conn.fetchrow(
            """
            SELECT source_state, enrichment_status, needs_review_reasons
            FROM ingest_drafts
            WHERE id = $1;
            """,
            ids_b[2],
        )
        assert terminal_draft is not None
        assert terminal_draft["source_state"] == "failed"
        assert terminal_draft["enrichment_status"] == "failed"
        terminal_reasons = (
            json.loads(terminal_draft["needs_review_reasons"])
            if isinstance(terminal_draft["needs_review_reasons"], str)
            else list(terminal_draft["needs_review_reasons"] or [])
        )
        assert "RUNTIMEERROR" in terminal_reasons
