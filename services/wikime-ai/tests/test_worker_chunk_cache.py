"""Tests for Phase 7 worker chunk cache reuse, whitespace preservation, and stage logs."""

from __future__ import annotations

import hashlib
import logging
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings  # noqa: E402
from app.extraction.runner import SubprocessExtractionRunner  # noqa: E402
from app.worker import CHUNKING_VERSION, EXTRACTION_VERSION, KnowledgeWorkerRunner  # noqa: E402
from conftest import (  # noqa: E402
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
)


def _make_worker(
    *,
    tmp_path: Path,
    store: InMemoryKnowledgeStore,
    vec_index: FakeVectorIndex,
    provider: FakeModelProvider,
    now: datetime,
) -> KnowledgeWorkerRunner:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg = Settings(
        _env_file=None,
        UPLOAD_STORAGE_ROOT=str(uploads_dir),
        POSTGRES_URL="",
    )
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
        claim_owner="worker-cache-test",
        heartbeat_path=tmp_path / "worker.heartbeat",
        now_fn=lambda: now,
    )


@pytest.mark.asyncio
async def test_worker_reuses_cached_chunks_and_preserves_code_whitespace_and_line_provenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now=now,
    )

    code_text = "    # leading indent preserved\ndef add(a, b):\n\treturn a + b\n"
    code_bytes = code_text.encode("utf-8")
    storage_key = f"{ws_id}/helper.py"
    (tmp_path / "uploads" / str(ws_id)).mkdir(parents=True, exist_ok=True)
    (tmp_path / "uploads" / storage_key).write_bytes(code_bytes)

    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {
                "source_kind": "file",
                "original_filename": "helper.py",
                "declared_mime": "text/x-python",
                "byte_size": len(code_bytes),
                "sha256_hash": hashlib.sha256(code_bytes).hexdigest(),
                "storage_key": storage_key,
            }
        ],
        now=now,
    )
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=draft["id"],
        target_revision=1,
        now=now,
    )

    proc_res = await worker.run_once()
    assert proc_res is not None
    assert proc_res["outcome"] == "AWAITING_REVIEW"

    updated = await store.get_draft(ingest_id=draft["id"], workspace_id=ws_id, user_id=uid)
    assert updated is not None
    meta = updated["sources"][0]["extraction_metadata"]
    assert meta["extracted_text"] == code_text
    assert meta["extraction_version"] == EXTRACTION_VERSION
    assert meta["chunking_version"] == CHUNKING_VERSION
    assert isinstance(meta["cached_chunks"], list) and len(meta["cached_chunks"]) == 1
    assert meta["cached_chunks"][0]["line_start"] == 1
    assert meta["cached_chunks"][0]["line_end"] == 3

    # Ensure PUBLISH_MEMORY does NOT re-extract or re-chunk when cached_chunks match
    def _forbid_call(*_args, **_kwargs):
        raise AssertionError("Should not re-extract or re-chunk when cached_chunks are valid!")

    monkeypatch.setattr(worker._extraction_runner, "extract_bytes", _forbid_call)
    monkeypatch.setattr(worker._chunker, "chunk_text", _forbid_call)
    monkeypatch.setattr(worker._chunker, "chunk_code_blocks", _forbid_call)
    monkeypatch.setattr(worker._chunker, "chunk_extraction", _forbid_call)

    await store.transition_status(ingest_id=draft["id"], to_status="INDEXING", now=now)
    await store.enqueue_job(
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

    published_chunks = list(store.chunks.values())
    assert len(published_chunks) == 1
    assert published_chunks[0]["chunk_text"] == code_text
    assert published_chunks[0]["line_start"] == 1
    assert published_chunks[0]["line_end"] == 3

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "worker.process_upload.stages" in log_text
    assert "extraction_ms=" in log_text
    assert "summarization_ms=" in log_text
    assert "conflict_eval_ms=" in log_text
    assert "worker.publish_memory.stages" in log_text
    assert "embedding_ms=" in log_text
    assert "vector_publish_ms=" in log_text
    assert "leading indent preserved" not in log_text


@pytest.mark.asyncio
async def test_worker_invalidates_stale_chunk_cache_version_cleanly(tmp_path: Path) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now=now,
    )

    code_text = "def fresh():\n\treturn 42\n"
    draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {
                "source_kind": "file",
                "original_filename": "fresh.py",
                "declared_mime": "text/x-python",
                "byte_size": len(code_text.encode("utf-8")),
                "sha256_hash": "abc",
                "extraction_status": "EXTRACTED",
                "extraction_metadata": {
                    "extracted_text": code_text,
                    "exact_source_sha256": "wrong-sha",
                    "extraction_version": "old-ver",
                    "chunking_version": "old-ver",
                    "preserve_whitespace": True,
                    "is_code": True,
                    "cached_chunks": [{"chunk_index": 0, "text": "STALE CHUNK"}],
                },
            }
        ],
        now=now,
    )
    store.drafts[draft["id"]].update(
        {
            "status": "INDEXING",
            "proposed_title": "Fresh Code",
            "proposed_summary": "Fresh summary",
        }
    )
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PUBLISH_MEMORY",
        ingest_id=draft["id"],
        target_revision=1,
        now=now,
    )

    res = await worker.run_once()
    assert res is not None
    assert res["outcome"] == "INDEXED"
    published_chunks = list(store.chunks.values())
    assert len(published_chunks) == 1
    assert published_chunks[0]["chunk_text"] == code_text
    assert published_chunks[0]["line_start"] == 1
    assert published_chunks[0]["line_end"] == 2
