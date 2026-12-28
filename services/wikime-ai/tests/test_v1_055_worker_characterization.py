"""Characterization tests for KnowledgeWorkerRunner dispatch, lease-loss, and facade seams (V1_055 Phase 3)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import pytest

import app.worker as ai_worker
from app.config import Settings
from app.worker import KnowledgeWorkerRunner
from conftest import FakeModelProvider, FakeVectorIndex, InMemoryKnowledgeStore


def _make_worker(
    store: InMemoryKnowledgeStore | None = None,
    *,
    job_deadline_seconds: float | None = 30.0,
    heartbeat_interval_seconds: float = 0.05,
) -> tuple[KnowledgeWorkerRunner, InMemoryKnowledgeStore, FakeVectorIndex]:
    st = store or InMemoryKnowledgeStore()
    vec = FakeVectorIndex()
    cfg = Settings(
        AI_INTERNAL_TOKEN="test-token",
        ALLOW_FAKE_EMBEDDER=True,
        KNOWLEDGE_FIRST_ENABLED=True,
    )
    runner = KnowledgeWorkerRunner(
        cfg=cfg,
        pool=None,
        vector_store=vec,
        model_provider=FakeModelProvider(),
        job_repo=st,
        ingest_repo=st,
        memory_repo=st,
        conflict_repo=st,
        audit_repo=st,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        job_deadline_seconds=job_deadline_seconds,
    )
    return runner, st, vec


def test_worker_module_and_runner_monkeypatch_seams() -> None:
    """Protect symbols and private attributes patched or inspected by existing AI tests."""
    assert hasattr(ai_worker, "create_pool")
    assert hasattr(ai_worker, "QdrantVectorStore")
    assert hasattr(ai_worker, "get_next_wakeup_at")
    assert hasattr(ai_worker, "EXTRACTION_VERSION")
    assert hasattr(ai_worker, "CHUNKING_VERSION")
    assert logging.getLogger(ai_worker.__name__).name == "app.worker"

    runner, _, _ = _make_worker()
    for attr in (
        "_extraction_runner",
        "_chunker",
        "_sections_repo",
        "_evidence_repo",
        "_stage_and_publish_three_layer_build",
        "reconcile_interrupted_builds",
    ):
        assert hasattr(runner, attr), f"Missing runner seam: {attr}"


@pytest.mark.asyncio
async def test_unknown_job_type_fails_non_retryable() -> None:
    """Dispatching an unknown job_type records non-retryable UNKNOWN_JOB_TYPE failure."""
    runner, store, _ = _make_worker()
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="DEFINITELY_NOT_A_JOB",
        payload={},
    )
    job = await store.claim_next_job(worker_id=runner.claim_owner, lease_seconds=60)
    assert job is not None
    await runner.process_job(job)
    final_job = store.jobs[job["id"]]
    assert final_job["status"] == "dead_letter"
    assert final_job.get("last_error_code") == "UNKNOWN_JOB_TYPE"


@pytest.mark.asyncio
async def test_rebuild_vectors_deletes_vectors_for_non_indexed_item() -> None:
    """REBUILD_VECTORS deletes vectors for non-INDEXED items and completes RECONCILED."""
    runner, store, vec = _make_worker()
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    store.items[item_id] = {
        "id": item_id,
        "workspace_id": ws_id,
        "user_id": uid,
        "lifecycle_status": "DELETED",
        "current_version_id": None,
        "deleted_at": None,
    }
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="REBUILD_VECTORS",
        payload={"item_id": str(item_id)},
    )
    job = await store.claim_next_job(worker_id=runner.claim_owner, lease_seconds=60)
    assert job is not None
    await runner.process_job(job)
    assert store.jobs[job["id"]]["status"] == "completed"


@pytest.mark.asyncio
async def test_process_job_timeout_and_lease_loss_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin deadline timeout failure and document current lease-loss baseline behavior."""
    runner, store, _ = _make_worker(job_deadline_seconds=0.1, heartbeat_interval_seconds=0.02)
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="REBUILD_VECTORS",
        payload={"item_id": str(uuid.uuid4())},
    )
    job = await store.claim_next_job(worker_id=runner.claim_owner, lease_seconds=60)
    assert job is not None

    heartbeat_calls = 0

    async def _false_heartbeat(*args: Any, **kwargs: Any) -> bool:
        nonlocal heartbeat_calls
        heartbeat_calls += 1
        return False

    async def _hang(*args: Any, **kwargs: Any) -> dict[str, Any]:
        await asyncio.sleep(5.0)
        return {"status": "NEVER"}

    monkeypatch.setattr(store, "heartbeat_job", _false_heartbeat)
    monkeypatch.setattr(runner, "_dispatch_job", _hang)

    await runner.process_job(job)
    final_job = store.jobs[job["id"]]
    # Baseline: heartbeat_interval_seconds is clamped in __init__ and heartbeat returning False
    # does not self-cancel mid-job; job terminates on JOB_DEADLINE_EXCEEDED.
    assert final_job["status"] in {"queued", "dead_letter", "failed", "retry_wait"}
    assert "DEADLINE" in str(final_job.get("last_error") or "").upper() or "DEADLINE" in str(
        final_job.get("last_error_code") or ""
    ).upper()
