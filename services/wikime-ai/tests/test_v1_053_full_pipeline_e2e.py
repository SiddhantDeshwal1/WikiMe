"""Real PostgreSQL 16 + Qdrant end-to-end tests for V1_053 live assistant pipeline wiring."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import math
import os
import sys
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from qdrant_client import AsyncQdrantClient

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _p in (_SERVICE_ROOT, _WIKIME_DB_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings
from app.extraction.runner import SubprocessExtractionRunner
from app.main import build_assistant_pipeline, create_app
from app.nvidia.schemas import RerankResult
from app.rag.assistant_pipeline import GENERAL_FALLBACK_PREFIX
from app.rag.question_planner import RequestedPart
from app.rag.source_retriever import AuthoritativeSection, CandidateHit, SourceRetriever
from app.worker import KnowledgeWorkerRunner
from wikime_db import QdrantVectorStore, close_pool, create_pool
from wikime_db.repositories import (
    IngestRepository,
    JobRepository,
    KnowledgeSectionsRepository,
)
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_v1_053_full_e2e",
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
INTERNAL_TOKEN = "e2e-internal-token"

SYNTHETIC_DOCUMENT = (
    "# Helios Project Roadmap\n\n"
    "The Helios API gateway runs under tracking ticket HELIOS-77 on port 8443.\n"
    "Primary deployment host is alpha-home-01 running PostgreSQL 16.\n\n"
    "## Team Coffee Preferences\n\n"
    "I prefer single-origin pour-over coffee during morning standups.\n"
)


def _parse_sse(raw_body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_body.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_raw = "{}"
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_raw = line.removeprefix("data:").strip()
        events.append((event_name, json.loads(data_raw)))
    return events


def _deterministic_vec(text: str, dimension: int = TEST_DIM) -> list[float]:
    digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
    raw = [((digest[i % len(digest)] % 200) + 1) / 200.0 for i in range(dimension)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


class _FakeE2EModelProvider:
    """Deterministic zero-network ModelProvider double supporting worker + assistant pipeline."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self.dimension = dimension
        self.fail_embeddings: bool = False
        self.embed_calls: list[dict[str, Any]] = []
        self.rerank_calls: list[dict[str, Any]] = []
        self.chat_calls: list[dict[str, Any]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        self.embed_calls.append({"texts": list(texts), "input_type": input_type, "model": model})
        if self.fail_embeddings:
            raise TimeoutError("Simulated embedding provider outage")
        return [_deterministic_vec(t, self.dimension) for t in texts]

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        self.rerank_calls.append({"query": query, "passages": list(passages), "model": model})
        q_tokens = {
            tok.casefold()
            for tok in "".join(ch if ch.isalnum() or ch == "-" else " " for ch in query).split()
            if len(tok) >= 3
        }
        results: list[RerankResult] = []
        for idx, passage in enumerate(passages):
            p_lower = passage.casefold()
            overlap = sum(1 for tok in q_tokens if tok in p_lower)
            score = min(0.98, 0.55 + 0.1 * overlap) if overlap > 0 else 0.05
            results.append(
                RerankResult(
                    index=idx,
                    text=passage,
                    raw_score=score,
                    score=score,
                    raw_score_kind="probability",
                )
            )
        results.sort(key=lambda r: (-r.score, r.index))
        return results[:top_n] if top_n is not None else results

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.0,
    ) -> str:
        """Used by KnowledgeWorkerRunner ENRICH_SOURCE_UNITS stage."""
        if "Summarize" in system_prompt:
            return "Helios roadmap covering gateway port 8443 and coffee preference."
        if "HELIOS-77" in user_prompt:
            return json.dumps(
                {
                    "units": [
                        {
                            "unit_type": "fact",
                            "subject": "Helios API gateway",
                            "subject_scope": "self_personal",
                            "attributed_speaker": None,
                            "epistemic_status": "active",
                            "date_precision": "none",
                            "exact_text": (
                                "The Helios API gateway runs under tracking ticket "
                                "HELIOS-77 on port 8443."
                            ),
                            "confidence": 0.96,
                        }
                    ]
                }
            )
        if "pour-over" in user_prompt:
            return json.dumps(
                {
                    "units": [
                        {
                            "unit_type": "preference",
                            "subject": "coffee preference",
                            "subject_scope": "self_personal",
                            "attributed_speaker": None,
                            "epistemic_status": "active",
                            "date_precision": "none",
                            "exact_text": (
                                "I prefer single-origin pour-over coffee during morning standups."
                            ),
                            "confidence": 0.95,
                        }
                    ]
                }
            )
        return json.dumps({"units": []})

    async def generate_structured(self, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("generate_structured not expected in this E2E test")

    async def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool | None = False,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        sys_prompt = str(messages[0]["content"]) if messages else ""
        usr_prompt = str(messages[1]["content"]) if len(messages) > 1 else ""
        self.chat_calls.append({"model": model, "system": sys_prompt, "user": usr_prompt})

        # EvidenceAssembler span-grounded answerability assessor
        if "strict span-grounded evidence answerability assessor" in sys_prompt:
            requested_part = usr_prompt.split("<requested_part>", 1)[-1].split(
                "</requested_part>", 1
            )[0]
            if "helios" in requested_part.casefold() and "HELIOS-77" in usr_prompt:
                yield json.dumps(
                    {
                        "status": "covered",
                        "supporting_eids": ["E1"],
                        "exact_quotes": [
                            "The Helios API gateway runs under tracking ticket HELIOS-77 on port 8443."
                        ],
                        "reason": "Evidence E1 directly specifies ticket HELIOS-77 and port 8443.",
                    }
                )
            else:
                yield json.dumps(
                    {
                        "status": "missing",
                        "supporting_eids": [],
                        "exact_quotes": [],
                        "reason": "Evidence does not answer the requested part.",
                    }
                )
            return

        # VerificationGate Layer 4 semantic entailment check
        if "strict factual entailment verifier" in sys_prompt:
            part_ids: list[str] = []
            if "<requested_parts>" in usr_prompt and "</requested_parts>" in usr_prompt:
                parts_section = usr_prompt.split("<requested_parts>", 1)[1].split(
                    "</requested_parts>", 1
                )[0]
                for line in parts_section.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("- ") and ":" in stripped:
                        pid = stripped[2:].split(":", 1)[0].strip()
                        if pid:
                            part_ids.append(pid)
            if not part_ids:
                part_ids = ["P1"]

            yield json.dumps(
                {
                    "claims": [
                        {
                            "unit_index": 0,
                            "claim": "The Helios API gateway runs under tracking ticket HELIOS-77 on port 8443 [E1].",
                            "verdict": "SUPPORTED",
                            "cited_eids": ["E1"],
                            "supporting_quote": (
                                "The Helios API gateway runs under tracking ticket "
                                "HELIOS-77 on port 8443."
                            ),
                            "reason": "Exact match in cited evidence E1.",
                        }
                    ],
                    "part_verdicts": [
                        {
                            "part_id": pid,
                            "status": "ANSWERED",
                            "reason": "Answered directly by E1.",
                        }
                        for pid in part_ids
                    ],
                    "coverage_omissions": [],
                }
            )
            return

        # General outside-notes fallback
        if "<document_evidence>" not in usr_prompt:
            yield "Liquid nitrogen boils at 77.36 K (-195.79 C) at standard pressure."
            return

        # Grounded answerer
        if "HELIOS-77" in usr_prompt:
            yield (
                "The Helios API gateway runs under tracking ticket HELIOS-77 "
                "on port 8443 [E1]."
            )
            return

        yield "Your saved knowledge contains the requested note details [E1]."


@pytest_asyncio.fixture
async def pg_pool() -> AsyncIterator[asyncpg.Pool]:
    await run_migrations(PG_DSN, DEFAULT_MIGRATIONS_DIR)
    pool = await create_pool(PG_DSN, min_size=1, max_size=6)
    try:
        yield pool
    finally:
        await close_pool(pool)


@pytest_asyncio.fixture
async def tenants(pg_pool: asyncpg.Pool) -> AsyncIterator[dict[str, dict[str, uuid.UUID]]]:
    org_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO organizations (id, name) VALUES ($1, $2);",
            org_id,
            f"E2E Org {org_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO workspaces (id, org_id, name) VALUES ($1, $2, $3);",
            ws_id,
            org_id,
            f"E2E WS {ws_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO users (id, email, display_name) VALUES ($1, $2, $3);",
            owner_id,
            f"owner-{owner_id.hex[:10]}@example.test",
            "Owner User",
        )
        await conn.execute(
            "INSERT INTO users (id, email, display_name) VALUES ($1, $2, $3);",
            other_id,
            f"other-{other_id.hex[:10]}@example.test",
            "Other User",
        )
        await conn.execute(
            """
            INSERT INTO workspace_members (workspace_id, user_id, role)
            VALUES ($1, $2, 'owner'), ($1, $3, 'member');
            """,
            ws_id,
            owner_id,
            other_id,
        )
    try:
        yield {
            "owner": {"org_id": org_id, "workspace_id": ws_id, "user_id": owner_id},
            "other": {"org_id": org_id, "workspace_id": ws_id, "user_id": other_id},
        }
    finally:
        async with pg_pool.acquire() as conn:
            await conn.execute("DELETE FROM workspaces WHERE id = $1;", ws_id)
            await conn.execute("DELETE FROM users WHERE id = ANY($1::uuid[]);", [owner_id, other_id])
            await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)


