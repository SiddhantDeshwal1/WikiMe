"""Tests for KnowledgeWorkerRunner job lifecycle, crash/lease recovery, Qdrant reconciliation, and cleanup."""

from __future__ import annotations

import hashlib
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings  # noqa: E402
from app.extraction.runner import SubprocessExtractionRunner  # noqa: E402
from app.nvidia.schemas import NvidiaRateLimitError  # noqa: E402
from app.worker import KnowledgeWorkerRunner  # noqa: E402
from conftest import (  # noqa: E402
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
    make_unit_vector,
)
from wikime_db.vector_store import VectorPoint, make_point_id  # noqa: E402


def _make_worker(
    *,
    tmp_path: Path,
    store: InMemoryKnowledgeStore,
    vec_index: FakeVectorIndex,
    provider: FakeModelProvider,
    claim_owner: str = "worker-1",
    now_ref: list[datetime] | None = None,
    deterministic_ingest: bool = True,
) -> KnowledgeWorkerRunner:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    hb_file = tmp_path / "worker.heartbeat"
    cfg = Settings(
        _env_file=None,
        UPLOAD_STORAGE_ROOT=str(uploads_dir),
        POSTGRES_URL="",
        KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED=deterministic_ingest,
    )
    clock = (lambda: now_ref[0]) if now_ref is not None else (lambda: datetime.now(UTC))
    return KnowledgeWorkerRunner(
        cfg=cfg,
        pool=None,
        vector_store=vec_index,
        model_provider=provider,
        extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
        job_repo=store,
        ingest_repo=store,
        memory_repo=store,
        conflict_repo=store,
        audit_repo=store,
        claim_owner=claim_owner,
        heartbeat_path=hb_file,
        now_fn=clock,
    )


@pytest.mark.asyncio
async def test_process_upload_and_publish_memory_full_lifecycle(tmp_path: Path) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)
    now_ref = [now]

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now_ref=now_ref,
    )

    uploads_dir = tmp_path / "uploads"
    content_bytes = b"# Nemotron Notes\n\nWikiMe embeds knowledge into 2048-dim vectors.\n"
    storage_key = f"{ws_id}/notes.md"
    (uploads_dir / ws_id.hex[:0]).mkdir(parents=True, exist_ok=True)
    (uploads_dir / str(ws_id)).mkdir(parents=True, exist_ok=True)
    (uploads_dir / storage_key).write_bytes(content_bytes)

    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {
                "source_kind": "file",
                "original_filename": "notes.md",
                "declared_mime": "text/markdown",
                "detected_mime": "text/markdown",
                "byte_size": len(content_bytes),
                "sha256_hash": hashlib.sha256(content_bytes).hexdigest(),
                "storage_key": storage_key,
            }
        ],
        now=now,
    )
    job = await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=draft["id"],
        target_revision=1,
        now=now,
    )

    res = await worker.run_once()
    assert res is not None
    assert res["outcome"] == "AWAITING_REVIEW"
    assert (tmp_path / "worker.heartbeat").is_file()

    updated_draft = await store.get_draft(ingest_id=draft["id"], workspace_id=ws_id, user_id=uid)
    assert updated_draft is not None
    assert updated_draft["status"] == "AWAITING_REVIEW"
    assert updated_draft["proposed_title"] == "notes"
    assert updated_draft["sources"][0]["extraction_status"] == "EXTRACTED"
    assert store.jobs[job["id"]]["status"] == "completed"
    # Zero generation-model calls during deterministic ingestion
    assert not provider.structured_calls

    # Confirm draft -> INDEXING and enqueue PUBLISH_MEMORY
    await store.transition_status(ingest_id=draft["id"], to_status="INDEXING", now=now)
    pub_job = await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PUBLISH_MEMORY",
        ingest_id=draft["id"],
        target_revision=1,
        now=now,
    )

    pub_res = await worker.run_once()
    assert pub_res is not None
    assert pub_res["outcome"] == "INDEXED"
    assert store.jobs[pub_job["id"]]["status"] == "completed"

    final_draft = await store.get_draft(ingest_id=draft["id"], workspace_id=ws_id, user_id=uid)
    assert final_draft is not None
    assert final_draft["status"] == "INDEXED"
    item_id = final_draft["item_id"]
    ver_id = final_draft["item_version_id"]
    assert item_id is not None and ver_id is not None

    # Verify deterministic UUIDv5 Qdrant points exist with status=INDEXED
    expected_summary_pid = str(make_point_id(ver_id, "summary"))
    expected_chunk_pid = str(make_point_id(ver_id, "chunk", 0))
    assert expected_summary_pid in vec_index.points
    assert expected_chunk_pid in vec_index.points
    assert vec_index.points[expected_summary_pid]["payload"]["status"] == "INDEXED"
    assert vec_index.points[expected_chunk_pid]["payload"]["status"] == "INDEXED"
    assert any(a["action"] == "MEMORY_PUBLISHED" for a in store.audit_logs)


