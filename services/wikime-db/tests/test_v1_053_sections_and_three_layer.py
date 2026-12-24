"""Integration tests for V1_053 DB repositories, migrations 0012/0013, and vector parity."""

from __future__ import annotations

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
    EMBEDDING_DIMENSION,
    PAYLOAD_INDEX_FIELDS,
    QdrantVectorStore,
    VectorPoint,
    make_v2_build_point_id,
)
from wikime_db.repositories import (
    IngestRepository,
    JobRepository,
    KnowledgeSectionsRepository,
    KnowledgeUnitsRepository,
)


def _postgres_url() -> str:
    return os.getenv(
        "POSTGRES_URL",
        "postgresql://wikime_test:wikime_test_password@127.0.0.1:5432/wikime_test",
    )


def _unit_vec(hot_index: int = 0) -> list[float]:
    vec = [0.0] * EMBEDDING_DIMENSION
    vec[hot_index] = 1.0
    return vec


def _match_cond(payload: dict[str, Any], cond: Any) -> bool:
    val = payload.get(cond.key)
    match = cond.match
    if isinstance(match, qmodels.MatchValue):
        return val == match.value
    if isinstance(match, qmodels.MatchAny):
        return val in match.any
    return False


def _match_filter(payload: dict[str, Any], qfilter: qmodels.Filter | None) -> bool:
    if qfilter is None:
        return True
    for cond in qfilter.must or ():
        if not _match_cond(payload, cond):
            return False
    for cond in qfilter.must_not or ():
        if _match_cond(payload, cond):
            return False
    return True


class _InMemoryQdrantClient:
    def __init__(self) -> None:
        self.points: dict[str, dict[str, dict[str, Any]]] = {}

    async def upsert(self, *, collection_name: str, points: Any, wait: bool = True) -> Any:
        bucket = self.points.setdefault(collection_name, {})
        for pt in points:
            bucket[str(pt.id)] = {"id": str(pt.id), "vector": list(pt.vector), "payload": dict(pt.payload)}
        return SimpleNamespace(status="completed")

    async def count(self, *, collection_name: str, count_filter: Any = None, exact: bool = True) -> Any:
        bucket = self.points.get(collection_name, {})
        matched = sum(1 for row in bucket.values() if _match_filter(row["payload"], count_filter))
        return SimpleNamespace(count=matched)

    async def retrieve(
        self,
        *,
        collection_name: str,
        ids: Any,
        with_payload: bool = True,
        with_vectors: bool = False,
    ) -> list[Any]:
        bucket = self.points.get(collection_name, {})
        out: list[Any] = []
        for pid in ids:
            rec = bucket.get(str(pid))
            if rec is not None:
                out.append(
                    SimpleNamespace(
                        id=rec["id"],
                        score=0.0,
                        payload=dict(rec["payload"]) if with_payload else None,
                    )
                )
        return out


@pytest_asyncio.fixture
async def db_conn() -> asyncpg.Connection:
    url = _postgres_url()
    await run_migrations(url, DEFAULT_MIGRATIONS_DIR)
    conn = await asyncpg.connect(url)
    tx = conn.transaction()
    await tx.start()
    try:
        yield conn
    finally:
        await tx.rollback()
        await conn.close()


async def _seed_tenant(
    conn: asyncpg.Connection,
    *,
    label: str = "a",
    add_membership: bool = True,
) -> dict[str, uuid.UUID]:
    org_id = await conn.fetchval(
        "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
        f"org-{label}-{uuid.uuid4().hex[:8]}",
    )
    ws_id = await conn.fetchval(
        "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
        org_id,
        f"ws-{label}-{uuid.uuid4().hex[:8]}",
    )
    user_id = await conn.fetchval(
        "INSERT INTO users (email, display_name) VALUES ($1, $2) RETURNING id;",
        f"{label}-{uuid.uuid4().hex[:8]}@example.test",
        f"User {label.upper()}",
    )
    if add_membership:
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )
    return {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}


async def _seed_active_build(
    conn: asyncpg.Connection,
    tenant: dict[str, uuid.UUID],
    *,
    title: str = "Trip Notes",
    lifecycle_status: str = "INDEXED",
    build_state: str = "ACTIVE",
    deleted: bool = False,
    expected_section_count: int = 0,
    expected_chunk_count: int = 0,
    expected_unit_count: int = 0,
    expected_identifier_count: int = 0,
    ingest_id: uuid.UUID | None = None,
) -> dict[str, uuid.UUID]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    item_id = await conn.fetchval(
        """
        INSERT INTO items (
            org_id, workspace_id, user_id, title, source_kind,
            lifecycle_status, deleted_at
        )
        VALUES ($1, $2, $3, $4, 'pasted_text', $5, $6)
        RETURNING id;
        """,
        tenant["org_id"],
        ws_id,
        uid,
        title,
        lifecycle_status,
        datetime.now(UTC) if deleted else None,
    )
    item_version_id = await conn.fetchval(
        """
        INSERT INTO item_versions (
            item_id, workspace_id, user_id, version_number, title, summary, status
        )
        VALUES ($1, $2, $3, 1, $4, 'summary', 'INDEXED')
        RETURNING id;
        """,
        item_id,
        ws_id,
        uid,
        title,
    )
    src_rev_id = await conn.fetchval(
        """
        INSERT INTO knowledge_source_revisions (
            workspace_id, user_id, ingest_id, source_kind, exact_text, exact_sha256
        )
        VALUES ($1, $2, $3, 'pasted_text', 'Original exact text for testing.', $4)
        RETURNING id;
        """,
        ws_id,
        uid,
        ingest_id,
        uuid.uuid4().hex + uuid.uuid4().hex,
    )
    build_id = await conn.fetchval(
        """
        INSERT INTO knowledge_index_builds (
            item_id, item_version_id, workspace_id, user_id,
            manifest_fingerprint, state,
            expected_section_count, expected_chunk_count,
            expected_unit_count, expected_identifier_count
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        RETURNING id;
        """,
        item_id,
        item_version_id,
        ws_id,
        uid,
        f"fp-{uuid.uuid4().hex[:12]}",
        build_state,
        expected_section_count,
        expected_chunk_count,
        expected_unit_count,
        expected_identifier_count,
    )
    await conn.execute(
        """
        UPDATE items
        SET current_version_id = $2,
            active_knowledge_build_id = $3
        WHERE id = $1;
        """,
        item_id,
        item_version_id,
        build_id if build_state == "ACTIVE" else None,
    )
    return {
        "item_id": item_id,
        "item_version_id": item_version_id,
        "source_revision_id": src_rev_id,
        "build_id": build_id,
    }