@pytest_asyncio.fixture
async def qdrant_store() -> AsyncIterator[QdrantVectorStore]:
    client = AsyncQdrantClient(url=QDRANT_URL)
    col_name = f"test_v1_053_e2e_{uuid.uuid4().hex[:12]}"
    store = QdrantVectorStore(client=client, collection_name=col_name, dimension=TEST_DIM)
    await store.ensure_collection()
    try:
        yield store
    finally:
        with contextlib.suppress(Exception):
            if await client.collection_exists(col_name):
                await client.delete_collection(col_name)
        await client.close()


def _make_settings(tmp_path: Path, collection_name: str) -> Settings:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN=INTERNAL_TOKEN,
        AI_ENABLED=True,
        ASSISTANT_PIPELINE_ENABLED=True,
        POSTGRES_URL=PG_DSN,
        QDRANT_ENABLED=True,
        QDRANT_URL=QDRANT_URL,
        QDRANT_COLLECTION_NAME=collection_name,
        EMBEDDING_DIMENSION=TEST_DIM,
        UPLOAD_STORAGE_ROOT=str(uploads_dir),
        CHUNK_TARGET_TOKENS=200,
        CHUNK_HARD_MAX_TOKENS=400,
        QUERY_PLANNER_MODE="conditional",
        RERANK_RELEVANCE_THRESHOLD=0.35,
        MAX_ANSWER_SEMANTIC_REPAIRS=1,
    )


