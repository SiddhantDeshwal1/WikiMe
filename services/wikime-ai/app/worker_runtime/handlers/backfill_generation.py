"""BACKFILL_GENERATION job handler."""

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


async def _handle_backfill_generation(
    runner: KnowledgeWorkerRunner,
    job: Mapping[str, Any],
    stage_ref: list[str],
) -> str:
    """Single-item deterministic generation rebuild with 4-count PG + Qdrant parity."""
    workspace_id = job["workspace_id"]
    user_id = job["user_id"]
    payload = job.get("payload") or {}
    item_id = payload.get("item_id")
    if not item_id:
        raise _JobStageError(
            stage="BACKFILL",
            code="MISSING_ITEM_ID",
            message="BACKFILL_GENERATION job is missing payload.item_id.",
            retryable=False,
        )
    if runner._evidence_repo is None or runner._sections_repo is None or runner._units_repo is None:
        raise _JobStageError(
            stage="BACKFILL",
            code="REPOS_NOT_CONFIGURED",
            message="Three-layer repositories are not configured on worker.",
            retryable=False,
        )

    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="BACKFILL")
    detail = await runner._memory_repo.get_memory_detail(
        item_id=item_id,
        workspace_id=workspace_id,
        user_id=user_id,
    )
    if (
        detail is None
        or detail.get("lifecycle_status") != "INDEXED"
        or not detail.get("current_version_id")
    ):
        return "SKIPPED"

    item_version_id = detail["current_version_id"]
    version_data = detail.get("version") or {}
    title = str(detail.get("title") or version_data.get("title") or "Untitled").strip()
    source_kind_raw = str(detail.get("source_kind") or "pasted_text")
    source_kind_db = "file" if source_kind_raw == "file" else "pasted_text"
    now = runner._now_fn()

    # Reuse existing immutable source revision when linked, else create backfill revision
    source_rev: dict[str, Any] | None = None
    if runner._pool is not None:
        async with runner._pool.acquire() as conn:
            rev_row = await conn.fetchrow(
                """
                SELECT ksr.*
                FROM memory_version_sources mvs
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = mvs.source_revision_id
                 AND ksr.workspace_id = mvs.workspace_id
                 AND ksr.user_id = mvs.user_id
                WHERE mvs.item_version_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3
                  AND ksr.deleted_at IS NULL
                ORDER BY mvs.created_at DESC
                LIMIT 1;
                """,
                uuid.UUID(str(item_version_id)),
                uuid.UUID(str(workspace_id)),
                uuid.UUID(str(user_id)),
            )
            if rev_row is not None:
                source_rev = dict(rev_row)

    if source_rev is None:
        extracted_text = str(version_data.get("extracted_text") or "")
        if not extracted_text.strip():
            return "SKIPPED"
        exact_sha = compute_exact_source_sha256(extracted_text)
        source_rev = await runner._evidence_repo.create_backfill_source_revision(
            workspace_id=workspace_id,
            user_id=user_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_kind=source_kind_db,
            exact_text=extracted_text,
            exact_sha256=exact_sha,
            provenance_quality="reconstructed",
            ingested_at=now,
        )

    source_text = str(source_rev["exact_text"])
    exact_sha256 = str(source_rev["exact_sha256"])
    if not source_text.strip():
        return "SKIPPED"

    target_store = await runner._resolve_target_vector_store(
        payload.get("target_collection")
    )
    generation_label = payload.get("generation_label")
    build_result = build_sections_and_structural_units(
        source_text,
        document_title=title,
    )
    suggested_tags = extract_deterministic_tags(
        [s.get("heading_path") or [] for s in build_result.sections]
    )

    try:
        res = await runner._stage_and_publish_three_layer_build(
            workspace_id=workspace_id,
            user_id=user_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_rev["id"],
            title=title,
            build_result=build_result,
            exact_sha256=exact_sha256,
            target_store=target_store,
            generation_label=str(generation_label) if generation_label is not None else None,
            suggested_tags=suggested_tags,
            now=now,
        )
    except ParityCheckError as exc:
        raise _JobStageError(
            stage="PARITY_CHECK",
            code="PARITY_CHECK_FAILED",
            message=exc.message,
            retryable=False,
        ) from exc

    if payload.get("enrich") is True:
        enrich_outcome = await runner._enrich_build_sections(
            workspace_id=workspace_id,
            user_id=user_id,
            build_id=res["build_id"],
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_rev["id"],
            sections=res["sections"],
            source_revision=source_rev,
        )
        if not enrich_outcome["ok"]:
            raise _JobStageError(
                stage="ENRICHING",
                code="ENRICHMENT_LLM_OUTAGE",
                message=str(enrich_outcome["error"]),
                retryable=True,
            )

    return "BACKFILLED"