@pytest.mark.asyncio
async def test_migration_0012_0013_constraints(db_conn: asyncpg.Connection) -> None:
    tenant_a = await _seed_tenant(db_conn, label="ca")
    tenant_b = await _seed_tenant(db_conn, label="cb")
    ctx_a = await _seed_active_build(db_conn, tenant_a)
    ctx_b = await _seed_active_build(db_conn, tenant_b)

    # Invalid is_retrieval_aid = FALSE rejected
    with pytest.raises(asyncpg.CheckViolationError):
        async with db_conn.transaction():
            await db_conn.execute(
                """
                INSERT INTO knowledge_section_summaries (
                    build_id, item_id, source_revision_id,
                    workspace_id, user_id, summary_text, is_retrieval_aid
                )
                VALUES ($1, $2, $3, $4, $5, 'bad summary', FALSE);
                """,
                ctx_a["build_id"],
                ctx_a["item_id"],
                ctx_a["source_revision_id"],
                tenant_a["workspace_id"],
                tenant_a["user_id"],
            )

    # Invalid char_start >= char_end rejected
    with pytest.raises(asyncpg.CheckViolationError):
        async with db_conn.transaction():
            await db_conn.execute(
                """
                INSERT INTO knowledge_sections (
                    build_id, item_id, item_version_id, source_revision_id,
                    workspace_id, user_id, section_order, char_start, char_end, exact_text
                )
                VALUES ($1, $2, $3, $4, $5, $6, 0, 10, 10, 'x');
                """,
                ctx_a["build_id"],
                ctx_a["item_id"],
                ctx_a["item_version_id"],
                ctx_a["source_revision_id"],
                tenant_a["workspace_id"],
                tenant_a["user_id"],
            )

    # Invalid line_start > line_end rejected on knowledge_sections and knowledge_blocks
    with pytest.raises(asyncpg.CheckViolationError):
        async with db_conn.transaction():
            await db_conn.execute(
                """
                INSERT INTO knowledge_sections (
                    build_id, item_id, item_version_id, source_revision_id,
                    workspace_id, user_id, section_order, char_start, char_end,
                    line_start, line_end, exact_text
                )
                VALUES ($1, $2, $3, $4, $5, $6, 0, 0, 5, 5, 2, 'hello');
                """,
                ctx_a["build_id"],
                ctx_a["item_id"],
                ctx_a["item_version_id"],
                ctx_a["source_revision_id"],
                tenant_a["workspace_id"],
                tenant_a["user_id"],
            )

    with pytest.raises(asyncpg.CheckViolationError):
        async with db_conn.transaction():
            await db_conn.execute(
                """
                INSERT INTO knowledge_blocks (
                    source_revision_id, workspace_id, user_id, block_order,
                    block_type, char_start, char_end, line_start, line_end, block_text
                )
                VALUES ($1, $2, $3, 0, 'paragraph', 0, 5, 4, 1, 'hello');
                """,
                ctx_a["source_revision_id"],
                tenant_a["workspace_id"],
                tenant_a["user_id"],
            )

    # Invalid date_precision rejected on knowledge_units
    with pytest.raises(asyncpg.CheckViolationError):
        async with db_conn.transaction():
            await db_conn.execute(
                """
                INSERT INTO knowledge_units (
                    build_id, item_id, item_version_id, source_revision_id,
                    workspace_id, user_id, extraction_origin, unit_type,
                    date_precision, exact_text, retrieval_text
                )
                VALUES ($1, $2, $3, $4, $5, $6, 'bounded_ai', 'fact', 'decade', 'txt', 'txt');
                """,
                ctx_a["build_id"],
                ctx_a["item_id"],
                ctx_a["item_version_id"],
                ctx_a["source_revision_id"],
                tenant_a["workspace_id"],
                tenant_a["user_id"],
            )

    # Cross-tenant FK rejected (tenant A section pointing to tenant B build)
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        async with db_conn.transaction():
            await db_conn.execute(
                """
                INSERT INTO knowledge_sections (
                    build_id, item_id, item_version_id, source_revision_id,
                    workspace_id, user_id, section_order, char_start, char_end, exact_text
                )
                VALUES ($1, $2, $3, $4, $5, $6, 0, 0, 5, 'cross');
                """,
                ctx_b["build_id"],
                ctx_a["item_id"],
                ctx_a["item_version_id"],
                ctx_a["source_revision_id"],
                tenant_a["workspace_id"],
                tenant_a["user_id"],
            )

    # Cross-tenant section_id rejected on knowledge_units
    sec_b_id = await db_conn.fetchval(
        """
        INSERT INTO knowledge_sections (
            build_id, item_id, item_version_id, source_revision_id,
            workspace_id, user_id, section_order, char_start, char_end, exact_text
        )
        VALUES ($1, $2, $3, $4, $5, $6, 0, 0, 5, 'sec b')
        RETURNING id;
        """,
        ctx_b["build_id"],
        ctx_b["item_id"],
        ctx_b["item_version_id"],
        ctx_b["source_revision_id"],
        tenant_b["workspace_id"],
        tenant_b["user_id"],
    )
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        async with db_conn.transaction():
            await db_conn.execute(
                """
                INSERT INTO knowledge_units (
                    build_id, item_id, item_version_id, source_revision_id, section_id,
                    workspace_id, user_id, extraction_origin, unit_type, exact_text, retrieval_text
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, 'bounded_ai', 'fact', 'txt', 'txt');
                """,
                ctx_a["build_id"],
                ctx_a["item_id"],
                ctx_a["item_version_id"],
                ctx_a["source_revision_id"],
                sec_b_id,
                tenant_a["workspace_id"],
                tenant_a["user_id"],
            )