@pytest.mark.asyncio
async def test_full_pg16_qdrant_assistant_pipeline_e2e(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    tenants: dict[str, dict[str, uuid.UUID]],
    qdrant_store: QdrantVectorStore,
) -> None:
    """Ingest via KnowledgeWorkerRunner (Stage 1 + Stage 2) and test all HTTP SSE contracts."""
    owner = tenants["owner"]
    other = tenants["other"]
    ws_id = owner["workspace_id"]
    owner_uid = owner["user_id"]
    other_uid = other["user_id"]

    cfg = _make_settings(tmp_path, qdrant_store.collection_name)
    provider = _FakeE2EModelProvider(dimension=TEST_DIM)

    worker = KnowledgeWorkerRunner(
        cfg=cfg,
        pool=pg_pool,
        vector_store=qdrant_store,
        model_provider=provider,
        extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
        claim_owner=f"e2e-worker-{uuid.uuid4().hex[:8]}",
        heartbeat_path=tmp_path / "worker.hb",
        now_fn=lambda: datetime(2026, 12, 24, 15, 0, 0, tzinfo=UTC),
    )
    ingest_repo = IngestRepository(pg_pool)
    job_repo = JobRepository(pg_pool)
    sections_repo = KnowledgeSectionsRepository(pg_pool)

    # Ingest synthetic multi-section doc: Stage 1 (INGEST_SOURCE_INDEX) + Stage 2 (ENRICH_SOURCE_UNITS).
    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=owner_uid,
        raw_text_input=SYNTHETIC_DOCUMENT,
    )
    await job_repo.enqueue_job(
        workspace_id=ws_id,
        user_id=owner_uid,
        job_type="INGEST_SOURCE_INDEX",
        ingest_id=draft["id"],
    )
    stage1_job = await job_repo.claim_next_job(
        worker_id=worker.claim_owner,
        job_types=["INGEST_SOURCE_INDEX"],
    )
    assert stage1_job is not None
    assert await worker.process_job(stage1_job) == "SOURCE_SEARCHABLE"

    stage2_job = await job_repo.claim_next_job(
        worker_id=worker.claim_owner,
        job_types=["ENRICH_SOURCE_UNITS"],
    )
    assert stage2_job is not None
    stage2_outcome = await worker.process_job(stage2_job)
    assert stage2_outcome in {"COMPLETED", "NEEDS_REVIEW"}

    loaded_draft = await ingest_repo.get_draft(
        ingest_id=draft["id"], workspace_id=ws_id, user_id=owner_uid
    )
    assert loaded_draft is not None and loaded_draft["item_id"] is not None
    async with pg_pool.acquire() as conn:
        build_id = await conn.fetchval(
            "SELECT active_knowledge_build_id FROM items WHERE id = $1;",
            loaded_draft["item_id"],
        )
        assert build_id is not None
        unit_count = await conn.fetchval(
            """
            SELECT COUNT(*)::int FROM knowledge_units
            WHERE build_id = $1 AND publication_state IN ('AUTO_PUBLISHED', 'USER_CONFIRMED');
            """,
            build_id,
        )
        assert unit_count >= 1
    assert (await sections_repo.verify_build_parity_pg(build_id, ws_id, owner_uid))["ok"] is True

    # Build app and explicitly wire live build_assistant_pipeline.
    app = create_app(
        cfg=cfg,
        pg_pool=pg_pool,
        vector_store=qdrant_store,
        model_provider=provider,
    )
    app.state.assistant_pipeline = build_assistant_pipeline(
        cfg=cfg,
        pg_pool=pg_pool,
        vector_store=qdrant_store,
        model_provider=provider,
    )
    transport = ASGITransport(app=app)
    headers = {"X-Internal-Service-Token": INTERNAL_TOKEN}

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # (a) Grounded note question hits sections + units, emits verified [E1] answer.
        resp_grounded = await client.post(
            "/internal/v1/rag/stream",
            headers={**headers, "X-Request-Id": "req-grounded"},
            json={
                "workspace_id": str(ws_id),
                "user_id": str(owner_uid),
                "query": "Which tracking ticket and port does Helios API gateway use?",
            },
        )
        assert resp_grounded.status_code == 200
        events_grounded = _parse_sse(resp_grounded.text)
        done_grounded = next(data for name, data in events_grounded if name == "done")
        citations_grounded = [data for name, data in events_grounded if name == "citation"]
        tokens_grounded = "".join(data["text"] for name, data in events_grounded if name == "token")

        assert done_grounded["request_id"] == "req-grounded"
        assert done_grounded["knowledge_status"] == "supported"
        assert done_grounded["outside_notes"] is False
        assert done_grounded["verification_status"] == "verified"
        assert done_grounded["route_counts"]["units"] >= 1
        assert done_grounded["route_counts"]["exact"] >= 0
        assert (
            done_grounded["route_counts"]["heading"]
            + done_grounded["route_counts"]["fts"]
            + done_grounded["route_counts"]["dense"]
        ) >= 1
        assert "HELIOS-77" in tokens_grounded
        assert "[E1]" in tokens_grounded
        assert len(citations_grounded) >= 1
        assert citations_grounded[0]["eid"] == "E1"
        assert citations_grounded[0]["item_id"] == str(loaded_draft["item_id"])
        assert citations_grounded[0]["section_id"]
        assert citations_grounded[0]["source_revision_id"]

        # (b) Healthy general miss -> automatic labeled general fallback with 0 citations.
        resp_general = await client.post(
            "/internal/v1/rag/stream",
            headers={**headers, "X-Request-Id": "req-general"},
            json={
                "workspace_id": str(ws_id),
                "user_id": str(owner_uid),
                "query": "What is the boiling point of liquid nitrogen?",
            },
        )
        assert resp_general.status_code == 200
        events_general = _parse_sse(resp_general.text)
        done_general = next(data for name, data in events_general if name == "done")
        tokens_general = "".join(data["text"] for name, data in events_general if name == "token")

        assert tokens_general.startswith(GENERAL_FALLBACK_PREFIX)
        assert done_general["knowledge_status"] == "general_fallback"
        assert done_general["outside_notes"] is True
        assert done_general["citations"] == []
        assert [d for n, d in events_general if n == "citation"] == []

        # (c) Healthy personal miss -> honest unavailability, NO general fallback.
        resp_personal = await client.post(
            "/internal/v1/rag/stream",
            headers={**headers, "X-Request-Id": "req-personal"},
            json={
                "workspace_id": str(ws_id),
                "user_id": str(owner_uid),
                "query": "Any places in Bangalore I had wishlisted?",
            },
        )
        assert resp_personal.status_code == 200
        events_personal = _parse_sse(resp_personal.text)
        done_personal = next(data for name, data in events_personal if name == "done")

        assert done_personal["knowledge_status"] == "none"
        assert done_personal["outside_notes"] is False
        assert done_personal["citations"] == []
        assert any(name == "no_answer" for name, _ in events_personal)

        # (d) Simulated embedding outage -> search_degraded (never collapses into none/general_fallback).
        provider.fail_embeddings = True
        try:
            resp_degraded = await client.post(
                "/internal/v1/rag/stream",
                headers={**headers, "X-Request-Id": "req-degraded"},
                json={
                    "workspace_id": str(ws_id),
                    "user_id": str(owner_uid),
                    "query": "What is the boiling point of liquid nitrogen?",
                },
            )
        finally:
            provider.fail_embeddings = False

        assert resp_degraded.status_code == 200
        events_degraded = _parse_sse(resp_degraded.text)
        done_degraded = next(data for name, data in events_degraded if name == "done")
        assert done_degraded["knowledge_status"] == "search_degraded"
        assert done_degraded["outside_notes"] is False
        assert "embedding_outage" in (done_degraded.get("degraded_reason") or "")

        # (e) Cross-user query -> 0 hits / zero source leakage.
        resp_cross = await client.post(
            "/internal/v1/rag/stream",
            headers={**headers, "X-Request-Id": "req-cross-user"},
            json={
                "workspace_id": str(ws_id),
                "user_id": str(other_uid),
                "query": "Which tracking ticket and port does Helios API gateway use?",
            },
        )
        assert resp_cross.status_code == 200
        events_cross = _parse_sse(resp_cross.text)
        done_cross = next(data for name, data in events_cross if name == "done")
        tokens_cross = "".join(data["text"] for name, data in events_cross if name == "token")
        assert [d for n, d in events_cross if n == "citation"] == []
        assert "HELIOS-77" not in tokens_cross
        assert "8443" not in tokens_cross
        assert done_cross["route_counts"]["selected"] == 0
        assert done_cross["route_counts"]["units"] == 0
        assert done_cross["knowledge_status"] in {"none", "general_fallback"}

        # (f) Uninitialized assistant_pipeline -> fail-loud 503 KNOWLEDGE_RUNTIME_UNAVAILABLE.
        uninit_app = create_app(cfg=cfg)
        uninit_app.state.assistant_pipeline = None
        async with AsyncClient(
            transport=ASGITransport(app=uninit_app),
            base_url="http://test",
        ) as uninit_client:
            resp_503 = await uninit_client.post(
                "/internal/v1/rag/stream",
                headers=headers,
                json={
                    "workspace_id": str(ws_id),
                    "user_id": str(owner_uid),
                    "query": "Which tracking ticket does Helios use?",
                },
            )
        assert resp_503.status_code == 503
        assert "KNOWLEDGE_RUNTIME_UNAVAILABLE" in resp_503.json()["detail"]


