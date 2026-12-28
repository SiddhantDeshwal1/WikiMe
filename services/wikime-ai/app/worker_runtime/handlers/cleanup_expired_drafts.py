"""CLEANUP_EXPIRED_DRAFTS job handler."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import signal
import socket
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

import asyncpg
from wikime_db import (
    QdrantVectorStore,
    VectorIndex,
    VectorPoint,
    acquire_workspace_lock,
    close_pool,
    compute_exact_source_sha256,
    create_pool,
    make_point_id,
)
from wikime_db.repositories import (
    AuditRepository,
    ConflictRepository,
    IngestRepository,
    JobRepository,
    KnowledgeEvidenceRepository,
    KnowledgeSectionsRepository,
    KnowledgeUnitsRepository,
    MemoryRepository,
)

from app.chunking.chunker import TextChunk, TokenAwareChunker
from app.chunking.contextualizer import ChunkContextualizer
from app.chunking.section_chunker import chunk_sections
from app.chunking.summarizer import MapReduceSummarizer
from app.chunking.v2_chunker import V2BoundedChunker
from app.config import Settings, embedding_fingerprint_from_settings, get_settings
from app.conflicts.evaluator import ConflictEvaluator
from app.conflicts.rules import compute_normalized_content_hash
from app.extraction.code_text import build_code_blocks
from app.extraction.deterministic_ingest import (
    build_deterministic_overlap_result,
    build_deterministic_review_summary,
)
from app.extraction.lossless_parser import parse_lossless_blocks
from app.extraction.protocols import ExtractionError, ExtractionResult, ExtractionRunner
from app.extraction.runner import (
    SubprocessExtractionRunner,
    enforce_submission_char_limit,
)
from app.extraction.text_md import parse_structured_paragraphs
from app.ingestion.bounded_enricher import BoundedUnitEnricher, estimate_tokens
from app.ingestion.overlap_detector import detect_overlaps
from app.ingestion.retrieval_aids import (
    build_section_summary_record,
    extract_deterministic_tags,
    should_generate_section_summary,
)
from app.ingestion.section_builder import (
    SectionBuildResult,
    build_sections_and_structural_units,
)
from app.ingestion.source_stage1_indexer import (
    ParityCheckOutcome,
    Stage1IndexRequest,
    Stage1PersistPayload,
    Stage1SourceIndexer,
)
from app.nvidia.client import NvidiaHttpClient
from app.nvidia.protocols import ModelProvider
from app.nvidia.schemas import NvidiaProviderError
from app.providers import build_model_provider
from app.publication.index_publisher import (
    IndexBuildSpec,
    ParityCheckError,
    StagedIndexPublisher,
)
from app.publication.v2_builder import extract_chunk_identifiers, make_v2_point_id
from app.rag.v2_telemetry import (
    ProviderLaneLimiter,
    RedactedDiagnosticEvent,
    WorkerReliabilityMetrics,
    use_provider_lane,
)

from app.worker_runtime.context import (
    CHUNK_VECTOR_ROLE,
    CHUNKING_VERSION,
    DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    DEFAULT_HEARTBEAT_PATH,
    DEFAULT_LEASE_SECONDS,
    DEFAULT_POLL_SECONDS,
    DEFAULT_REDIS_BACKOFF_BASE_SECONDS,
    DEFAULT_REDIS_BACKOFF_MAX_SECONDS,
    EMBED_BATCH_SIZE,
    EXTRACTION_VERSION,
    JOB_BACKFILL_GENERATION,
    JOB_CLEANUP_EXPIRED_DRAFTS,
    JOB_ENRICH_SOURCE_UNITS,
    JOB_INGEST_SOURCE_INDEX,
    JOB_PROCESS_UPLOAD,
    JOB_PUBLISH_MEMORY,
    JOB_REBUILD_VECTORS,
    KNOWLEDGE_WAKE_CHANNEL,
    _JobStageError,
    _chunks_to_db_dicts,
    _ensure_utc,
    _safe_resolve_upload_path,
    _utc_now,
    default_claim_owner,
    next_daily_recovery_at,
)

if TYPE_CHECKING:
    from app.worker import KnowledgeWorkerRunner

logger = logging.getLogger("app.worker")


async def _delete_storage_files_for_sources(
    runner: KnowledgeWorkerRunner,
    storage_keys: Sequence[str],
) -> int:
    upload_root = Path(runner._cfg.UPLOAD_STORAGE_ROOT)
    deleted = 0
    for key in storage_keys:
        if not key or not str(key).strip():
            continue
        try:
            path = _safe_resolve_upload_path(upload_root, str(key))
        except (ValueError, FileNotFoundError):
            continue
        if path.is_file():
            with contextlib.suppress(OSError):
                await asyncio.to_thread(path.unlink)
                deleted += 1
    return deleted


async def _handle_cleanup_expired_drafts(
    runner: KnowledgeWorkerRunner,
    job: Mapping[str, Any],
    stage_ref: list[str],
) -> str:
    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="CLEANING_UP")
    now = runner._now_fn()
    expired = await runner._ingest_repo.expire_stale_drafts(now=now, limit=100)

    storage_keys: list[str] = []
    for draft in expired:
        for key in draft.get("storage_keys") or []:
            if key:
                storage_keys.append(str(key))
        for src in draft.get("sources") or []:
            if src.get("storage_key"):
                storage_keys.append(str(src["storage_key"]))

    # Also query upload_sources belonging to DISCARDED/FAILED drafts older than 7 days when PG pool is active
    if runner._pool is not None:
        cutoff = now - timedelta(days=7)
        async with runner._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT us.id, us.storage_key
                FROM upload_sources us
                JOIN ingest_drafts d ON d.id = us.ingest_id
                WHERE us.storage_key IS NOT NULL
                  AND us.deleted_at IS NULL
                  AND d.status IN ('DISCARDED', 'FAILED', 'AWAITING_REVIEW', 'QUEUED')
                  AND (
                      (d.expires_at IS NOT NULL AND d.expires_at <= $1)
                      OR d.updated_at <= $2
                  )
                LIMIT 200;
                """,
                now,
                cutoff,
            )
            source_ids = [r["id"] for r in rows]
            for r in rows:
                if r["storage_key"]:
                    storage_keys.append(str(r["storage_key"]))
            if source_ids:
                await conn.execute(
                    "UPDATE upload_sources SET deleted_at = $2 WHERE id = ANY($1::uuid[]);",
                    source_ids,
                    now,
                )

    deleted_files = await runner._delete_storage_files_for_sources(
        list(dict.fromkeys(storage_keys))
    )
    items_removed = deleted_files + len(expired)
    runner._metrics.record_cleanup_run(items_removed=items_removed)
    return "CLEANED_UP"