@pytest.mark.asyncio
async def test_jobs_enqueue_v2_fields_and_idempotency(db_conn: asyncpg.Connection) -> None:
    tenant_a = await _seed_tenant(db_conn, label="ja")
    tenant_b = await _seed_tenant(db_conn, label="jb")
    ctx_a = await _seed_active_build(db_conn, tenant_a)
    jobs = JobRepository()

    j1 = await jobs.enqueue_job(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        job_type="INGEST_SOURCE_INDEX",
        source_revision_id=ctx_a["source_revision_id"],
        build_id=ctx_a["build_id"],
        manifest_fingerprint="sha256:abc123",
        checkpoint_json={"stage": "extract", "page": 2},
        idempotency_key="idem-key-1",
        conn=db_conn,
    )
    assert j1["source_revision_id"] == ctx_a["source_revision_id"]
    assert j1["build_id"] == ctx_a["build_id"]
    assert j1["manifest_fingerprint"] == "sha256:abc123"
    assert j1["checkpoint_json"] == {"stage": "extract", "page": 2}
    assert j1["idempotency_key"] == "idem-key-1"

    # Re-enqueue with same (workspace, user, job_type, idempotency_key) returns existing row
    j2 = await jobs.enqueue_job(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        job_type="INGEST_SOURCE_INDEX",
        source_revision_id=ctx_a["source_revision_id"],
        build_id=ctx_a["build_id"],
        idempotency_key="  idem-key-1  ",
        conn=db_conn,
    )
    assert j2["id"] == j1["id"]

    # Same key under different job_type or tenant creates distinct jobs
    j3 = await jobs.enqueue_job(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        job_type="ENRICH_SOURCE_UNITS",
        idempotency_key="idem-key-1",
        conn=db_conn,
    )
    j4 = await jobs.enqueue_job(
        workspace_id=tenant_b["workspace_id"],
        user_id=tenant_b["user_id"],
        job_type="INGEST_SOURCE_INDEX",
        idempotency_key="idem-key-1",
        conn=db_conn,
    )
    assert len({j1["id"], j3["id"], j4["id"]}) == 3