@pytest.mark.asyncio
async def test_extracting_failure_marks_non_retryable_and_dead_letters(tmp_path: Path) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now_ref=[now],
    )

    uploads_dir = tmp_path / "uploads" / str(ws_id)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    bad_bytes = b"\xff\xfe\x00\x01corrupt-binary"
    storage_key = f"{ws_id}/bad.txt"
    (tmp_path / "uploads" / storage_key).write_bytes(bad_bytes)

    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {
                "source_kind": "file",
                "original_filename": "bad.txt",
                "declared_mime": "text/plain",
                "byte_size": len(bad_bytes),
                "sha256_hash": hashlib.sha256(bad_bytes).hexdigest(),
                "storage_key": storage_key,
            }
        ],
        now=now,
    )
    job = await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=draft["id"],
        now=now,
    )

    res = await worker.run_once()
    assert res is not None
    assert res["outcome"] == "FAILED:EXTRACTING"

    failed_draft = await store.get_draft(ingest_id=draft["id"], workspace_id=ws_id, user_id=uid)
    assert failed_draft is not None
    assert failed_draft["status"] == "FAILED"
    assert failed_draft["failure_stage"] == "EXTRACTING"
    assert failed_draft["retryable"] is False
    assert store.jobs[job["id"]]["status"] == "dead_letter"
    assert store.jobs[job["id"]]["retryable"] is False


@pytest.mark.asyncio
async def test_analyzing_rate_limit_retries_with_backoff_and_succeeds(tmp_path: Path) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)
    now_ref = [now]

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    calls = 0

    def flaky_structured(messages, response_model):
        nonlocal calls
        del messages, response_model
        calls += 1
        if calls == 1:
            raise NvidiaRateLimitError("429 upstream limit", retry_after_seconds=2.0)
        return {
            "title": "Recovered Title",
            "summary": "Recovered summary.",
            "topics": ["Resilience"],
            "entities": ["WikiMe"],
            "claims": ["Retries succeed."],
        }

    provider.structured_handlers["StructuredDocumentExtraction"] = flaky_structured
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now_ref=now_ref,
        deterministic_ingest=False,
    )

    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input="Resilience notes for WikiMe worker retries.",
        now=now,
    )
    job = await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=draft["id"],
        now=now,
    )

    first = await worker.run_once()
    assert first is not None
    assert first["outcome"] == "FAILED:ANALYZING"
    assert store.jobs[job["id"]]["status"] == "failed"
    assert store.jobs[job["id"]]["retryable"] is True
    assert store.jobs[job["id"]]["next_attempt_at"] > now
    assert store.drafts[draft["id"]]["status"] == "FAILED"
    assert store.drafts[draft["id"]]["failure_stage"] == "ANALYZING"
    assert store.drafts[draft["id"]]["retryable"] is True

    # Reset draft to QUEUED (or retry_draft) and advance clock past backoff
    store.drafts[draft["id"]]["status"] = "QUEUED"
    now_ref[0] = store.jobs[job["id"]]["next_attempt_at"] + timedelta(seconds=1)
    second = await worker.run_once()
    assert second is not None
    assert second["outcome"] == "AWAITING_REVIEW"
    assert store.jobs[job["id"]]["status"] == "completed"


