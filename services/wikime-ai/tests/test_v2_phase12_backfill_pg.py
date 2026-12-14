"""Phase 12 Stage 12.1 (`P12.S1.GATE`) PG 18 integration tests for legacy backfill, mixed corpus, and safe rollback."""

from __future__ import annotations

import importlib.util
import math
import os
import sys
import uuid
from collections.abc import Sequence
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

from app.publication import (
    LegacyBackfillRunner,
    LegacyProvenanceQuality,
    UnsafeBuildRollbackError,
    V2BuildArtifactBuilder,
    classify_legacy_memory,
)
from app.rag.legacy_mixed_adapter import (
    LegacyBaselineChunkAdapter,
    merge_mixed_corpus_candidates,
    verify_legacy_citation_for_release,
)
from app.rag.v2_retriever import V2RetrievedCandidate
from conftest import cosine_similarity
from wikime_db import (
    close_pool,
    compute_exact_source_sha256,
    create_pool,
)
from wikime_db.repositories import KnowledgeEvidenceRepository, MemoryRepository
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE, VectorPoint, VectorSearchHit

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_p12",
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


class _DeterministicEmbeddingModel:
    """Deterministic unit-vector embedding test double tracking call counts."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self.dimension = dimension
        self.calls: list[list[str]] = []

    def _embed_one(self, text: str) -> list[float]:
        digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
        raw = [
            ((digest[i % len(digest)] % 200) + 1) / 200.0
            for i in range(self.dimension)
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
        del input_type, model
        self.calls.append(list(texts))
        return [self._embed_one(t) for t in texts]


class _InMemoryQdrantBuildStore:
    """In-memory Qdrant store compatible with V2BuildArtifactBuilder."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self._dimension = dimension
        self.points: dict[str, dict[str, Any]] = {}

    @property
    def collection_name(self) -> str:
        return "wikime_memories_p12_test"

    @property
    def dimension(self) -> int:
        return self._dimension

    async def upsert_version_points(self, *, points: Sequence[VectorPoint]) -> list[uuid.UUID]:
        ids: list[uuid.UUID] = []
        for point in points:
            if len(point.vector) != self._dimension:
                raise ValueError(
                    f"Vector dimension mismatch: expected {self._dimension}, got {len(point.vector)}"
                )
            pid = point.resolved_point_id()
            ids.append(pid)
            self.points[str(pid)] = {
                "id": str(pid),
                "vector": [float(v) for v in point.vector],
                "payload": point.to_payload(),
            }
        return ids

    async def count_build_points(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str = "BUILDING",
    ) -> int:
        ws = str(workspace_id)
        uid = str(user_id)
        bid = str(build_id)
        return sum(
            1
            for rec in self.points.values()
            if rec["payload"].get("workspace_id") == ws
            and rec["payload"].get("user_id") == uid
            and rec["payload"].get("build_id") == bid
            and rec["payload"].get("status") == status
        )

    async def retrieve_points_by_ids(
        self,
        *,
        point_ids: Sequence[uuid.UUID | str],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> list[dict[str, Any]]:
        ws = str(workspace_id)
        uid = str(user_id)
        out: list[dict[str, Any]] = []
        for pid in point_ids:
            rec = self.points.get(str(pid))
            if rec is None:
                continue
            payload = rec["payload"]
            if payload.get("workspace_id") == ws and payload.get("user_id") == uid:
                out.append({"id": rec["id"], "payload": dict(payload)})
        return out

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        build_id: uuid.UUID | str | None = None,
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
    ) -> list[VectorSearchHit]:
        ws = str(workspace_id)
        uid = str(user_id)
        bid = str(build_id) if build_id is not None else None
        roles = set(vector_roles) if vector_roles else None
        excl = {str(x) for x in (exclude_item_ids or ())}

        hits: list[VectorSearchHit] = []
        for rec in self.points.values():
            p = rec["payload"]
            if p.get("workspace_id") != ws or p.get("user_id") != uid:
                continue
            if p.get("status") != status:
                continue
            if bid is not None and p.get("build_id") != bid:
                continue
            if roles is not None and p.get("vector_role") not in roles:
                continue
            if p.get("item_id") in excl:
                continue
            score = cosine_similarity(query_vector, rec["vector"])
            if score_threshold is not None and score < score_threshold:
                continue
            hits.append(VectorSearchHit(point_id=rec["id"], score=score, payload=dict(p)))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for PG integration tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PG 18 backfill integration tests.")
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def clean_pg_url() -> str:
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