@pytest.mark.asyncio
async def test_ingest_batch_states_tags_completeness_expire_and_retry(
    db_conn: asyncpg.Connection,
) -> None:
    tenant_a = await _seed_tenant(db_conn, label="ia")
    tenant_b = await _seed_tenant(db_conn, label="ib")
    ingest = IngestRepository()
    jobs = JobRepository()
    now = datetime(2026, 12, 24, 10, 0, 0, tzinfo=UTC)

    batch = await ingest.create_batch_with_separate_sources(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        sources=[
            {
                "source_kind": "file",
                "original_filename": "alpha.pdf",
                "byte_size": 1024,
                "sha256_hash": "a" * 64,
                "storage_key": "uploads/alpha.pdf",
            },
            {
                "source_kind": "file",
                "original_filename": "beta.pdf",
                "byte_size": 2048,
                "sha256_hash": "b" * 64,
                "storage_key": "uploads/beta.pdf",
            },
            {
                "source_kind": "pasted_text",
                "raw_text_input": "Independent pasted note only.",
            },
        ],
        rejected_files=[{"filename": "virus.exe", "reason": "unsupported_type"}],
        expires_in_days=1,
        now=now,
        conn=db_conn,
    )
    assert len(batch["drafts"]) == 3
    d_alpha, d_beta, d_paste = batch["drafts"]
    assert d_alpha["id"] != d_beta["id"] != d_paste["id"]
    assert d_alpha["batch_id"] == batch["batch_id"]
    assert len(d_alpha["sources"]) == 1 and d_alpha["sources"][0]["storage_key"] == "uploads/alpha.pdf"
    assert d_alpha["raw_text_input"] is None
    assert len(d_beta["sources"]) == 1 and d_beta["sources"][0]["storage_key"] == "uploads/beta.pdf"
    assert d_paste["raw_text_input"] == "Independent pasted note only."
    assert d_paste["sources"] == []

    batch_row = await db_conn.fetchrow(
        "SELECT source_count, rejected_files_json FROM ingest_batches WHERE id = $1;",
        batch["batch_id"],
    )
    assert batch_row["source_count"] == 3

    # Source state transitions + validation + tenant isolation
    moved = await ingest.transition_source_state(
        d_alpha["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        "source_searchable",
        enrichment_status="running",
        needs_review_reasons=["ambiguous_speaker"],
        suggested_tags=["  Travel ", "travel", "Japan  "],
        now=now + timedelta(minutes=1),
        conn=db_conn,
    )
    assert moved is not None
    assert moved["source_state"] == "source_searchable"
    assert moved["enrichment_status"] == "running"
    assert moved["needs_review_reasons"] == ["ambiguous_speaker"]
    assert moved["suggested_tags"] == ["travel", "japan"]

    assert (
        await ingest.transition_source_state(
            d_alpha["id"],
            tenant_b["workspace_id"],
            tenant_b["user_id"],
            "organizing",
            conn=db_conn,
        )
        is None
    )
    with pytest.raises(ValueError, match="Invalid source_state"):
        await ingest.transition_source_state(
            d_alpha["id"],
            tenant_a["workspace_id"],
            tenant_a["user_id"],
            "bogus",
            conn=db_conn,
        )
    with pytest.raises(ValueError, match="Invalid enrichment_status"):
        await ingest.transition_source_state(
            d_alpha["id"],
            tenant_a["workspace_id"],
            tenant_a["user_id"],
            "organizing",
            enrichment_status="bogus",
            conn=db_conn,
        )

    # Suggested tags normalization: strip, lowercase, dedupe, max 10
    tagged = await ingest.update_draft_suggested_tags(
        d_alpha["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [
            "  Tag1 ",
            "tag1",
            "",
            "   ",
            "TAG2",
            "Tag  3",
            "tag4",
            "tag5",
            "tag6",
            "tag7",
            "tag8",
            "tag9",
            "tag10",
            "tag11",
            "tag12",
        ],
        conn=db_conn,
    )
    assert tagged is not None
    assert tagged["suggested_tags"] == [
        "tag1",
        "tag2",
        "tag 3",
        "tag4",
        "tag5",
        "tag6",
        "tag7",
        "tag8",
        "tag9",
        "tag10",
    ]
    assert (
        await ingest.update_draft_suggested_tags(
            d_alpha["id"],
            tenant_b["workspace_id"],
            tenant_b["user_id"],
            ["x"],
            conn=db_conn,
        )
        is None
    )

    # Source completeness update + tenant isolation
    src_id = d_alpha["sources"][0]["id"]
    updated_src = await ingest.update_source_completeness(
        src_id,
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        extraction_completeness="partial",
        extracted_page_count=4,
        unreadable_pages=[5, 6],
        extraction_warnings=["low_ocr_confidence"],
        extractor_engine="pypdf+ocr",
        conn=db_conn,
    )
    assert updated_src is not None
    assert updated_src["extraction_completeness"] == "partial"
    assert updated_src["extracted_page_count"] == 4
    assert updated_src["unreadable_pages"] == [5, 6]
    assert updated_src["extraction_warnings"] == ["low_ocr_confidence"]
    assert updated_src["extractor_engine"] == "pypdf+ocr"
    assert (
        await ingest.update_source_completeness(
            src_id,
            tenant_b["workspace_id"],
            tenant_b["user_id"],
            extraction_completeness="complete",
            conn=db_conn,
        )
        is None
    )

    # retry_draft must extend expires_at by 7 days
    await ingest.mark_failed(
        ingest_id=d_beta["id"],
        failure_stage="extract",
        failure_code="TEMP",
        failure_message="transient",
        now=now + timedelta(hours=20),
        conn=db_conn,
    )
    retry_time = now + timedelta(hours=23)
    retried = await ingest.retry_draft(
        ingest_id=d_beta["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        now=retry_time,
        conn=db_conn,
    )
    assert retried["status"] == "QUEUED"
    assert retried["expires_at"] == retry_time + timedelta(days=7)

    # Enqueue queued, failed, and completed jobs on d_alpha before expiration
    j_queued = await jobs.enqueue_job(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        job_type="INGEST_SOURCE_INDEX",
        ingest_id=d_alpha["id"],
        conn=db_conn,
    )
    j_failed = await jobs.enqueue_job(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        job_type="ENRICH_SOURCE_UNITS",
        ingest_id=d_alpha["id"],
        conn=db_conn,
    )
    await db_conn.execute(
        "UPDATE knowledge_jobs SET status = 'failed' WHERE id = $1;", j_failed["id"]
    )
    j_done = await jobs.enqueue_job(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        job_type="PROCESS_UPLOAD",
        ingest_id=d_alpha["id"],
        conn=db_conn,
    )
    await db_conn.execute(
        "UPDATE knowledge_jobs SET status = 'completed' WHERE id = $1;", j_done["id"]
    )

    # Expire at now + 2 days: d_alpha and d_paste expire; retried d_beta survives!
    expired = await ingest.expire_stale_drafts(
        now=now + timedelta(days=2),
        conn=db_conn,
    )
    expired_by_id = {d["id"]: d for d in expired}
    assert d_alpha["id"] in expired_by_id
    assert d_paste["id"] in expired_by_id
    assert d_beta["id"] not in expired_by_id
    assert expired_by_id[d_alpha["id"]]["storage_keys"] == ["uploads/alpha.pdf"]
    assert expired_by_id[d_paste["id"]]["storage_keys"] == []

    # Check jobs cancelled for queued/failed only
    statuses = await db_conn.fetch(
        "SELECT id, status FROM knowledge_jobs WHERE id = ANY($1::uuid[]);",
        [j_queued["id"], j_failed["id"], j_done["id"]],
    )
    status_map = {r["id"]: r["status"] for r in statuses}
    assert status_map[j_queued["id"]] == "cancelled"
    assert status_map[j_failed["id"]] == "cancelled"
    assert status_map[j_done["id"]] == "completed"


@pytest.mark.asyncio
async def test_sections_repo_fts_isolation_summaries_and_parity(
    db_conn: asyncpg.Connection,
) -> None:
    tenant_a = await _seed_tenant(db_conn, label="sa")
    tenant_b = await _seed_tenant(db_conn, label="sb")
    ctx_a = await _seed_active_build(
        db_conn,
        tenant_a,
        title="Tokyo Architecture",
        expected_section_count=2,
        expected_chunk_count=2,
        expected_unit_count=1,
        expected_identifier_count=1,
    )
    ctx_b = await _seed_active_build(db_conn, tenant_b, title="Tenant B Doc")
    ctx_deleted = await _seed_active_build(
        db_conn, tenant_a, title="Deleted Doc", deleted=True
    )

    sec_repo = KnowledgeSectionsRepository()
    unit_repo = KnowledgeUnitsRepository()

    inserted = await sec_repo.insert_build_sections(
        ctx_a["build_id"],
        ctx_a["item_id"],
        ctx_a["item_version_id"],
        ctx_a["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [
            {
                "section_order": 0,
                "heading_path": ["Overview"],
                "heading_display": "Shibuya Transit Planning",
                "char_start": 0,
                "char_end": 120,
                "line_start": 1,
                "line_end": 5,
                "exact_text": "Overview body",
                "links_json": [{"url": "https://example.com"}],
                "strikethrough_json": ["old line"],
                "empty_slots_json": ["TBD"],
                "list_items_json": ["item 1"],
            },
            {
                "section_order": 1,
                "parent_section_order": 0,
                "heading_path": ["Overview", "Budget"],
                "heading_display": "Train Passes and Costs",
                "char_start": 121,
                "char_end": 240,
                "line_start": 6,
                "line_end": 12,
                "exact_text": "Budget body",
            },
        ],
        conn=db_conn,
    )
    assert len(inserted) == 2
    assert inserted[1]["parent_section_id"] == inserted[0]["id"]
    assert inserted[0]["links_json"] == [{"url": "https://example.com"}]
    assert inserted[0]["empty_slots_json"] == ["TBD"]

    # Insert tenant B & deleted doc sections with same heading
    await sec_repo.insert_build_sections(
        ctx_b["build_id"],
        ctx_b["item_id"],
        ctx_b["item_version_id"],
        ctx_b["source_revision_id"],
        tenant_b["workspace_id"],
        tenant_b["user_id"],
        [
            {
                "section_order": 0,
                "heading_display": "Shibuya Transit Secret",
                "char_start": 0,
                "char_end": 50,
                "exact_text": "secret",
            }
        ],
        conn=db_conn,
    )
    await sec_repo.insert_build_sections(
        ctx_deleted["build_id"],
        ctx_deleted["item_id"],
        ctx_deleted["item_version_id"],
        ctx_deleted["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [
            {
                "section_order": 0,
                "heading_display": "Shibuya Transit Deleted",
                "char_start": 0,
                "char_end": 50,
                "exact_text": "deleted",
            }
        ],
        conn=db_conn,
    )

    # FTS finds only tenant A's active non-deleted section (english stemming: plans -> planning)
    hits = await sec_repo.search_active_sections_by_heading_fts(
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        "shibuya planned",
        conn=db_conn,
    )
    assert [h["id"] for h in hits] == [inserted[0]["id"]]

    # Authoritative fetch omits deleted/cross-tenant IDs
    fetched = await sec_repo.fetch_active_sections_by_ids(
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [inserted[0]["id"], inserted[1]["id"], uuid.uuid4()],
        conn=db_conn,
    )
    assert [f["id"] for f in fetched] == [inserted[0]["id"], inserted[1]["id"]]

    # Summaries enforce is_retrieval_aid=True
    with pytest.raises(ValueError, match="is_retrieval_aid"):
        await sec_repo.insert_section_summaries(
            ctx_a["build_id"],
            ctx_a["item_id"],
            ctx_a["source_revision_id"],
            tenant_a["workspace_id"],
            tenant_a["user_id"],
            [{"section_id": inserted[0]["id"], "summary_text": "nope", "is_retrieval_aid": False}],
            conn=db_conn,
        )
    summaries = await sec_repo.insert_section_summaries(
        ctx_a["build_id"],
        ctx_a["item_id"],
        ctx_a["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [{"section_id": inserted[0]["id"], "summary_text": "Summary aid"}],
        conn=db_conn,
    )
    assert len(summaries) == 1 and summaries[0]["is_retrieval_aid"] is True

    # Parity fails initially (missing chunks/units/identifiers)
    bad_parity = await sec_repo.verify_build_parity_pg(
        ctx_a["build_id"], tenant_a["workspace_id"], tenant_a["user_id"], conn=db_conn
    )
    assert bad_parity["ok"] is False
    assert len(bad_parity["errors"]) == 3

    # Add 2 chunks (both linked to section 0 first to test chunkless detection)
    c0_id = await db_conn.fetchval(
        """
        INSERT INTO knowledge_chunks (
            build_id, item_id, item_version_id, source_revision_id, section_id,
            workspace_id, user_id, chunk_index, exact_text, retrieval_text,
            line_start, line_end, source_spans
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, 0, 'chunk0', 'chunk0', 1, 5, '[{"char_start":0,"char_end":6}]'::jsonb)
        RETURNING id;
        """,
        ctx_a["build_id"],
        ctx_a["item_id"],
        ctx_a["item_version_id"],
        ctx_a["source_revision_id"],
        inserted[0]["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
    )
    c1_id = await db_conn.fetchval(
        """
        INSERT INTO knowledge_chunks (
            build_id, item_id, item_version_id, source_revision_id, section_id,
            workspace_id, user_id, chunk_index, exact_text, retrieval_text,
            line_start, line_end, source_spans
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, 1, 'chunk1', 'chunk1', 6, 12, '[{"char_start":0,"char_end":6}]'::jsonb)
        RETURNING id;
        """,
        ctx_a["build_id"],
        ctx_a["item_id"],
        ctx_a["item_version_id"],
        ctx_a["source_revision_id"],
        inserted[0]["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
    )
    await db_conn.execute(
        """
        INSERT INTO knowledge_chunk_identifiers (
            build_id, chunk_id, source_revision_id, workspace_id, user_id,
            exact_identifier, folded_identifier, char_start, char_end
        )
        VALUES ($1, $2, $3, $4, $5, 'JR-PASS', 'jr-pass', 0, 7);
        """,
        ctx_a["build_id"],
        c0_id,
        ctx_a["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
    )
    await unit_repo.insert_build_units(
        ctx_a["build_id"],
        ctx_a["item_id"],
        ctx_a["item_version_id"],
        ctx_a["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [
            {
                "section_id": inserted[0]["id"],
                "extraction_origin": "deterministic_structural",
                "unit_type": "fact",
                "exact_text": "JR Pass covers Narita Express",
                "source_spans": [{"char_start": 0, "char_end": 10}],
            }
        ],
        conn=db_conn,
    )

    chunkless_parity = await sec_repo.verify_build_parity_pg(
        ctx_a["build_id"], tenant_a["workspace_id"], tenant_a["user_id"], conn=db_conn
    )
    assert chunkless_parity["ok"] is False
    assert any("chunkless" in e for e in chunkless_parity["errors"])

    # Link chunk 1 to section 1 -> parity passes!
    await db_conn.execute(
        "UPDATE knowledge_chunks SET section_id = $2 WHERE id = $1;",
        c1_id,
        inserted[1]["id"],
    )
    ok_parity = await sec_repo.verify_build_parity_pg(
        ctx_a["build_id"], tenant_a["workspace_id"], tenant_a["user_id"], conn=db_conn
    )
    assert ok_parity["ok"] is True
    assert ok_parity["counts"] == {
        "sections": 2,
        "chunks": 2,
        "units": 1,
        "identifiers": 1,
    }
    assert ok_parity["errors"] == []

    # Invalid span inside JSONB source_spans caught by parity check
    await db_conn.execute(
        """
        UPDATE knowledge_chunks
        SET source_spans = '[{"char_start": 10, "char_end": 5}]'::jsonb
        WHERE id = $1;
        """,
        c1_id,
    )
    span_parity = await sec_repo.verify_build_parity_pg(
        ctx_a["build_id"], tenant_a["workspace_id"], tenant_a["user_id"], conn=db_conn
    )
    assert span_parity["ok"] is False
    assert any("invalid char range" in e for e in span_parity["errors"])

    # Cross-tenant build parity check returns ok=False
    wrong_tenant = await sec_repo.verify_build_parity_pg(
        ctx_a["build_id"], tenant_b["workspace_id"], tenant_b["user_id"], conn=db_conn
    )
    assert wrong_tenant["ok"] is False


@pytest.mark.asyncio
async def test_units_repo_review_decisions_supersession_and_fts_visibility(
    db_conn: asyncpg.Connection,
) -> None:
    tenant_a = await _seed_tenant(db_conn, label="ua")
    tenant_b = await _seed_tenant(db_conn, label="ub")
    ingest = IngestRepository()
    draft_a = await ingest.create_draft(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        raw_text_input="raw",
        conn=db_conn,
    )
    ctx_a = await _seed_active_build(
        db_conn, tenant_a, title="Kyoto Notes", ingest_id=draft_a["id"]
    )
    ctx_b = await _seed_active_build(db_conn, tenant_b, title="Other Notes")

    unit_repo = KnowledgeUnitsRepository()
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)

    units = await unit_repo.insert_build_units(
        ctx_a["build_id"],
        ctx_a["item_id"],
        ctx_a["item_version_id"],
        ctx_a["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [
            {
                "extraction_origin": "bounded_ai",
                "unit_type": "preference",
                "subject": "User",
                "subject_scope": "self_personal",
                "epistemic_status": "active",
                "exact_text": "Prefers matcha espresso in Kyoto",
                "publication_state": "AUTO_PUBLISHED",
                "confidence": 0.92,
            },
            {
                "extraction_origin": "bounded_ai",
                "unit_type": "fact",
                "subject": "Alex",
                "subject_scope": "unknown",
                "epistemic_status": "suggested",
                "exact_text": "Matcha cafe review for Alex",
                "publication_state": "NEEDS_REVIEW",
                "review_reason": "ambiguous_subject",
            },
            {
                "extraction_origin": "bounded_ai",
                "unit_type": "fact",
                "exact_text": "Matcha allergy unverified claim",
                "publication_state": "NEEDS_REVIEW",
            },
            {
                "extraction_origin": "bounded_ai",
                "unit_type": "plan",
                "exact_text": "Matcha tasting planned Friday",
                "publication_state": "NEEDS_REVIEW",
            },
            {
                "extraction_origin": "bounded_ai",
                "unit_type": "fact",
                "exact_text": "Matcha hotel costs 15000 yen",
                "publication_state": "NEEDS_REVIEW",
            },
        ],
        conn=db_conn,
    )
    u_auto, u_confirm, u_reject, u_not_personal, u_correct = units

    # Unknown temporal fields stay strictly NULL
    assert u_auto["stated_source_date"] is None
    assert u_auto["event_at"] is None
    assert u_auto["due_at"] is None
    assert u_auto["valid_from"] is None
    assert u_auto["valid_to"] is None
    assert u_auto["confidence"] == pytest.approx(0.92)

    # Tenant B unit with same keyword must never leak
    await unit_repo.insert_build_units(
        ctx_b["build_id"],
        ctx_b["item_id"],
        ctx_b["item_version_id"],
        ctx_b["source_revision_id"],
        tenant_b["workspace_id"],
        tenant_b["user_id"],
        [
            {
                "extraction_origin": "bounded_ai",
                "unit_type": "fact",
                "exact_text": "Secret matcha tenant B",
                "publication_state": "AUTO_PUBLISHED",
            }
        ],
        conn=db_conn,
    )

    # Before review: FTS shows ONLY AUTO_PUBLISHED (hides all 4 NEEDS_REVIEW + tenant B)
    visible_before = await unit_repo.search_active_units_fts(
        tenant_a["workspace_id"], tenant_a["user_id"], "matcha", conn=db_conn
    )
    assert [u["id"] for u in visible_before] == [u_auto["id"]]

    # list_review_pending_units filters by ingest_id & item_id
    pending = await unit_repo.list_review_pending_units(
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        item_id=ctx_a["item_id"],
        ingest_id=draft_a["id"],
        conn=db_conn,
    )
    assert len(pending) == 4

    # Cross-tenant decision returns None
    assert (
        await unit_repo.decide_unit_review(
            u_confirm["id"],
            tenant_b["workspace_id"],
            tenant_b["user_id"],
            "confirm",
            conn=db_conn,
        )
        is None
    )

    # 1. confirm
    r_confirm = await unit_repo.decide_unit_review(
        u_confirm["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        "confirm",
        now=now,
        conn=db_conn,
    )
    assert r_confirm is not None and r_confirm["publication_state"] == "USER_CONFIRMED"

    # 2. reject
    r_reject = await unit_repo.decide_unit_review(
        u_reject["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        "reject",
        now=now,
        conn=db_conn,
    )
    assert r_reject is not None and r_reject["publication_state"] == "REJECTED"

    # 3. mark_not_personal
    r_third = await unit_repo.decide_unit_review(
        u_not_personal["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        "mark_not_personal",
        now=now,
        conn=db_conn,
    )
    assert r_third is not None
    assert r_third["subject_scope"] == "third_party"
    assert r_third["publication_state"] == "USER_CONFIRMED"

    # 4. edit_correction (requires correction_text; non-destructive supersession)
    with pytest.raises(ValueError, match="correction_text"):
        await unit_repo.decide_unit_review(
            u_correct["id"],
            tenant_a["workspace_id"],
            tenant_a["user_id"],
            "edit_correction",
            correction_text="   ",
            conn=db_conn,
        )

    r_new = await unit_repo.decide_unit_review(
        u_correct["id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        "edit_correction",
        correction_text="Matcha hotel actually costs 18000 yen",
        now=now,
        conn=db_conn,
    )
    assert r_new is not None
    assert r_new["id"] != u_correct["id"]
    assert r_new["extraction_origin"] == "user_correction"
    assert r_new["publication_state"] == "USER_CONFIRMED"
    assert r_new["superseded_unit_id"] == u_correct["id"]

    old_row = await db_conn.fetchrow(
        "SELECT publication_state, valid_to, superseded_by_unit_id FROM knowledge_units WHERE id = $1;",
        u_correct["id"],
    )
    assert old_row is not None
    assert old_row["publication_state"] == "HISTORICAL"
    assert old_row["valid_to"] == now
    assert old_row["superseded_by_unit_id"] == r_new["id"]

    # After review: FTS shows u_auto, u_confirm, u_not_personal, r_new (hides rejected & historical)
    visible_after = await unit_repo.search_active_units_fts(
        tenant_a["workspace_id"], tenant_a["user_id"], "matcha", conn=db_conn
    )
    assert {u["id"] for u in visible_after} == {
        u_auto["id"],
        u_confirm["id"],
        u_not_personal["id"],
        r_new["id"],
    }

    # Bulk mark DISPUTED (non-destructive)
    updated_count = await unit_repo.mark_units_disputed_or_historical(
        [u_auto["id"]],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        new_state="DISPUTED",
        now=now,
        conn=db_conn,
    )
    assert updated_count == 1
    active_after_dispute = await unit_repo.list_active_units_for_item(
        tenant_a["workspace_id"], tenant_a["user_id"], ctx_a["item_id"], conn=db_conn
    )
    assert u_auto["id"] not in {u["id"] for u in active_after_dispute}
    still_exists = await db_conn.fetchval(
        "SELECT publication_state FROM knowledge_units WHERE id = $1;", u_auto["id"]
    )
    assert still_exists == "DISPUTED"


@pytest.mark.asyncio
async def test_units_repo_list_units_for_draft_pagination_filter_and_isolation(
    db_conn: asyncpg.Connection,
) -> None:
    tenant_a = await _seed_tenant(db_conn, label="lp_a")
    tenant_b = await _seed_tenant(db_conn, label="lp_b")
    ingest = IngestRepository()
    unit_repo = KnowledgeUnitsRepository()

    draft_a = await ingest.create_draft(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        raw_text_input="draft a",
        conn=db_conn,
    )
    ctx_a = await _seed_active_build(
        db_conn, tenant_a, title="Draft A Item", ingest_id=draft_a["id"]
    )
    await db_conn.execute(
        """
        UPDATE ingest_drafts
        SET source_revision_id = $2, item_id = $3
        WHERE id = $1;
        """,
        draft_a["id"],
        ctx_a["source_revision_id"],
        ctx_a["item_id"],
    )

    # Second draft for tenant A via ksr.ingest_id fallback only (no draft.source_revision_id/item_id)
    draft_a_fallback = await ingest.create_draft(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        raw_text_input="draft a fallback",
        conn=db_conn,
    )
    ctx_a_fb = await _seed_active_build(
        db_conn, tenant_a, title="Draft A Fallback", ingest_id=draft_a_fallback["id"]
    )

    draft_b = await ingest.create_draft(
        workspace_id=tenant_b["workspace_id"],
        user_id=tenant_b["user_id"],
        raw_text_input="draft b",
        conn=db_conn,
    )
    ctx_b = await _seed_active_build(
        db_conn, tenant_b, title="Draft B Item", ingest_id=draft_b["id"]
    )
    await db_conn.execute(
        """
        UPDATE ingest_drafts
        SET source_revision_id = $2, item_id = $3
        WHERE id = $1;
        """,
        draft_b["id"],
        ctx_b["source_revision_id"],
        ctx_b["item_id"],
    )

    # Seed 5 units across multiple publication states for draft_a with controlled timestamps
    base = datetime(2026, 12, 24, 15, 0, 0, tzinfo=UTC)
    seeded = await unit_repo.insert_build_units(
        ctx_a["build_id"],
        ctx_a["item_id"],
        ctx_a["item_version_id"],
        ctx_a["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [
            {"extraction_origin": "bounded_ai", "unit_type": "fact", "exact_text": "u0 auto", "publication_state": "AUTO_PUBLISHED"},
            {"extraction_origin": "bounded_ai", "unit_type": "fact", "exact_text": "u1 pending", "publication_state": "NEEDS_REVIEW"},
            {"extraction_origin": "bounded_ai", "unit_type": "fact", "exact_text": "u2 confirmed", "publication_state": "USER_CONFIRMED"},
            {"extraction_origin": "bounded_ai", "unit_type": "fact", "exact_text": "u3 pending", "publication_state": "NEEDS_REVIEW"},
            {"extraction_origin": "bounded_ai", "unit_type": "fact", "exact_text": "u4 rejected", "publication_state": "REJECTED"},
        ],
        conn=db_conn,
    )
    for idx, unit in enumerate(seeded):
        await db_conn.execute(
            "UPDATE knowledge_units SET created_at = $2 WHERE id = $1;",
            unit["id"],
            base + timedelta(seconds=idx),
        )
    expected_ids = [u["id"] for u in seeded]

    # Seed tenant A fallback draft unit and tenant B unit
    fb_units = await unit_repo.insert_build_units(
        ctx_a_fb["build_id"],
        ctx_a_fb["item_id"],
        ctx_a_fb["item_version_id"],
        ctx_a_fb["source_revision_id"],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        [{"extraction_origin": "bounded_ai", "unit_type": "fact", "exact_text": "fb unit", "publication_state": "NEEDS_REVIEW"}],
        conn=db_conn,
    )
    await unit_repo.insert_build_units(
        ctx_b["build_id"],
        ctx_b["item_id"],
        ctx_b["item_version_id"],
        ctx_b["source_revision_id"],
        tenant_b["workspace_id"],
        tenant_b["user_id"],
        [{"extraction_origin": "bounded_ai", "unit_type": "fact", "exact_text": "tenant b secret", "publication_state": "AUTO_PUBLISHED"}],
        conn=db_conn,
    )

    # 1. All states ascending + pagination across pages
    page1, total1 = await unit_repo.list_units_for_draft(
        tenant_a["workspace_id"], tenant_a["user_id"], draft_a["id"], limit=2, offset=0, conn=db_conn
    )
    page2, total2 = await unit_repo.list_units_for_draft(
        tenant_a["workspace_id"], tenant_a["user_id"], draft_a["id"], limit=2, offset=2, conn=db_conn
    )
    page3, total3 = await unit_repo.list_units_for_draft(
        tenant_a["workspace_id"], tenant_a["user_id"], draft_a["id"], limit=2, offset=4, conn=db_conn
    )
    page_empty, total_empty = await unit_repo.list_units_for_draft(
        tenant_a["workspace_id"], tenant_a["user_id"], draft_a["id"], limit=2, offset=10, conn=db_conn
    )
    assert (total1, total2, total3, total_empty) == (5, 5, 5, 5)
    assert [u["id"] for u in page1 + page2 + page3] == expected_ids
    assert page_empty == []

    # 2. State filtering (case/whitespace normalized)
    pending, pending_total = await unit_repo.list_units_for_draft(
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        draft_a["id"],
        publication_state="  needs_review ",
        limit=1,
        offset=1,
        conn=db_conn,
    )
    assert pending_total == 2
    assert [u["id"] for u in pending] == [expected_ids[3]]

    # 3. Fallback scoping via ksr.ingest_id when draft pointers are unset
    fb_rows, fb_total = await unit_repo.list_units_for_draft(
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        draft_a_fallback["id"],
        conn=db_conn,
    )
    assert fb_total == 1
    assert [u["id"] for u in fb_rows] == [fb_units[0]["id"]]

    # 4. Tenant isolation & unknown draft return ([], 0)
    cross_rows, cross_total = await unit_repo.list_units_for_draft(
        tenant_b["workspace_id"],
        tenant_b["user_id"],
        draft_a["id"],
        conn=db_conn,
    )
    assert (cross_rows, cross_total) == ([], 0)

    missing_rows, missing_total = await unit_repo.list_units_for_draft(
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        uuid.uuid4(),
        conn=db_conn,
    )
    assert (missing_rows, missing_total) == ([], 0)

    # 5. mark_not_personal honors explicit subject_scope while defaulting to third_party
    r_explicit_scope = await unit_repo.decide_unit_review(
        expected_ids[1],
        tenant_a["workspace_id"],
        tenant_a["user_id"],
        "mark_not_personal",
        subject_scope="general_reference",
        conn=db_conn,
    )
    assert r_explicit_scope is not None
    assert r_explicit_scope["subject_scope"] == "general_reference"
    assert r_explicit_scope["publication_state"] == "USER_CONFIRMED"


@pytest.mark.asyncio
async def test_vector_store_payload_indexes_and_verify_build_vector_parity() -> None:
    for field in ("section_id", "unit_id", "subject_scope", "publication_state", "tags"):
        assert field in PAYLOAD_INDEX_FIELDS

    client = _InMemoryQdrantClient()
    store = QdrantVectorStore(client=client, collection_name="wikime_parity_test")

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    build_id = uuid.uuid4()
    src_rev_id = uuid.uuid4()
    sec_0 = str(uuid.uuid4())
    sec_1 = str(uuid.uuid4())

    p0 = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        build_id=build_id,
        source_revision_id=src_rev_id,
        vector_role="chunk",
        chunk_index=0,
        status="INDEXED",
        vector=_unit_vec(0),
        payload={"section_id": sec_0, "publication_state": "AUTO_PUBLISHED"},
    )
    p1 = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        build_id=build_id,
        source_revision_id=src_rev_id,
        vector_role="chunk",
        chunk_index=1,
        status="INDEXED",
        vector=_unit_vec(1),
        payload={"section_id": sec_1, "publication_state": "AUTO_PUBLISHED"},
    )
    ids = await store.upsert_version_points(points=[p0, p1])
    str_ids = [str(i) for i in ids]

    # PASS case with mapping check
    ok_res = await store.verify_build_vector_parity(
        ws_id,
        uid,
        build_id,
        str_ids,
        expected_status="INDEXED",
        expected_section_ids={str_ids[0]: sec_0, str_ids[1]: sec_1},
    )
    assert ok_res == {
        "ok": True,
        "expected_count": 2,
        "actual_count": 2,
        "missing_ids": [],
        "payload_mismatches": [],
    }

    # Missing ID case
    ghost_id = str(make_v2_build_point_id(build_id, "chunk", src_rev_id, 99))
    miss_res = await store.verify_build_vector_parity(
        ws_id, uid, build_id, [*str_ids, ghost_id], expected_status="INDEXED"
    )
    assert miss_res["ok"] is False
    assert miss_res["missing_ids"] == [ghost_id]

    # Payload mismatch (wrong section_id + wrong status)
    bad_payload = await store.verify_build_vector_parity(
        ws_id,
        uid,
        build_id,
        str_ids,
        expected_status="STAGED",
        expected_section_ids={str_ids[0]: "wrong-sec"},
    )
    assert bad_payload["ok"] is False
    assert bad_payload["actual_count"] == 0
    assert len(bad_payload["payload_mismatches"]) == 2

    # Sequence section_id absence check
    missing_sec = await store.verify_build_vector_parity(
        ws_id,
        uid,
        build_id,
        str_ids,
        expected_status="INDEXED",
        expected_section_ids=[sec_0, str(uuid.uuid4())],
    )
    assert missing_sec["ok"] is False
    assert any("absent" in m["issues"][0] for m in missing_sec["payload_mismatches"])