@pytest.mark.asyncio
async def test_crash_lease_recovery_by_second_worker(tmp_path: Path) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)
    now_ref = [now]

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input="Crash recovery test content.",
        now=now,
    )
    job = await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=draft["id"],
        now=now,
    )

    # Simulate worker-1 claiming the job, moving draft to EXTRACTING, and crashing before completion
    claimed = await store.claim_next_job(worker_id="worker-1", lease_seconds=120, now=now)
    assert claimed is not None
    await store.transition_status(ingest_id=draft["id"], to_status="EXTRACTING", now=now)

    # Advance time beyond 120s lease expiration -> worker-2 reclaims and completes
    now_ref[0] = now + timedelta(seconds=125)
    worker2 = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        claim_owner="worker-2",
        now_ref=now_ref,
    )
    res = await worker2.run_once()
    assert res is not None
    assert res["outcome"] == "AWAITING_REVIEW"
    assert store.jobs[job["id"]]["status"] == "completed"
    assert store.jobs[job["id"]]["claim_owner"] == "worker-2"
    assert store.jobs[job["id"]]["attempt_count"] == 2


@pytest.mark.asyncio
async def test_publish_partial_qdrant_cleanup_schedules_rebuild_and_reconciles(tmp_path: Path) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now_ref=[now],
    )

    # Existing memory v1 with vectors in Qdrant
    old_pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Old Memory",
        summary="Outdated content",
        extracted_text="Outdated content",
        now=now,
    )
    old_item_id = old_pub["item"]["id"]
    old_ver_id = old_pub["version"]["id"]
    old_pid = make_point_id(old_ver_id, "summary")
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=old_item_id,
                item_version_id=old_ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=make_unit_vector(),
                point_id=old_pid,
            )
        ]
    )

    # New draft with REPLACE_EXISTING resolution pointing to old_item_id
    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input="Updated authoritative content replacing old memory.",
        now=now,
    )
    store.drafts[draft["id"]].update(
        {
            "status": "INDEXING",
            "proposed_title": "Updated Memory",
            "proposed_summary": "Updated authoritative summary.",
        }
    )
    conflict = await store.create_conflict(
        ingest_id=draft["id"],
        workspace_id=ws_id,
        user_id=uid,
        existing_item_id=old_item_id,
        existing_version_id=old_ver_id,
        review_revision=1,
        match_kind="MANDATORY_SIMILARITY_CONTRADICTION",
        similarity_score=0.95,
        now=now,
    )
    store.conflicts[conflict["id"]]["resolution_status"] = "RESOLVED"
    store.conflicts[conflict["id"]]["resolution_action"] = "REPLACE_EXISTING"

    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PUBLISH_MEMORY",
        ingest_id=draft["id"],
        target_revision=1,
        now=now,
    )

    # Inject partial failure during superseded vector cleanup
    vec_index.fail_on_reconcile = RuntimeError("Transient Qdrant delete timeout")
    pub_res = await worker.run_once()
    assert pub_res is not None
    assert pub_res["outcome"] == "INDEXED"

    # Old vector still orphaned in Qdrant, and REBUILD_VECTORS job was enqueued
    assert str(old_pid) in vec_index.points
    rebuild_jobs = [j for j in store.jobs.values() if j["job_type"] == "REBUILD_VECTORS"]
    assert len(rebuild_jobs) == 1
    assert rebuild_jobs[0]["status"] == "queued"

    # Clear failure and run REBUILD_VECTORS -> old vector purged, new vector retained
    vec_index.fail_on_reconcile = None
    reb_res = await worker.run_once()
    assert reb_res is not None
    assert reb_res["outcome"] == "RECONCILED"
    assert str(old_pid) not in vec_index.points
    new_ver_id = store.items[old_item_id]["current_version_id"]
    assert str(make_point_id(new_ver_id, "summary")) in vec_index.points


@pytest.mark.asyncio
async def test_cleanup_expired_drafts_deletes_files_and_marks_discarded(tmp_path: Path) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    old_ts = datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)
    now = old_ts + timedelta(days=8)

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now_ref=[now],
    )

    storage_key = f"{ws_id}/expired.txt"
    target_file = tmp_path / "uploads" / storage_key
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text("expired upload", encoding="utf-8")

    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {
                "source_kind": "file",
                "original_filename": "expired.txt",
                "sha256_hash": "abc",
                "storage_key": storage_key,
            }
        ],
        expires_in_days=7,
        now=old_ts,
    )
    store.drafts[draft["id"]]["status"] = "AWAITING_REVIEW"

    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="CLEANUP_EXPIRED_DRAFTS",
        now=now,
    )

    res = await worker.run_once()
    assert res is not None
    assert res["outcome"] == "CLEANED_UP"
    assert store.drafts[draft["id"]]["status"] == "DISCARDED"
    assert not target_file.exists()