async def _seed_tenant(pool: asyncpg.Pool) -> dict[str, uuid.UUID]:
    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('WikiMe P12') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Main') RETURNING id;",
            org_id,
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('p12@wikime.dev', 'Phase12 Tester', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )
        return {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}


async def _seed_legacy_memory(
    pool: asyncpg.Pool,
    *,
    org_id: uuid.UUID,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    summary: str,
    source_kind: str = "pasted_text",
    extracted_text: str = "",
    raw_text_input: str | None = None,
    upload_source: dict[str, Any] | None = None,
    legacy_chunk_text: str | None = None,
    legacy_chunk_span: tuple[int, int] | None = None,
    deleted: bool = False,
) -> dict[str, uuid.UUID | None]:
    item_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    ingest_id: uuid.UUID | None = None
    upload_source_id: uuid.UUID | None = None
    legacy_chunk_id: uuid.UUID | None = None

    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            INSERT INTO items (
                id, org_id, workspace_id, user_id,
                title, summary, source_kind, lifecycle_status, deleted_at
            )
            VALUES (
                $1, $2, $3, $4,
                $5, $6, $7, 'INDEXED',
                CASE WHEN $8 THEN CURRENT_TIMESTAMP ELSE NULL END
            );
            """,
            item_id,
            org_id,
            workspace_id,
            user_id,
            title,
            summary,
            source_kind,
            deleted,
        )
        await conn.execute(
            """
            INSERT INTO item_versions (
                id, item_id, workspace_id, user_id,
                version_number, title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, $4, 1, $5, $6, $7, 'INDEXED');
            """,
            ver_id,
            item_id,
            workspace_id,
            user_id,
            title,
            summary,
            extracted_text,
        )
        await conn.execute(
            "UPDATE items SET current_version_id = $2 WHERE id = $1;",
            item_id,
            ver_id,
        )

        if raw_text_input is not None or upload_source is not None:
            ingest_id = uuid.uuid4()
            await conn.execute(
                """
                INSERT INTO ingest_drafts (
                    id, workspace_id, user_id, item_id, item_version_id,
                    status, raw_text_input, proposed_title, proposed_summary
                )
                VALUES ($1, $2, $3, $4, $5, 'INDEXED', $6, $7, $8);
                """,
                ingest_id,
                workspace_id,
                user_id,
                item_id,
                ver_id,
                raw_text_input,
                title,
                summary,
            )

        if upload_source is not None:
            upload_source_id = uuid.uuid4()
            await conn.execute(
                """
                INSERT INTO upload_sources (
                    id, ingest_id, item_id, item_version_id, workspace_id, user_id,
                    source_kind, original_filename, declared_mime, detected_mime,
                    byte_size, sha256_hash, storage_key, extraction_status
                )
                VALUES (
                    $1, $2, $3, $4, $5, $6,
                    $7, $8, $9, $10,
                    256, $11, $12, 'EXTRACTED'
                );
                """,
                upload_source_id,
                ingest_id,
                item_id,
                ver_id,
                workspace_id,
                user_id,
                upload_source.get("source_kind", "file"),
                upload_source.get("original_filename"),
                upload_source.get("declared_mime"),
                upload_source.get("detected_mime"),
                compute_exact_source_sha256(extracted_text or title),
                upload_source.get("storage_key"),
            )

        if legacy_chunk_text is not None:
            legacy_chunk_id = uuid.uuid4()
            c_start, c_end = legacy_chunk_span if legacy_chunk_span else (None, None)
            await conn.execute(
                """
                INSERT INTO memory_chunks (
                    id, item_id, item_version_id, workspace_id, user_id,
                    upload_source_id, source_filename, chunk_index,
                    char_start, char_end, token_count, chunk_text
                )
                VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7, 0,
                    $8, $9, 8, $10
                );
                """,
                legacy_chunk_id,
                item_id,
                ver_id,
                workspace_id,
                user_id,
                upload_source_id,
                upload_source.get("original_filename") if upload_source else None,
                c_start,
                c_end,
                legacy_chunk_text,
            )

    return {
        "item_id": item_id,
        "item_version_id": ver_id,
        "ingest_id": ingest_id,
        "upload_source_id": upload_source_id,
        "legacy_chunk_id": legacy_chunk_id,
    }


@pytest.mark.asyncio
async def test_phase12_backfill_mixed_corpus_and_rollback_pg18(
    db_pool: asyncpg.Pool,
) -> None:
    repo = KnowledgeEvidenceRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)
    tenant = await _seed_tenant(db_pool)
    org_id = tenant["org_id"]
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    # Seed mixed legacy corpus in real PostgreSQL 18:
    # 1) Pasted text with raw_text_input
    pasted_text = "Runbook RUN-101: On-call rotation switches every Monday at 09:00 UTC."
    pasted = await _seed_legacy_memory(
        db_pool,
        org_id=org_id,
        workspace_id=ws_id,
        user_id=uid,
        title="Approved On-Call Title",
        summary="Approved on-call summary.",
        source_kind="pasted_text",
        extracted_text=pasted_text,
        raw_text_input=pasted_text,
        upload_source={"source_kind": "pasted_text"},
    )

    # 2) Extracted text without raw_text_input (reconstructed) + legacy memory_chunks row
    reconstructed_text = "Token policy POL-202: Rotate API keys every 30 days."
    reconstructed = await _seed_legacy_memory(
        db_pool,
        org_id=org_id,
        workspace_id=ws_id,
        user_id=uid,
        title="Approved Key Policy Title",
        summary="Approved key policy summary.",
        source_kind="pasted_text",
        extracted_text=reconstructed_text,
        raw_text_input=None,
        legacy_chunk_text=reconstructed_text,
    )

    # 3) File upload (.pdf) kept on LegacyBaselineChunkAdapter
    pdf_chunk_text = "Incident SLA SLA-303 is 15 minutes for SEV1 outages."
    file_mem = await _seed_legacy_memory(
        db_pool,
        org_id=org_id,
        workspace_id=ws_id,
        user_id=uid,
        title="Incident SLA PDF",
        summary="Approved PDF SLA summary.",
        source_kind="file",
        extracted_text=pdf_chunk_text,
        raw_text_input=None,
        upload_source={
            "source_kind": "file",
            "original_filename": "incident_sla.pdf",
            "declared_mime": "application/pdf",
            "detected_mime": "application/pdf",
            "storage_key": "uploads/incident_sla.pdf",
        },
        legacy_chunk_text=pdf_chunk_text,
        legacy_chunk_span=(0, len(pdf_chunk_text)),
    )

    # 4) Summary-only unrecoverable memory
    summary_only = await _seed_legacy_memory(
        db_pool,
        org_id=org_id,
        workspace_id=ws_id,
        user_id=uid,
        title="Summary Only Note",
        summary="Summary is not original source text.",
        source_kind="pasted_text",
        extracted_text="",
        raw_text_input=None,
    )

    # 5) Deleted memory (filtered out by list_legacy_items_for_backfill)
    await _seed_legacy_memory(
        db_pool,
        org_id=org_id,
        workspace_id=ws_id,
        user_id=uid,
        title="Deleted Legacy Note",
        summary="Deleted summary.",
        extracted_text="Should never be backfilled.",
        deleted=True,
    )

    embed_model = _DeterministicEmbeddingModel(dimension=TEST_DIM)
    qdrant_store = _InMemoryQdrantBuildStore(dimension=TEST_DIM)
    builder = V2BuildArtifactBuilder(
        evidence_repo=repo,
        embedding_model=embed_model,
        vector_store=qdrant_store,
        expected_dimension=TEST_DIM,
    )
    runner = LegacyBackfillRunner(
        store=repo,
        builder=builder,
        embedding_dimension=TEST_DIM,
    )

    # 1) Dry run inspects PG inventory without creating revisions or builds.
    dry_report = await runner.backfill_workspace(
        workspace_id=ws_id,
        user_id=uid,
        dry_run=True,
    )
    assert dry_report.total_scanned == 4
    assert dry_report.dry_run_ready_count == 2
    assert dry_report.file_adapter_kept_count == 1
    assert dry_report.summary_skipped_count == 1
    assert embed_model.calls == []

    # 2) Full side-by-side backfill stages VALIDATED v2 builds in PG 18 without overwriting v1.
    run1 = await runner.backfill_workspace(
        workspace_id=ws_id,
        user_id=uid,
        dry_run=False,
    )
    assert run1.total_scanned == 4
    assert run1.staged_count == 2
    assert run1.resumed_count == 0
    assert run1.file_adapter_kept_count == 1
    assert run1.summary_skipped_count == 1

    by_item = {r.item_id: r for r in run1.results}
    pasted_res = by_item[str(pasted["item_id"])]
    recon_res = by_item[str(reconstructed["item_id"])]
    file_res = by_item[str(file_mem["item_id"])]
    summary_res = by_item[str(summary_only["item_id"])]

    assert pasted_res.classification == LegacyProvenanceQuality.AUTHORITATIVE_PASTED_TEXT
    assert pasted_res.provenance_quality == "exact_original"
    assert pasted_res.is_reconstructed is False
    assert pasted_res.build_state == "VALIDATED"
    assert pasted_res.preserved_title == "Approved On-Call Title"
    assert pasted_res.preserved_summary == "Approved on-call summary."

    assert recon_res.classification == LegacyProvenanceQuality.RECONSTRUCTED_EXTRACTED_TEXT
    assert recon_res.provenance_quality == "reconstructed"
    assert recon_res.is_reconstructed is True
    assert recon_res.build_state == "VALIDATED"

    assert file_res.action == "kept_on_verified_baseline_adapter"
    assert file_res.build_id is None
    assert summary_res.action == "skipped_summary_not_source"
    assert summary_res.build_id is None

    # Verify v1 active_knowledge_build_id remained NULL and titles/summaries stayed intact.
    async with db_pool.acquire() as conn:
        for seed, expected_title, expected_summary in (
            (pasted, "Approved On-Call Title", "Approved on-call summary."),
            (reconstructed, "Approved Key Policy Title", "Approved key policy summary."),
            (file_mem, "Incident SLA PDF", "Approved PDF SLA summary."),
            (summary_only, "Summary Only Note", "Summary is not original source text."),
        ):
            row = await conn.fetchrow(
                """
                SELECT i.title AS i_title, i.summary AS i_summary,
                       i.active_knowledge_build_id,
                       iv.title AS iv_title, iv.summary AS iv_summary
                FROM items i
                JOIN item_versions iv ON iv.id = i.current_version_id
                WHERE i.id = $1;
                """,
                seed["item_id"],
            )
            assert row["active_knowledge_build_id"] is None
            assert row["i_title"] == expected_title
            assert row["i_summary"] == expected_summary
            assert row["iv_title"] == expected_title
            assert row["iv_summary"] == expected_summary

    # 3) Resumability: re-running skips already checkpointed items with 0 new embed calls.
    embed_calls_after_run1 = len(embed_model.calls)
    assert embed_calls_after_run1 > 0
    run2 = await runner.backfill_workspace(
        workspace_id=ws_id,
        user_id=uid,
        dry_run=False,
    )
    assert run2.staged_count == 0
    assert run2.resumed_count == 2
    assert len(embed_model.calls) == embed_calls_after_run1

    # 4) Activate v2 builds and verify mixed-corpus retrieval with real PG 18 verification.
    assert pasted_res.build_id is not None and recon_res.build_id is not None
    await repo.activate_build(build_id=pasted_res.build_id, workspace_id=ws_id, user_id=uid)
    await repo.activate_build(build_id=recon_res.build_id, workspace_id=ws_id, user_id=uid)

    # list_legacy_items_for_backfill now excludes items with active v2 builds!
    remaining_legacy = await repo.list_legacy_items_for_backfill(
        workspace_id=ws_id,
        user_id=uid,
    )
    assert {r["item_id"] for r in remaining_legacy} == {
        file_mem["item_id"],
        summary_only["item_id"],
    }

    # Fetch active v2 chunks from PG 18 and adapt into V2RetrievedCandidate.
    v2_pg_rows = await repo.search_active_chunks_fts(
        workspace_id=ws_id,
        user_id=uid,
        query_text="POL-202 Rotate API keys",
        limit=10,
    )
    assert any(r["item_id"] == reconstructed["item_id"] for r in v2_pg_rows)
    v2_candidates = [
        V2RetrievedCandidate(
            chunk_id=str(r["id"]),
            build_id=str(r["build_id"]),
            item_id=str(r["item_id"]),
            item_version_id=str(r["item_version_id"]),
            source_revision_id=str(r["source_revision_id"]),
            chunk_index=int(r["chunk_index"]),
            title=str(r.get("item_title") or r.get("title") or ""),
            exact_text=str(r["exact_text"]),
            contextual_prefix=str(r["contextual_prefix"] or ""),
            retrieval_text=str(r["retrieval_text"]),
            source_spans=list(r["source_spans"]),
            rrf_score=0.80,
            best_rank=2,
        )
        for r in v2_pg_rows
    ]

    # Verify legacy chunks via real MemoryRepository + LegacyBaselineChunkAdapter.
    adapter = LegacyBaselineChunkAdapter(memory_store=mem_repo)
    legacy_candidates = await adapter.verify_and_adapt(
        workspace_id=ws_id,
        user_id=uid,
        raw_candidates=[
            {
                "chunk_id": str(file_mem["legacy_chunk_id"]),
                "item_version_id": str(file_mem["item_version_id"]),
                "chunk_index": 0,
                "rrf_score": 0.72,
                "best_rank": 1,
            },
            {
                "chunk_id": str(reconstructed["legacy_chunk_id"]),
                "item_version_id": str(reconstructed["item_version_id"]),
                "chunk_index": 0,
                "rrf_score": 0.95,
                "best_rank": 1,
            },
        ],
    )
    assert len(legacy_candidates) == 2

    merged = merge_mixed_corpus_candidates(
        v2_candidates,
        legacy_candidates,
        max_total=10,
        expected_workspace_id=ws_id,
        expected_user_id=uid,
    )
    merged_by_ver = {c.item_version_id: c for c in merged}

    # File upload remains discoverable via verified baseline adapter and passes citation verification.
    file_merged = merged_by_ver[str(file_mem["item_version_id"])]
    assert file_merged.provenance_quality == "legacy_baseline_file"
    assert file_merged.is_legacy is True
    verified_file_rows = await mem_repo.verify_indexed_chunks(
        workspace_id=ws_id,
        user_id=uid,
        chunk_ids=[file_mem["legacy_chunk_id"]],
    )
    assert (
        verify_legacy_citation_for_release(
            file_merged,
            claim_text="SLA-303 is 15 minutes for SEV1.",
            quoted_span="Incident SLA SLA-303 is 15 minutes for SEV1 outages.",
            verified_chunk_rows=verified_file_rows,
            expected_workspace_id=ws_id,
            expected_user_id=uid,
        )
        is True
    )
    # Fabricated claim against the PG-verified file chunk fails release check.
    assert (
        verify_legacy_citation_for_release(
            file_merged,
            claim_text="SLA-303 is 5 minutes for SEV1.",
            verified_chunk_rows=verified_file_rows,
            expected_workspace_id=ws_id,
            expected_user_id=uid,
        )
        is False
    )

    # Upgraded reconstructed item prefers v2_authoritative over legacy_reconstructed on dedup.
    recon_merged = merged_by_ver[str(reconstructed["item_version_id"])]
    assert recon_merged.provenance_quality == "v2_authoritative"
    assert recon_merged.is_legacy is False

    # 5) Safe generation rollback via LegacyBackfillRunner + real PG rollback_build_safely.
    assert pasted_res.source_revision_id is not None
    assert pasted_res.manifest_fingerprint is not None
    compat_runner = LegacyBackfillRunner(
        store=repo,
        builder=builder,
        embedding_dimension=TEST_DIM,
        chunker_version="v2_chunker_compat_alt",
    )
    compat_manifest = compat_runner.build_manifest(
        source_revision_id=pasted_res.source_revision_id,
        source_sha256=compute_exact_source_sha256(pasted_text),
    )
    compat_entry = classify_legacy_memory(
        {
            "item_id": pasted["item_id"],
            "item_version_id": pasted["item_version_id"],
            "workspace_id": ws_id,
            "user_id": uid,
            "title": "Approved On-Call Title",
            "summary": "Approved on-call summary.",
            "raw_text_input": pasted_text,
        }
    )
    compat_chunks = await compat_runner._build_chunks_for_entry(
        entry=compat_entry,
        exact_text=pasted_text,
        manifest=compat_manifest,
    )
    compat_stage = await builder.run_build(
        item_id=pasted["item_id"],
        item_version_id=pasted["item_version_id"],
        workspace_id=ws_id,
        user_id=uid,
        manifest=compat_manifest,
        chunks=compat_chunks,
        summary_text="Approved on-call summary.",
        source_revision_id=pasted_res.source_revision_id,
    )
    assert compat_stage.state == "VALIDATED"

    # Mismatched expected_manifest_fingerprint fails before mutating active build.
    with pytest.raises(UnsafeBuildRollbackError):
        await runner.rollback_generation(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=compat_stage.build_id,
            expected_manifest_fingerprint="f" * 64,
        )

    # Matching manifest_fingerprint rolls back cleanly to compat_stage.build_id.
    rolled = await runner.rollback_generation(
        workspace_id=ws_id,
        user_id=uid,
        target_build_id=compat_stage.build_id,
        expected_manifest_fingerprint=compat_manifest.manifest_fingerprint,
    )
    assert rolled["id"] == compat_stage.build_id
    assert rolled["state"] == "ACTIVE"

    # After a user correction revision is created, rolling back to pre-correction pasted_res.build_id is blocked.
    corr_rev = await repo.create_user_correction_revision(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=pasted["ingest_id"],
        correction_text="Runbook RUN-101: On-call rotation switches every Wednesday at 09:00 UTC.",
        predecessor_revision_id=pasted_res.source_revision_id,
    )
    await repo.record_memory_version_sources(
        item_version_id=pasted["item_version_id"],
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": corr_rev["id"], "source_role": "correction"}],
    )
    with pytest.raises(UnsafeBuildRollbackError):
        await runner.rollback_generation(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=pasted_res.build_id,
            expected_manifest_fingerprint=pasted_res.manifest_fingerprint,
        )