@pytest.mark.asyncio
async def test_source_retriever_layer2_units_metadata_filtering_and_partial_source() -> None:
    """Verify matched_units metadata, exclusion of non-active states, and partial-source flags."""
    sec_active = AuthoritativeSection(
        section_id="sec-active",
        item_id="item-1",
        item_version_id="ver-1",
        source_revision_id="rev-1",
        heading_display="Helios Notes",
        exact_text="Helios API gateway uses port 8443.",
        line_start=1,
        line_end=3,
        char_start=0,
        char_end=36,
        document_title="Helios Doc",
        unreadable_pages=(2, 4),
        is_partial_source=True,
    )

    async def _search_units(
        ws_id: str,
        user_id: str,
        query_text: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        assert ws_id == "ws-1"
        assert user_id == "user-1"
        return [
            {
                "id": "unit-active",
                "section_id": "sec-active",
                "item_id": "item-1",
                "unit_type": "fact",
                "subject_scope": "self_personal",
                "attributed_speaker": None,
                "epistemic_status": "active",
                "stated_source_date": datetime(2026, 12, 1, tzinfo=UTC),
                "event_at": None,
                "due_at": datetime(2026, 12, 31, tzinfo=UTC),
                "valid_from": None,
                "valid_to": None,
                "date_precision": "exact_date",
                "raw_time_expression": "Dec 31",
                "exact_text": "Helios API gateway uses port 8443.",
                "publication_state": "AUTO_PUBLISHED",
                "fts_score": 1.8,
            },
            {
                "id": "unit-review",
                "section_id": "sec-review",
                "item_id": "item-2",
                "unit_type": "preference",
                "exact_text": "Unconfirmed draft preference.",
                "publication_state": "NEEDS_REVIEW",
                "fts_score": 9.9,
            },
            {
                "id": "unit-rejected",
                "section_id": "sec-rejected",
                "item_id": "item-3",
                "unit_type": "fact",
                "exact_text": "Rejected fact.",
                "publication_state": "REJECTED",
                "fts_score": 9.9,
            },
            {
                "id": "unit-historical",
                "section_id": "sec-hist",
                "item_id": "item-4",
                "unit_type": "fact",
                "exact_text": "Old superseded fact.",
                "publication_state": "HISTORICAL",
                "fts_score": 9.9,
            },
        ]

    retriever = SourceRetriever(
        fetch_active_sections_by_ids=lambda ws, ids: [sec_active] if "sec-active" in ids else [],
        search_units_fts=_search_units,
        chunk_fts_search=lambda ws, q, lim: [CandidateHit("sec-active", "item-1", 0.5, "fts")],
    )
    res = await retriever.retrieve(
        workspace_id="ws-1",
        user_id="user-1",
        original_query="Helios port",
        requested_parts=[RequestedPart("P1", "Helios port")],
    )

    assert res.degraded is False
    assert res.route_counts["units"] == 1  # ONLY AUTO_PUBLISHED counted!
    assert [s.section_id for s in res.sections] == ["sec-active"]
    sec = res.sections[0]
    assert sec.is_partial_source is True
    assert sec.unreadable_pages == (2, 4)
    assert sec.metadata["is_partial_source"] is True
    assert len(sec.matched_units) == 1
    mu = sec.matched_units[0]
    assert set(mu.keys()) == {
        "unit_id",
        "unit_type",
        "subject_scope",
        "attributed_speaker",
        "epistemic_status",
        "stated_source_date",
        "event_at",
        "due_at",
        "valid_from",
        "valid_to",
        "date_precision",
        "raw_time_expression",
        "exact_text",
        "publication_state",
    }
    assert mu["unit_id"] == "unit-active"
    assert mu["publication_state"] == "AUTO_PUBLISHED"
    assert mu["stated_source_date"] == "2026-12-01T00:00:00+00:00"
    assert mu["event_at"] is None
    assert mu["due_at"] == "2026-12-31T00:00:00+00:00"
    assert mu["valid_from"] is None
    assert mu["valid_to"] is None
    assert sec.metadata["matched_units"] == [mu]
