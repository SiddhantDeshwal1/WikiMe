"""Real PostgreSQL 16 + Qdrant integration tests for V1_053 Phase 2 generation routing.

Covers:
1. Forward-only migration 0014 rehearsal from a pre-0014 (0001..0013) schema snapshot + idempotency.
2. Single-request ContextVar route snapshot isolation during concurrent generation switch.
3. Backfill interrupt/resume checkpointing and refusal to switch to an unvalidated generation.
4. Legacy INDEXED items skipped by default and explicitly reconstructed with provenance_quality='reconstructed'.
5. Dual-index soak writes (new note + edit), CAS route switch & stale-version rejection, and rollback.
6. Cross-user/cross-workspace isolation across both generations in Qdrant and PostgreSQL.

Skips cleanly when PostgreSQL / Qdrant env vars are not configured.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import math
import os
import pathlib
import shutil
import sys
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
_SCRIPTS_DIR = _SERVICE_ROOT / "scripts"
_BACKFILL_SCRIPT = _SCRIPTS_DIR / "backfill_ingestion_generation.py"

for _p in (str(_SERVICE_ROOT), str(_WIKIME_DB_ROOT), str(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.config import Settings, embedding_fingerprint_from_settings
from app.extraction.runner import SubprocessExtractionRunner
from app.main import build_assistant_pipeline
from app.nvidia.schemas import RerankResult
from app.rag.assistant_pipeline import AssistantRequest
from app.worker import KnowledgeWorkerRunner
from wikime_db import QdrantVectorStore, VectorPoint, close_pool, create_pool
from wikime_db.repositories import (
    IngestRepository,
    JobRepository,
    KnowledgeEvidenceRepository,
    KnowledgeGenerationsRepository,
    KnowledgeSectionsRepository,
    KnowledgeUnitsRepository,
)
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE, make_v2_build_point_id

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_v1_053_gen_routing",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations

_BF_SPEC = importlib.util.spec_from_file_location(
    "backfill_ingestion_generation_gen_routing_test",
    _BACKFILL_SCRIPT,
)
assert _BF_SPEC is not None and _BF_SPEC.loader is not None
backfill_mod = importlib.util.module_from_spec(_BF_SPEC)
sys.modules["backfill_ingestion_generation_gen_routing_test"] = backfill_mod
_BF_SPEC.loader.exec_module(backfill_mod)

PG_DSN = os.getenv("TEST_POSTGRES_URL") or os.getenv("POSTGRES_URL")
QDRANT_URL = os.getenv("TEST_QDRANT_URL") or os.getenv("QDRANT_URL")
TEST_DIM = 16
CHUNK_VECTOR_ROLE = "chunk"

pytestmark = pytest.mark.skipif(
    not PG_DSN or not QDRANT_URL,
    reason=(
        "Real PostgreSQL and Qdrant integration tests require "
        "TEST_POSTGRES_URL/POSTGRES_URL and TEST_QDRANT_URL/QDRANT_URL."
    ),
)


def _deterministic_vec(text: str, dimension: int = TEST_DIM) -> list[float]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    raw: list[float] = []
    counter = 0
    while len(raw) < dimension:
        block = hashlib.sha256(digest + counter.to_bytes(4, "big")).digest()
        for idx in range(0, len(block), 2):
            if len(raw) >= dimension:
                break
            val = int.from_bytes(block[idx : idx + 2], "big")
            raw.append((val / 32767.5) - 1.0)
        counter += 1
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


def _replace_db_name(dsn: str, new_db: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{new_db}", parts.query, parts.fragment))


def _with_search_path(dsn: str, schema: str) -> str:
    parts = urlsplit(dsn)
    sep = "&" if parts.query else ""
    query = f"{parts.query}{sep}options=-csearch_path%3D{schema}"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _make_settings(tmp_path: Path, collection_name: str, *, dimension: int = TEST_DIM) -> Settings:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    assert PG_DSN is not None and QDRANT_URL is not None
    return Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="gen-routing-test-token",
        AI_ENABLED=True,
        ASSISTANT_PIPELINE_ENABLED=True,
        POSTGRES_URL=PG_DSN,
        QDRANT_ENABLED=True,
        QDRANT_URL=QDRANT_URL,
        QDRANT_COLLECTION_NAME=collection_name,
        EMBEDDING_DIMENSION=dimension,
        UPLOAD_STORAGE_ROOT=str(uploads_dir),
        CHUNK_TARGET_TOKENS=200,
        CHUNK_HARD_MAX_TOKENS=400,
        QUERY_PLANNER_MODE="conditional",
        RERANK_RELEVANCE_THRESHOLD=0.10,
        MAX_ANSWER_SEMANTIC_REPAIRS=0,
        MAX_CORRECTIVE_ROUNDS=0,
        MAX_CORRECTIVE_QUERIES=1,
    )


class _DeterministicGenProvider:
    """Zero-network ModelProvider double with optional mid-request synchronization hook."""

    def __init__(
        self,
        *,
        dimension: int = TEST_DIM,
        embed_started_event: asyncio.Event | None = None,
        embed_release_event: asyncio.Event | None = None,
    ) -> None:
        self.dimension = dimension
        self.embed_started_event = embed_started_event
        self.embed_release_event = embed_release_event
        self.last_answer_prompt = ""
        self.seen_evidence_texts: list[str] = []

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
        if input_type == "query" and self.embed_started_event is not None:
            self.embed_started_event.set()
            if self.embed_release_event is not None:
                await asyncio.wait_for(self.embed_release_event.wait(), timeout=10.0)
        return [_deterministic_vec(t, self.dimension) for t in texts]

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        q_tokens = {
            tok.casefold()
            for tok in "".join(ch if ch.isalnum() or ch == "-" else " " for ch in query).split()
            if len(tok) >= 3
        }
        results: list[RerankResult] = []
        for idx, passage in enumerate(passages):
            p_lower = passage.casefold()
            overlap = sum(1 for tok in q_tokens if tok in p_lower)
            score = min(0.98, 0.55 + 0.1 * overlap) if overlap > 0 else 0.45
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
        return json.dumps({"units": []})

    async def generate_structured(self, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("generate_structured not expected in generation routing tests")

    def _extract_first_evidence_snippet(self, usr_prompt: str) -> tuple[str, str]:
        """Extract (eid, first non-empty line) from evidence blocks in prompt."""
        import re

        m = re.search(r"\[(E\d+)\][^\n]*\n(?:<[^>]+>\s*)?([^\n<]+)", usr_prompt)
        if m:
            return m.group(1), m.group(2).strip()
        return "E1", "Saved note detail."

    async def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        enable_thinking: bool | None = False,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        sys_prompt = str(messages[0]["content"]) if messages else ""
        usr_prompt = str(messages[1]["content"]) if len(messages) > 1 else ""

        if "strict span-grounded evidence answerability assessor" in sys_prompt:
            eid, snippet = self._extract_first_evidence_snippet(usr_prompt)
            yield json.dumps(
                {
                    "status": "covered",
                    "supporting_eids": [eid],
                    "exact_quotes": [snippet],
                    "reason": "Evidence directly covers the requested part.",
                }
            )
            return

        if "strict factual entailment verifier" in sys_prompt:
            import re

            part_ids: list[str] = []
            if "<requested_parts>" in usr_prompt and "</requested_parts>" in usr_prompt:
                section = usr_prompt.split("<requested_parts>", 1)[1].split(
                    "</requested_parts>", 1
                )[0]
                for line in section.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("- ") and ":" in stripped:
                        pid = stripped[2:].split(":", 1)[0].strip()
                        if pid:
                            part_ids.append(pid)
            if not part_ids:
                part_ids = ["P1"]

            eids = re.findall(r"\[(E\d+)\]", usr_prompt)
            chosen_eid = eids[0] if eids else "E1"
            _, snippet = self._extract_first_evidence_snippet(usr_prompt)
            yield json.dumps(
                {
                    "claims": [
                        {
                            "unit_index": 0,
                            "claim": f"{snippet} [{chosen_eid}]",
                            "verdict": "SUPPORTED",
                            "cited_eids": [chosen_eid],
                            "supporting_quote": snippet,
                            "reason": "Verbatim match from evidence.",
                        }
                    ],
                    "part_verdicts": [
                        {"part_id": pid, "status": "ANSWERED", "reason": "Covered."}
                        for pid in part_ids
                    ],
                    "coverage_omissions": [],
                }
            )
            return

        if "<document_evidence>" in usr_prompt or "[E1]" in usr_prompt:
            self.last_answer_prompt = usr_prompt
            self.seen_evidence_texts.append(usr_prompt)
            eid, snippet = self._extract_first_evidence_snippet(usr_prompt)
            # Echo key markers present in the retrieved evidence so tests can inspect provenance.
            yield f"{snippet} [{eid}]"
            return

        yield "No matching notes found."


@pytest_asyncio.fixture(scope="module")
async def _ensure_migrated() -> None:
    assert PG_DSN is not None
    await run_migrations(PG_DSN, DEFAULT_MIGRATIONS_DIR, max_retries=5, retry_delay_seconds=0.5)


@pytest_asyncio.fixture
async def pg_pool(_ensure_migrated: None) -> AsyncIterator[asyncpg.Pool]:
    assert PG_DSN is not None
    pool = await create_pool(PG_DSN, min_size=1, max_size=8)
    try:
        yield pool
    finally:
        await close_pool(pool)


@pytest_asyncio.fixture
async def qdrant_client() -> AsyncIterator[AsyncQdrantClient]:
    assert QDRANT_URL is not None
    client = AsyncQdrantClient(url=QDRANT_URL)
    try:
        yield client
    finally:
        await client.close()


async def _create_tenant(
    conn: asyncpg.Connection,
    *,
    prefix: str,
) -> dict[str, uuid.UUID]:
    org_id = await conn.fetchval(
        "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
        f"{prefix}-org-{uuid.uuid4().hex[:8]}",
    )
    ws_id = await conn.fetchval(
        "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
        org_id,
        f"{prefix}-ws-{uuid.uuid4().hex[:8]}",
    )
    user_id = await conn.fetchval(
        "INSERT INTO users (email, display_name) VALUES ($1, $2) RETURNING id;",
        f"{prefix}-{uuid.uuid4().hex[:8]}@example.test",
        f"{prefix} User",
    )
    await conn.execute(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
        ws_id,
        user_id,
    )
    return {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}


async def _cleanup_org(pg_pool: asyncpg.Pool, org_id: uuid.UUID | None) -> None:
    if org_id is None:
        return
    async with pg_pool.acquire() as conn:
        await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)


async def _drop_collections(client: AsyncQdrantClient, names: Sequence[str]) -> None:
    for col in names:
        with contextlib.suppress(Exception):
            if await client.collection_exists(col):
                await client.delete_collection(col)


async def _seed_item_with_source_revision(
    conn: asyncpg.Connection,
    *,
    org_id: uuid.UUID,
    ws_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    source_text: str,
) -> dict[str, uuid.UUID]:
    item_id = await conn.fetchval(
        """
        INSERT INTO items (org_id, workspace_id, user_id, title, source_kind, lifecycle_status)
        VALUES ($1, $2, $3, $4, 'markdown', 'INDEXED')
        RETURNING id;
        """,
        org_id,
        ws_id,
        user_id,
        title,
    )
    item_version_id = await conn.fetchval(
        """
        INSERT INTO item_versions (
            item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status
        )
        VALUES ($1, $2, $3, 1, $4, 'seed', $5, 'INDEXED')
        RETURNING id;
        """,
        item_id,
        ws_id,
        user_id,
        title,
        source_text,
    )
    src_rev_id = await conn.fetchval(
        """
        INSERT INTO knowledge_source_revisions (
            workspace_id, user_id, source_kind, exact_text, exact_sha256, metadata
        )
        VALUES ($1, $2, 'pasted_text', $3, $4, '{}'::jsonb)
        RETURNING id;
        """,
        ws_id,
        user_id,
        source_text,
        hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
    )
    await conn.execute(
        """
        INSERT INTO memory_version_sources (
            item_version_id, source_revision_id, workspace_id, user_id, source_role
        )
        VALUES ($1, $2, $3, $4, 'primary');
        """,
        item_version_id,
        src_rev_id,
        ws_id,
        user_id,
    )
    await conn.execute(
        "UPDATE items SET current_version_id = $2 WHERE id = $1;",
        item_id,
        item_version_id,
    )
    return {
        "item_id": item_id,
        "item_version_id": item_version_id,
        "source_revision_id": src_rev_id,
    }


async def _seed_generation_build(
    *,
    pg_pool: asyncpg.Pool,
    store: QdrantVectorStore,
    generation_id: uuid.UUID,
    generation_label: str,
    embedding_fingerprint: str,
    ws_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
    item_version_id: uuid.UUID,
    source_revision_id: uuid.UUID,
    heading: str,
    exact_text: str,
    identifier: str | None = None,
    dimension: int = TEST_DIM,
    activate_item: bool = False,
) -> dict[str, Any]:
    """Insert a complete PG build (section, chunk, optional identifier, unit) + Qdrant point + manifest."""
    evidence_repo = KnowledgeEvidenceRepository(pg_pool)
    sections_repo = KnowledgeSectionsRepository(pg_pool)
    units_repo = KnowledgeUnitsRepository(pg_pool)
    gens_repo = KnowledgeGenerationsRepository(pg_pool)

    await store.ensure_collection()
    manifest_fp = hashlib.sha256(
        f"{generation_id}|{item_id}|{item_version_id}|{source_revision_id}|{exact_text}".encode()
    ).hexdigest()
    ts = datetime.now(UTC)
    vec = _deterministic_vec(exact_text, dimension)

    async with pg_pool.acquire() as conn, conn.transaction():
        build_row = await evidence_repo.create_index_build(
            item_id=item_id,
            item_version_id=item_version_id,
            workspace_id=ws_id,
            user_id=user_id,
            manifest_fingerprint=manifest_fp,
            manifest_json={
                "source": "test_v1_053_generation_routing",
                "generation_label": generation_label,
                "embedding_fingerprint": embedding_fingerprint,
                "source_revision_id": str(source_revision_id),
            },
            expected_summary_count=0,
            expected_chunk_count=1,
            expected_identifier_count=1 if identifier else 0,
            embedding_fingerprint=embedding_fingerprint,
            generation_label=generation_label,
            now=ts,
            conn=conn,
        )
        build_id = build_row["id"]
        await conn.execute(
            """
            UPDATE knowledge_index_builds
            SET state = 'BUILDING',
                expected_section_count = 1,
                expected_unit_count = 1,
                updated_at = $2
            WHERE id = $1;
            """,
            build_id,
            ts,
        )
        inserted_sections = await sections_repo.insert_build_sections(
            build_id=build_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_revision_id,
            workspace_id=ws_id,
            user_id=user_id,
            sections=[
                {
                    "section_order": 0,
                    "parent_section_order": None,
                    "heading_display": heading,
                    "heading_path": [heading],
                    "exact_text": exact_text,
                    "line_start": 1,
                    "line_end": max(1, exact_text.count("\n") + 1),
                    "char_start": 0,
                    "char_end": len(exact_text),
                    "token_count": max(1, len(exact_text.split())),
                }
            ],
            conn=conn,
        )
        sec_id = inserted_sections[0]["id"]
        point_id = make_v2_build_point_id(build_id, CHUNK_VECTOR_ROLE, source_revision_id, 0)
        inserted_chunks = await evidence_repo.insert_build_chunks(
            build_id=build_id,
            workspace_id=ws_id,
            user_id=user_id,
            chunks=[
                {
                    "source_revision_id": source_revision_id,
                    "chunk_index": 0,
                    "section_heading_path": [heading],
                    "exact_text": exact_text,
                    "contextual_prefix": heading,
                    "retrieval_text": f"{heading}\n{exact_text}",
                    "exact_token_count": max(1, len(exact_text.split())),
                    "retrieval_token_count": max(1, len(exact_text.split())),
                    "source_spans": [
                        {
                            "char_start": 0,
                            "char_end": len(exact_text),
                            "line_start": 1,
                            "line_end": 1,
                        }
                    ],
                    "qdrant_point_id": point_id,
                }
            ],
            conn=conn,
        )
        chunk_id = inserted_chunks[0]["id"]
        await conn.execute(
            "UPDATE knowledge_chunks SET section_id = $2, line_start = 1, line_end = 1 WHERE id = $1;",
            chunk_id,
            sec_id,
        )
        if identifier:
            idx = exact_text.find(identifier)
            start = idx if idx >= 0 else 0
            end = start + len(identifier)
            await evidence_repo.insert_chunk_identifiers(
                build_id=build_id,
                workspace_id=ws_id,
                user_id=user_id,
                identifiers=[
                    {
                        "chunk_id": chunk_id,
                        "source_revision_id": source_revision_id,
                        "exact_identifier": identifier,
                        "folded_identifier": identifier.casefold(),
                        "char_start": start,
                        "char_end": end,
                    }
                ],
                conn=conn,
            )
        inserted_units = await units_repo.insert_build_units(
            build_id=build_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_revision_id,
            workspace_id=ws_id,
            user_id=user_id,
            units=[
                {
                    "section_id": sec_id,
                    "extraction_origin": "deterministic_structural",
                    "unit_type": "fact",
                    "subject": heading,
                    "subject_scope": "self_personal",
                    "epistemic_status": "active",
                    "exact_text": exact_text,
                    "source_spans": [
                        {
                            "char_start": 0,
                            "char_end": len(exact_text),
                            "line_start": 1,
                            "line_end": max(1, exact_text.count("\n") + 1),
                        }
                    ],
                    "publication_state": "AUTO_PUBLISHED",
                }
            ],
            conn=conn,
        )
        unit_id = inserted_units[0]["id"]

        await conn.execute(
            """
            UPDATE knowledge_index_builds
            SET state = $2,
                validated_at = $3,
                activated_at = CASE WHEN $4 THEN $3 ELSE activated_at END,
                updated_at = $3
            WHERE id = $1;
            """,
            build_id,
            "ACTIVE" if activate_item else "VALIDATED",
            ts,
            activate_item,
        )
        if activate_item:
            await conn.execute(
                "UPDATE items SET active_knowledge_build_id = $2, current_version_id = $3 WHERE id = $1;",
                item_id,
                build_id,
                item_version_id,
            )

        await gens_repo.record_generation_build(
            generation_id=generation_id,
            workspace_id=ws_id,
            user_id=user_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_revision_id,
            build_id=build_id,
            is_active=True,
            now=ts,
            conn=conn,
        )

    await store.upsert_version_points(
        points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=item_version_id,
                workspace_id=ws_id,
                user_id=user_id,
                vector_role=CHUNK_VECTOR_ROLE,
                vector=vec,
                status="INDEXED",
                chunk_index=0,
                point_id=point_id,
                payload={
                    "section_id": str(sec_id),
                    "chunk_id": str(chunk_id),
                    "heading_display": heading,
                    "section_heading_path": [heading],
                    "generation_label": generation_label,
                    "embedding_fingerprint": embedding_fingerprint,
                },
                build_id=build_id,
                source_revision_id=source_revision_id,
            )
        ]
    )
    return {
        "build_id": build_id,
        "section_id": sec_id,
        "chunk_id": chunk_id,
        "unit_id": unit_id,
        "point_id": point_id,
        "vector": vec,
    }


async def _collect_stream(pipeline: Any, request: AssistantRequest) -> list[Any]:
    events: list[Any] = []
    async for evt in pipeline.stream(request):
        events.append(evt)
    return events


def _joined_tokens(events: Sequence[Any]) -> str:
    return "".join(
        str(e.data.get("text") or "") for e in events if getattr(e, "event", None) == "token"
    )


def _done_payload(events: Sequence[Any]) -> dict[str, Any]:
    for evt in reversed(events):
        if getattr(evt, "event", None) == "done":
            return dict(evt.data)
    raise AssertionError(f"Expected done event, got: {[e.event for e in events]}")


@pytest.mark.asyncio
async def test_migration_0014_rehearsal_from_pre_0014_snapshot(tmp_path: Path) -> None:
    """Apply 0001..0013 to an isolated DB/schema, seed rows, apply 0014 twice, verify preserved."""
    assert PG_DSN is not None
    pre_dir = tmp_path / "pre_0014_migrations"
    pre_dir.mkdir(parents=True, exist_ok=True)
    migration_files = sorted(DEFAULT_MIGRATIONS_DIR.glob("*.sql"))
    pre_files = [p for p in migration_files if not p.name.startswith("0014_")]
    mig_0014 = DEFAULT_MIGRATIONS_DIR / "0014_generation_manifest.sql"
    assert len(pre_files) == 13, [p.name for p in pre_files]
    assert mig_0014.exists()
    for sql_file in pre_files:
        shutil.copy2(sql_file, pre_dir / sql_file.name)

    temp_db_name = f"wikime_mig0014_{uuid.uuid4().hex[:10]}"
    temp_schema_name: str | None = None
    use_temp_db = False
    admin_conn = await asyncpg.connect(PG_DSN)
    target_dsn: str
    try:
        try:
            await admin_conn.execute(f'CREATE DATABASE "{temp_db_name}";')
            use_temp_db = True
            target_dsn = _replace_db_name(PG_DSN, temp_db_name)
        except asyncpg.InsufficientPrivilegeError:
            temp_schema_name = f"mig0014_{uuid.uuid4().hex[:10]}"
            await admin_conn.execute(f'CREATE SCHEMA "{temp_schema_name}";')
            target_dsn = _with_search_path(PG_DSN, temp_schema_name)

        # 1. Run pre-0014 migrations (0001..0013).
        applied_pre = await run_migrations(
            target_dsn, pre_dir, max_retries=2, retry_delay_seconds=0.2, app_role=""
        )
        assert len(applied_pre) == 13

        conn = await asyncpg.connect(target_dsn)
        try:
            assert (
                await conn.fetchval("SELECT to_regclass('knowledge_generations');") is None
            )
            tenant = await _create_tenant(conn, prefix="pre0014")
            seeded_text = "Pre-0014 preserved note text PRE0014-KEEP."
            item_id = await conn.fetchval(
                """
                INSERT INTO items (org_id, workspace_id, user_id, title, source_kind, lifecycle_status)
                VALUES ($1, $2, $3, 'Pre-0014 Item', 'markdown', 'INDEXED')
                RETURNING id;
                """,
                tenant["org_id"],
                tenant["workspace_id"],
                tenant["user_id"],
            )
            ver_id = await conn.fetchval(
                """
                INSERT INTO item_versions (
                    item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status
                )
                VALUES ($1, $2, $3, 1, 'Pre-0014 Item', 'seed', $4, 'INDEXED')
                RETURNING id;
                """,
                item_id,
                tenant["workspace_id"],
                tenant["user_id"],
                seeded_text,
            )
            await conn.execute(
                "UPDATE items SET current_version_id = $2 WHERE id = $1;",
                item_id,
                ver_id,
            )

            # 2. Replay 0014_generation_manifest.sql twice directly to prove idempotency.
            sql_0014 = mig_0014.read_text(encoding="utf-8")
            await conn.execute(sql_0014)
            await conn.execute(sql_0014)

            for table_name in (
                "knowledge_generations",
                "knowledge_generation_builds",
                "workspace_generation_routes",
            ):
                assert await conn.fetchval("SELECT to_regclass($1);", table_name) is not None

            # 3. Existing pre-0014 rows remain intact.
            preserved_item = await conn.fetchrow(
                "SELECT title, current_version_id, lifecycle_status FROM items WHERE id = $1;",
                item_id,
            )
            assert preserved_item is not None
            assert preserved_item["title"] == "Pre-0014 Item"
            assert preserved_item["current_version_id"] == ver_id
            assert preserved_item["lifecycle_status"] == "INDEXED"

            preserved_text = await conn.fetchval(
                "SELECT extracted_text FROM item_versions WHERE id = $1;", ver_id
            )
            assert preserved_text == seeded_text
        finally:
            await conn.close()

        # 4. Also verify full run_migrations (0001..0014) succeeds cleanly after manual SQL replay.
        applied_full = await run_migrations(
            target_dsn,
            DEFAULT_MIGRATIONS_DIR,
            max_retries=2,
            retry_delay_seconds=0.2,
            app_role="",
        )
        assert applied_full == ["0014_generation_manifest.sql"]
    finally:
        with contextlib.suppress(Exception):
            if use_temp_db:
                await admin_conn.execute(
                    """
                    SELECT pg_terminate_backend(pid)
                    FROM pg_stat_activity
                    WHERE datname = $1 AND pid <> pg_backend_pid();
                    """,
                    temp_db_name,
                )
                await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_db_name}";')
            elif temp_schema_name is not None:
                await admin_conn.execute(f'DROP SCHEMA IF EXISTS "{temp_schema_name}" CASCADE;')
        await admin_conn.close()


@pytest.mark.asyncio
async def test_single_request_snapshot_does_not_mix_generations_on_concurrent_switch(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    qdrant_client: AsyncQdrantClient,
) -> None:
    """In-flight request stays pinned to gen A (PG + Qdrant) even after route switches to gen B."""
    col_a = f"test_snap_a_{uuid.uuid4().hex[:10]}"
    col_b = f"test_snap_b_{uuid.uuid4().hex[:10]}"
    org_id: uuid.UUID | None = None
    try:
        store_a = QdrantVectorStore(client=qdrant_client, collection_name=col_a, dimension=TEST_DIM)
        store_b = QdrantVectorStore(client=qdrant_client, collection_name=col_b, dimension=TEST_DIM)
        cfg = _make_settings(tmp_path, col_a, dimension=TEST_DIM)
        fp = embedding_fingerprint_from_settings(cfg).generation_fingerprint

        gens_repo = KnowledgeGenerationsRepository(pg_pool)
        gen_a = await gens_repo.create_or_get_generation(
            generation_label=f"gen_a_{uuid.uuid4().hex[:8]}",
            collection_name=col_a,
            embedding_provider=cfg.EMBEDDING_PROVIDER,
            embedding_model=cfg.EMBEDDING_MODEL,
            embedding_fingerprint=fp,
            embedding_dimension=TEST_DIM,
            status="BUILDING",
        )
        gen_b = await gens_repo.create_or_get_generation(
            generation_label=f"gen_b_{uuid.uuid4().hex[:8]}",
            collection_name=col_b,
            embedding_provider=cfg.EMBEDDING_PROVIDER,
            embedding_model=cfg.EMBEDDING_MODEL,
            embedding_fingerprint=fp,
            embedding_dimension=TEST_DIM,
            status="BUILDING",
        )
        await gens_repo.mark_generation_validated(generation_id=gen_a["id"], parity_report={"ok": True})
        await gens_repo.mark_generation_validated(generation_id=gen_b["id"], parity_report={"ok": True})

        async with pg_pool.acquire() as conn:
            tenant = await _create_tenant(conn, prefix="snap")
            org_id = tenant["org_id"]
            ws_id = tenant["workspace_id"]
            user_id = tenant["user_id"]
            text_a = "Release codename ALPHA-MARKER-111 uses port 7111."
            text_b = "Release codename BETA-MARKER-222 uses port 7222."
            item_a = await _seed_item_with_source_revision(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="Release Codename",
                source_text=text_a,
            )
            item_id = item_a["item_id"]
            ver_b_id = await conn.fetchval(
                """
                INSERT INTO item_versions (
                    item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status
                )
                VALUES ($1, $2, $3, 2, 'Release Codename', 'v2', $4, 'INDEXED')
                RETURNING id;
                """,
                item_id,
                ws_id,
                user_id,
                text_b,
            )
            rev_b_id = await conn.fetchval(
                """
                INSERT INTO knowledge_source_revisions (
                    workspace_id, user_id, source_kind, exact_text, exact_sha256, metadata
                )
                VALUES ($1, $2, 'pasted_text', $3, $4, '{}'::jsonb)
                RETURNING id;
                """,
                ws_id,
                user_id,
                text_b,
                hashlib.sha256(text_b.encode("utf-8")).hexdigest(),
            )
            await conn.execute(
                """
                INSERT INTO memory_version_sources (
                    item_version_id, source_revision_id, workspace_id, user_id, source_role
                )
                VALUES ($1, $2, $3, $4, 'primary');
                """,
                ver_b_id,
                rev_b_id,
                ws_id,
                user_id,
            )

        await _seed_generation_build(
            pg_pool=pg_pool,
            store=store_a,
            generation_id=gen_a["id"],
            generation_label=gen_a["generation_label"],
            embedding_fingerprint=fp,
            ws_id=ws_id,
            user_id=user_id,
            item_id=item_id,
            item_version_id=item_a["item_version_id"],
            source_revision_id=item_a["source_revision_id"],
            heading="Release Codename",
            exact_text=text_a,
            identifier="ALPHA-MARKER-111",
            activate_item=True,
        )
        await _seed_generation_build(
            pg_pool=pg_pool,
            store=store_b,
            generation_id=gen_b["id"],
            generation_label=gen_b["generation_label"],
            embedding_fingerprint=fp,
            ws_id=ws_id,
            user_id=user_id,
            item_id=item_id,
            item_version_id=ver_b_id,
            source_revision_id=rev_b_id,
            heading="Release Codename",
            exact_text=text_b,
            identifier="BETA-MARKER-222",
            activate_item=False,
        )

        snap_init = await gens_repo.initialize_workspace_route(
            workspace_id=ws_id,
            active_generation_id=gen_a["id"],
            updated_by="test_init",
        )
        assert snap_init.route_version == 1
        assert snap_init.generation_id == gen_a["id"]

        embed_started = asyncio.Event()
        embed_release = asyncio.Event()
        provider = _DeterministicGenProvider(
            dimension=TEST_DIM,
            embed_started_event=embed_started,
            embed_release_event=embed_release,
        )
        pipeline = build_assistant_pipeline(
            cfg=cfg,
            pg_pool=pg_pool,
            vector_store=store_a,
            model_provider=provider,
        )

        async def _switch_mid_request() -> None:
            await asyncio.wait_for(embed_started.wait(), timeout=10.0)
            switched = await gens_repo.switch_workspace_route(
                workspace_id=ws_id,
                expected_route_version=1,
                target_generation_id=gen_b["id"],
                updated_by="concurrent_switch",
            )
            assert switched.generation_id == gen_b["id"]
            assert switched.collection_name == col_b
            assert switched.route_version == 2
            embed_release.set()

        req1 = AssistantRequest(
            request_id=f"req-inflight-{uuid.uuid4().hex[:8]}",
            workspace_id=str(ws_id),
            user_id=str(user_id),
            query="What is the Release Codename and port?",
        )
        events1, _ = await asyncio.gather(
            _collect_stream(pipeline, req1),
            _switch_mid_request(),
        )
        done1 = _done_payload(events1)
        answer1 = _joined_tokens(events1)
        assert done1["generation_id"] == str(gen_a["id"])
        assert done1["collection_name"] == col_a
        assert done1["route_version"] == 1
        assert "ALPHA-MARKER-111" in answer1
        assert "BETA-MARKER-222" not in answer1

        # Next request after switch resolves cleanly and strictly to gen B.
        provider.embed_started_event = None
        provider.embed_release_event = None
        req2 = AssistantRequest(
            request_id=f"req-after-{uuid.uuid4().hex[:8]}",
            workspace_id=str(ws_id),
            user_id=str(user_id),
            query="What is the Release Codename and port?",
        )
        events2 = await _collect_stream(pipeline, req2)
        done2 = _done_payload(events2)
        answer2 = _joined_tokens(events2)
        assert done2["generation_id"] == str(gen_b["id"])
        assert done2["collection_name"] == col_b
        assert done2["route_version"] == 2
        assert "BETA-MARKER-222" in answer2
        assert "ALPHA-MARKER-111" not in answer2
    finally:
        await _cleanup_org(pg_pool, org_id)
        await _drop_collections(qdrant_client, (col_a, col_b))


@pytest.mark.asyncio
async def test_backfill_interrupt_resume_and_unvalidated_switch_refused(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    qdrant_client: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shadow backfill supports interrupt/resume checkpoints; unvalidated generation cannot cut over."""
    assert PG_DSN is not None and QDRANT_URL is not None
    monkeypatch.setenv("WIKIME_ALLOW_FAKE_EMBEDDER", "1")
    target_col = f"test_bf_target_{uuid.uuid4().hex[:10]}"
    rollback_col = f"test_bf_rb_{uuid.uuid4().hex[:10]}"
    gen_label = f"gen_bf_{uuid.uuid4().hex[:8]}"
    ckpt_path = tmp_path / "bf_checkpoint.json"
    org_id: uuid.UUID | None = None
    try:
        async with pg_pool.acquire() as conn:
            tenant = await _create_tenant(conn, prefix="bfres")
            org_id = tenant["org_id"]
            ws_id = tenant["workspace_id"]
            user_id = tenant["user_id"]
            await _seed_item_with_source_revision(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="First Doc",
                source_text="# First\n\nFirst document body FIRST-BF-101.\n",
            )
            await _seed_item_with_source_revision(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="Second Doc",
                source_text="# Second\n\nSecond document body SECOND-BF-202.\n",
            )

        gens_repo = KnowledgeGenerationsRepository(pg_pool)
        cfg = _make_settings(tmp_path, rollback_col, dimension=TEST_DIM)
        rb_gen = await gens_repo.create_or_get_generation(
            generation_label=f"rb_{uuid.uuid4().hex[:8]}",
            collection_name=rollback_col,
            embedding_provider="fake-sha256",
            embedding_model="sha256-unit-vector",
            embedding_fingerprint=embedding_fingerprint_from_settings(
                cfg,
                provider="fake-sha256",
                model="sha256-unit-vector",
                model_version="sha256-unit-vector",
                dimension=TEST_DIM,
            ).generation_fingerprint,
            embedding_dimension=TEST_DIM,
            status="BUILDING",
        )
        await gens_repo.mark_generation_validated(
            generation_id=rb_gen["id"], parity_report={"ok": True}
        )
        await gens_repo.initialize_workspace_route(
            workspace_id=ws_id,
            active_generation_id=rb_gen["id"],
        )

        # Interrupt after 1 item.
        run1 = await backfill_mod.run_backfill(
            postgres_url=PG_DSN,
            qdrant_url=QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=TEST_DIM,
            limit=1,
            checkpoint_file=ckpt_path,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert run1.items_scanned == 1
        assert run1.items_backfilled == 1
        assert run1.items_failed == 0
        assert ckpt_path.exists()
        ckpt_data = json.loads(ckpt_path.read_text(encoding="utf-8"))
        assert len(ckpt_data["completed_item_ids"]) == 1

        shadow_gen = await gens_repo.get_generation(generation_label=gen_label)
        assert shadow_gen is not None
        assert shadow_gen["parity_status"] == "PENDING"
        assert shadow_gen["status"] == "BUILDING"

        # Unvalidated generation MUST be refused by switch_workspace_route.
        with pytest.raises(ValueError, match="not eligible for cutover"):
            await gens_repo.switch_workspace_route(
                workspace_id=ws_id,
                expected_route_version=1,
                target_generation_id=shadow_gen["id"],
            )

        # Resume to completion.
        run2 = await backfill_mod.run_backfill(
            postgres_url=PG_DSN,
            qdrant_url=QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=TEST_DIM,
            checkpoint_file=ckpt_path,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert run2.items_scanned == 2
        assert run2.items_skipped_checkpoint == 1
        assert run2.items_backfilled == 1
        assert run2.items_failed == 0
        assert run2.parity_ok is True

        verify_report = await backfill_mod.run_verify_only(
            postgres_url=PG_DSN,
            qdrant_url=QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=TEST_DIM,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert verify_report["passed"] is True, verify_report
        assert verify_report["revisions_verified"] == 2
        assert verify_report["generation_marked_validated"] is True

        # Cutover now succeeds cleanly.
        switched = await gens_repo.switch_workspace_route(
            workspace_id=ws_id,
            expected_route_version=1,
            target_generation_id=shadow_gen["id"],
        )
        assert switched.generation_id == shadow_gen["id"]
        assert switched.route_version == 2
    finally:
        await _cleanup_org(pg_pool, org_id)
        await _drop_collections(qdrant_client, (target_col, rollback_col))


@pytest.mark.asyncio
async def test_legacy_items_skipped_by_default_and_reconstructed_explicitly(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    qdrant_client: AsyncQdrantClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy INDEXED items lacking revisions are skipped by default and cited when reconstructed."""
    assert PG_DSN is not None and QDRANT_URL is not None
    monkeypatch.setenv("WIKIME_ALLOW_FAKE_EMBEDDER", "1")
    target_col = f"test_legacy_target_{uuid.uuid4().hex[:10]}"
    rollback_col = f"test_legacy_rb_{uuid.uuid4().hex[:10]}"
    gen_label = f"gen_legacy_{uuid.uuid4().hex[:8]}"
    org_id: uuid.UUID | None = None
    try:
        legacy_text = "# Legacy Archive\n\nLegacy archive token LEGACY-TOKEN-777 is preserved.\n"
        async with pg_pool.acquire() as conn:
            tenant = await _create_tenant(conn, prefix="legacy")
            org_id = tenant["org_id"]
            ws_id = tenant["workspace_id"]
            user_id = tenant["user_id"]
            legacy_item_id = await conn.fetchval(
                """
                INSERT INTO items (org_id, workspace_id, user_id, title, source_kind, lifecycle_status)
                VALUES ($1, $2, $3, 'Legacy Archive', 'pasted_text', 'INDEXED')
                RETURNING id;
                """,
                org_id,
                ws_id,
                user_id,
            )
            legacy_ver_id = await conn.fetchval(
                """
                INSERT INTO item_versions (
                    item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status
                )
                VALUES ($1, $2, $3, 1, 'Legacy Archive', 'legacy', $4, 'INDEXED')
                RETURNING id;
                """,
                legacy_item_id,
                ws_id,
                user_id,
                legacy_text,
            )
            await conn.execute(
                "UPDATE items SET current_version_id = $2 WHERE id = $1;",
                legacy_item_id,
                legacy_ver_id,
            )

        cfg = _make_settings(tmp_path, target_col, dimension=TEST_DIM)
        provider = _DeterministicGenProvider(dimension=TEST_DIM)

        async def _embed_passages(texts: list[str]) -> list[list[float]]:
            return await provider.embed_texts(
                texts, input_type="passage", model=cfg.EMBEDDING_MODEL
            )

        # 1. Default run skips legacy item and fabricates zero revisions.
        default_summary = await backfill_mod.run_backfill(
            postgres_url=PG_DSN,
            qdrant_url=QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=TEST_DIM,
            workspace_id=str(ws_id),
            include_legacy_reconstructed=False,
            embedder=_embed_passages,
            cfg=cfg,
        )
        assert default_summary.items_scanned == 0
        assert default_summary.items_backfilled == 0
        assert any(
            entry["item_id"] == str(legacy_item_id)
            and entry["reason"] == "MISSING_SOURCE_REVISION"
            for entry in default_summary.skipped_legacy_items
        )
        async with pg_pool.acquire() as conn:
            assert (
                await conn.fetchval(
                    "SELECT COUNT(*) FROM knowledge_source_revisions WHERE workspace_id = $1;",
                    ws_id,
                )
                == 0
            )

        # 2. Explicit --include-legacy-reconstructed creates provenance_quality='reconstructed' revision.
        recon_summary = await backfill_mod.run_backfill(
            postgres_url=PG_DSN,
            qdrant_url=QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=TEST_DIM,
            workspace_id=str(ws_id),
            include_legacy_reconstructed=True,
            embedder=_embed_passages,
            cfg=cfg,
        )
        assert recon_summary.items_scanned == 1
        assert recon_summary.items_backfilled == 1
        assert recon_summary.items_failed == 0
        assert recon_summary.parity_ok is True

        async with pg_pool.acquire() as conn:
            prov = await conn.fetchval(
                """
                SELECT provenance_quality
                FROM knowledge_source_revisions
                WHERE workspace_id = $1 AND user_id = $2;
                """,
                ws_id,
                user_id,
            )
            assert prov == "reconstructed"
            active_build = await conn.fetchval(
                "SELECT active_knowledge_build_id FROM items WHERE id = $1;",
                legacy_item_id,
            )
            assert active_build is None

        verify_report = await backfill_mod.run_verify_only(
            postgres_url=PG_DSN,
            qdrant_url=QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=TEST_DIM,
            workspace_id=str(ws_id),
            cfg=cfg,
        )
        assert verify_report["passed"] is True, verify_report
        assert verify_report["revisions_verified"] == 1

        # 3. Switch workspace route to validated shadow generation and retrieve with citation.
        gens_repo = KnowledgeGenerationsRepository(pg_pool)
        shadow_gen = await gens_repo.get_generation(generation_label=gen_label)
        assert shadow_gen is not None
        await gens_repo.initialize_workspace_route(
            workspace_id=ws_id,
            active_generation_id=shadow_gen["id"],
        )

        target_store = QdrantVectorStore(
            client=qdrant_client, collection_name=target_col, dimension=TEST_DIM
        )
        pipeline = build_assistant_pipeline(
            cfg=cfg,
            pg_pool=pg_pool,
            vector_store=target_store,
            model_provider=provider,
        )
        events = await _collect_stream(
            pipeline,
            AssistantRequest(
                request_id=f"req-legacy-{uuid.uuid4().hex[:8]}",
                workspace_id=str(ws_id),
                user_id=str(user_id),
                query="What is the Legacy Archive token LEGACY-TOKEN-777?",
            ),
        )
        citations = [e for e in events if e.event == "citation"]
        answer = _joined_tokens(events)
        assert len(citations) >= 1, events
        assert "LEGACY-TOKEN-777" in answer
    finally:
        await _cleanup_org(pg_pool, org_id)
        await _drop_collections(qdrant_client, (target_col, rollback_col))


@pytest.mark.asyncio
async def test_dual_index_soak_writes_cas_switch_and_rollback(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    qdrant_client: AsyncQdrantClient,
) -> None:
    """During soak, new + edited notes dual-index; CAS switch & rollback keep all notes answerable."""
    col_a = f"test_soak_a_{uuid.uuid4().hex[:10]}"
    col_b = f"test_soak_b_{uuid.uuid4().hex[:10]}"
    org_id: uuid.UUID | None = None
    try:
        store_a = QdrantVectorStore(client=qdrant_client, collection_name=col_a, dimension=TEST_DIM)
        store_b = QdrantVectorStore(client=qdrant_client, collection_name=col_b, dimension=TEST_DIM)
        await store_a.ensure_collection()
        await store_b.ensure_collection()

        cfg = _make_settings(tmp_path, col_a, dimension=TEST_DIM)
        fp = embedding_fingerprint_from_settings(cfg).generation_fingerprint
        gens_repo = KnowledgeGenerationsRepository(pg_pool)

        gen_a = await gens_repo.create_or_get_generation(
            generation_label=f"soak_a_{uuid.uuid4().hex[:8]}",
            collection_name=col_a,
            embedding_provider=cfg.EMBEDDING_PROVIDER,
            embedding_model=cfg.EMBEDDING_MODEL,
            embedding_fingerprint=fp,
            embedding_dimension=TEST_DIM,
            status="BUILDING",
        )
        gen_b = await gens_repo.create_or_get_generation(
            generation_label=f"soak_b_{uuid.uuid4().hex[:8]}",
            collection_name=col_b,
            embedding_provider=cfg.EMBEDDING_PROVIDER,
            embedding_model=cfg.EMBEDDING_MODEL,
            embedding_fingerprint=fp,
            embedding_dimension=TEST_DIM,
            status="BUILDING",
        )
        await gens_repo.mark_generation_validated(generation_id=gen_a["id"], parity_report={"ok": True})
        await gens_repo.mark_generation_validated(generation_id=gen_b["id"], parity_report={"ok": True})

        async with pg_pool.acquire() as conn:
            tenant = await _create_tenant(conn, prefix="soak")
            org_id = tenant["org_id"]
            ws_id = tenant["workspace_id"]
            user_id = tenant["user_id"]
            old_text = "# Baseline Note\n\nBaseline fact OLD-NOTE-111 lives in both generations.\n"
            old_item = await _seed_item_with_source_revision(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="Baseline Note",
                source_text=old_text,
            )

        for gen, store, active_flag in ((gen_a, store_a, True), (gen_b, store_b, False)):
            await _seed_generation_build(
                pg_pool=pg_pool,
                store=store,
                generation_id=gen["id"],
                generation_label=gen["generation_label"],
                embedding_fingerprint=fp,
                ws_id=ws_id,
                user_id=user_id,
                item_id=old_item["item_id"],
                item_version_id=old_item["item_version_id"],
                source_revision_id=old_item["source_revision_id"],
                heading="Baseline Note",
                exact_text=old_text,
                identifier="OLD-NOTE-111",
                activate_item=active_flag,
            )

        # Initialize route on gen A with dual-indexing enabled into gen B.
        init_snap = await gens_repo.initialize_workspace_route(
            workspace_id=ws_id,
            active_generation_id=gen_a["id"],
            dual_index_generation_id=gen_b["id"],
            updated_by="soak_init",
        )
        assert init_snap.route_version == 1
        assert init_snap.dual_index_generation_id == gen_b["id"]

        provider = _DeterministicGenProvider(dimension=TEST_DIM)
        worker = KnowledgeWorkerRunner(
            cfg=cfg,
            pool=pg_pool,
            vector_store=store_a,
            model_provider=provider,
            extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
            claim_owner=f"soak-worker-{uuid.uuid4().hex[:8]}",
            heartbeat_path=tmp_path / "soak_worker.hb",
            now_fn=lambda: datetime(2026, 12, 25, 16, 0, 0, tzinfo=UTC),
        )
        ingest_repo = IngestRepository(pg_pool)
        job_repo = JobRepository(pg_pool)

        # 1. Ingest a NEW untouched note during soak.
        new_draft = await ingest_repo.create_draft(
            workspace_id=ws_id,
            user_id=user_id,
            raw_text_input="# Soak New Note\n\nNew soak fact NEW-SOAK-222 captured during soak.\n",
        )
        await job_repo.enqueue_job(
            workspace_id=ws_id,
            user_id=user_id,
            job_type="INGEST_SOURCE_INDEX",
            ingest_id=new_draft["id"],
        )
        new_job = await job_repo.claim_next_job(
            worker_id=worker.claim_owner,
            job_types=["INGEST_SOURCE_INDEX"],
        )
        assert new_job is not None
        assert await worker.process_job(new_job) == "SOURCE_SEARCHABLE"
        loaded_new = await ingest_repo.get_draft(
            ingest_id=new_draft["id"], workspace_id=ws_id, user_id=user_id
        )
        assert loaded_new is not None and loaded_new["item_id"] is not None

        # 2. Ingest a note and then EDIT it during soak (verifies supersession on BOTH gens).
        to_edit_draft = await ingest_repo.create_draft(
            workspace_id=ws_id,
            user_id=user_id,
            raw_text_input="# Soak Editable Note\n\nInitial draft fact INITIAL-EDIT-000 before edit.\n",
        )
        await job_repo.enqueue_job(
            workspace_id=ws_id,
            user_id=user_id,
            job_type="INGEST_SOURCE_INDEX",
            ingest_id=to_edit_draft["id"],
        )
        to_edit_job = await job_repo.claim_next_job(
            worker_id=worker.claim_owner,
            job_types=["INGEST_SOURCE_INDEX"],
        )
        assert to_edit_job is not None
        assert await worker.process_job(to_edit_job) == "SOURCE_SEARCHABLE"
        loaded_to_edit = await ingest_repo.get_draft(
            ingest_id=to_edit_draft["id"], workspace_id=ws_id, user_id=user_id
        )
        assert loaded_to_edit is not None and loaded_to_edit["item_id"] is not None
        editable_item_id = loaded_to_edit["item_id"]

        edit_draft = await ingest_repo.create_draft(
            workspace_id=ws_id,
            user_id=user_id,
            raw_text_input="# Soak Edited Note\n\nUpdated soak fact EDIT-SOAK-333 replaces draft.\n",
        )
        async with pg_pool.acquire() as conn:
            await conn.execute(
                "UPDATE ingest_drafts SET item_id = $2 WHERE id = $1;",
                edit_draft["id"],
                editable_item_id,
            )
        await job_repo.enqueue_job(
            workspace_id=ws_id,
            user_id=user_id,
            job_type="INGEST_SOURCE_INDEX",
            ingest_id=edit_draft["id"],
        )
        edit_job = await job_repo.claim_next_job(
            worker_id=worker.claim_owner,
            job_types=["INGEST_SOURCE_INDEX"],
        )
        assert edit_job is not None
        assert await worker.process_job(edit_job) == "SOURCE_SEARCHABLE"

        # Verify superseded version is deactivated in BOTH generations.
        async with pg_pool.acquire() as conn:
            superseded_active_rows = await conn.fetchval(
                """
                SELECT COUNT(*)
                FROM knowledge_generation_builds kgb
                JOIN knowledge_source_revisions ksr ON ksr.id = kgb.source_revision_id
                WHERE kgb.item_id = $1
                  AND kgb.is_active = TRUE
                  AND ksr.exact_text LIKE '%INITIAL-EDIT-000%';
                """,
                editable_item_id,
            )
        assert int(superseded_active_rows or 0) == 0

        # 3. Stale expected_route_version MUST be rejected.
        with pytest.raises(RuntimeError, match="Route version conflict"):
            await gens_repo.switch_workspace_route(
                workspace_id=ws_id,
                expected_route_version=99,
                target_generation_id=gen_b["id"],
            )

        # 4. CAS switch to gen B.
        switched = await gens_repo.switch_workspace_route(
            workspace_id=ws_id,
            expected_route_version=1,
            target_generation_id=gen_b["id"],
            dual_index_generation_id=gen_a["id"],
            updated_by="soak_cutover",
        )
        assert switched.generation_id == gen_b["id"]
        assert switched.route_version == 2

        pipeline = build_assistant_pipeline(
            cfg=cfg,
            pg_pool=pg_pool,
            vector_store=store_a,
            model_provider=provider,
        )

        for label, query, expected_token in (
            ("gen_b_old", "What is Baseline fact OLD-NOTE-111?", "OLD-NOTE-111"),
            ("gen_b_new", "What is New soak fact NEW-SOAK-222?", "NEW-SOAK-222"),
            ("gen_b_edit", "What is Updated soak fact EDIT-SOAK-333?", "EDIT-SOAK-333"),
        ):
            evts = await _collect_stream(
                pipeline,
                AssistantRequest(
                    request_id=f"req-{label}-{uuid.uuid4().hex[:6]}",
                    workspace_id=str(ws_id),
                    user_id=str(user_id),
                    query=query,
                ),
            )
            assert _done_payload(evts)["generation_id"] == str(gen_b["id"])
            assert expected_token in _joined_tokens(evts), (label, _joined_tokens(evts))

        # 5. Stale rollback version MUST be rejected; valid CAS rollback switches back to gen A.
        with pytest.raises(RuntimeError, match="Route version conflict"):
            await gens_repo.rollback_workspace_route(
                workspace_id=ws_id,
                expected_route_version=1,
            )

        rolled_back = await gens_repo.rollback_workspace_route(
            workspace_id=ws_id,
            expected_route_version=2,
            updated_by="soak_rollback",
        )
        assert rolled_back.generation_id == gen_a["id"]
        assert rolled_back.route_version == 3

        for label, query, expected_token in (
            ("gen_a_old", "What is Baseline fact OLD-NOTE-111?", "OLD-NOTE-111"),
            ("gen_a_new", "What is New soak fact NEW-SOAK-222?", "NEW-SOAK-222"),
            ("gen_a_edit", "What is Updated soak fact EDIT-SOAK-333?", "EDIT-SOAK-333"),
        ):
            evts = await _collect_stream(
                pipeline,
                AssistantRequest(
                    request_id=f"req-{label}-{uuid.uuid4().hex[:6]}",
                    workspace_id=str(ws_id),
                    user_id=str(user_id),
                    query=query,
                ),
            )
            assert _done_payload(evts)["generation_id"] == str(gen_a["id"])
            assert expected_token in _joined_tokens(evts), (label, _joined_tokens(evts))
    finally:
        await _cleanup_org(pg_pool, org_id)
        await _drop_collections(qdrant_client, (col_a, col_b))


@pytest.mark.asyncio
async def test_cross_user_isolation_across_both_generations(
    tmp_path: Path,
    pg_pool: asyncpg.Pool,
    qdrant_client: AsyncQdrantClient,
) -> None:
    """User B gets 0 hits from Qdrant and PG generation-scoped queries for User A's notes in both gens."""
    col_a = f"test_iso_a_{uuid.uuid4().hex[:10]}"
    col_b = f"test_iso_b_{uuid.uuid4().hex[:10]}"
    org_a_id: uuid.UUID | None = None
    org_b_id: uuid.UUID | None = None
    try:
        store_a = QdrantVectorStore(client=qdrant_client, collection_name=col_a, dimension=TEST_DIM)
        store_b = QdrantVectorStore(client=qdrant_client, collection_name=col_b, dimension=TEST_DIM)
        cfg = _make_settings(tmp_path, col_a, dimension=TEST_DIM)
        fp = embedding_fingerprint_from_settings(cfg).generation_fingerprint

        gens_repo = KnowledgeGenerationsRepository(pg_pool)
        sections_repo = KnowledgeSectionsRepository(pg_pool)
        units_repo = KnowledgeUnitsRepository(pg_pool)
        evidence_repo = KnowledgeEvidenceRepository(pg_pool)

        gen_a = await gens_repo.create_or_get_generation(
            generation_label=f"iso_a_{uuid.uuid4().hex[:8]}",
            collection_name=col_a,
            embedding_provider=cfg.EMBEDDING_PROVIDER,
            embedding_model=cfg.EMBEDDING_MODEL,
            embedding_fingerprint=fp,
            embedding_dimension=TEST_DIM,
            status="BUILDING",
        )
        gen_b = await gens_repo.create_or_get_generation(
            generation_label=f"iso_b_{uuid.uuid4().hex[:8]}",
            collection_name=col_b,
            embedding_provider=cfg.EMBEDDING_PROVIDER,
            embedding_model=cfg.EMBEDDING_MODEL,
            embedding_fingerprint=fp,
            embedding_dimension=TEST_DIM,
            status="BUILDING",
        )

        async with pg_pool.acquire() as conn:
            tenant_a = await _create_tenant(conn, prefix="iso-a")
            tenant_b = await _create_tenant(conn, prefix="iso-b")
            org_a_id = tenant_a["org_id"]
            org_b_id = tenant_b["org_id"]
            item_a = await _seed_item_with_source_revision(
                conn,
                org_id=tenant_a["org_id"],
                ws_id=tenant_a["workspace_id"],
                user_id=tenant_a["user_id"],
                title="Private Secret Vault",
                source_text="Confidential secret code PRIVATE-ALPHA-999 and PRIVATE-BETA-888.",
            )

        for gen, store, ident in (
            (gen_a, store_a, "PRIVATE-ALPHA-999"),
            (gen_b, store_b, "PRIVATE-BETA-888"),
        ):
            seeded = await _seed_generation_build(
                pg_pool=pg_pool,
                store=store,
                generation_id=gen["id"],
                generation_label=gen["generation_label"],
                embedding_fingerprint=fp,
                ws_id=tenant_a["workspace_id"],
                user_id=tenant_a["user_id"],
                item_id=item_a["item_id"],
                item_version_id=item_a["item_version_id"],
                source_revision_id=item_a["source_revision_id"],
                heading="Private Secret Vault",
                exact_text=f"Confidential secret code {ident}.",
                identifier=ident,
                activate_item=(gen["id"] == gen_a["id"]),
            )
            # Confirm User A sees 1 hit (positive control).
            a_hits = await store.search(
                query_vector=seeded["vector"],
                workspace_id=tenant_a["workspace_id"],
                user_id=tenant_a["user_id"],
                status="INDEXED",
                vector_roles=(CHUNK_VECTOR_ROLE,),
                limit=5,
            )
            assert len(a_hits) == 1

            # Confirm User B gets 0 Qdrant hits (both own workspace and spoofed workspace A).
            for target_ws in (tenant_b["workspace_id"], tenant_a["workspace_id"]):
                b_q_hits = await store.search(
                    query_vector=seeded["vector"],
                    workspace_id=target_ws,
                    user_id=tenant_b["user_id"],
                    status="INDEXED",
                    vector_roles=(CHUNK_VECTOR_ROLE,),
                    limit=5,
                )
                assert b_q_hits == []

            # Confirm User B gets 0 PG hits across all generation-scoped repository queries.
            for target_ws in (tenant_b["workspace_id"], tenant_a["workspace_id"]):
                assert (
                    await sections_repo.search_active_sections_by_heading_fts(
                        target_ws,
                        tenant_b["user_id"],
                        "Private Secret Vault",
                        generation_id=gen["id"],
                    )
                    == []
                )
                assert (
                    await units_repo.search_active_units_fts(
                        target_ws,
                        tenant_b["user_id"],
                        ident,
                        generation_id=gen["id"],
                    )
                    == []
                )
                assert (
                    await evidence_repo.search_active_chunks_fts(
                        workspace_id=target_ws,
                        user_id=tenant_b["user_id"],
                        query_text=ident,
                        generation_id=gen["id"],
                    )
                    == []
                )
                assert (
                    await evidence_repo.search_exact_identifiers(
                        workspace_id=target_ws,
                        user_id=tenant_b["user_id"],
                        terms=[ident],
                        generation_id=gen["id"],
                    )
                    == []
                )
                assert (
                    await sections_repo.fetch_active_sections_by_ids(
                        target_ws,
                        tenant_b["user_id"],
                        [seeded["section_id"]],
                        generation_id=gen["id"],
                    )
                    == []
                )
                assert (
                    await evidence_repo.fetch_chunks_by_ids(
                        workspace_id=target_ws,
                        user_id=tenant_b["user_id"],
                        chunk_ids=[seeded["chunk_id"]],
                        generation_id=gen["id"],
                    )
                    == []
                )
    finally:
        await _cleanup_org(pg_pool, org_a_id)
        await _cleanup_org(pg_pool, org_b_id)
        await _drop_collections(qdrant_client, (col_a, col_b))
