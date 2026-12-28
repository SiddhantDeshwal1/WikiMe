"""REBUILD_VECTORS job handler."""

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


async def _handle_rebuild_vectors(
    runner: KnowledgeWorkerRunner,
    job: Mapping[str, Any],
    stage_ref: list[str],
) -> str:
    workspace_id = job["workspace_id"]
    user_id = job["user_id"]
    payload = job.get("payload") or {}
    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="RECONCILING")

    raw_item_ids = list(payload.get("item_ids") or [])
    if payload.get("item_id"):
        raw_item_ids.append(payload["item_id"])

    reconciled_count = 0
    if raw_item_ids:
        for item_id in raw_item_ids:
            detail = await runner._memory_repo.get_memory_detail(
                item_id=item_id,
                workspace_id=workspace_id,
                user_id=user_id,
            )
            if detail is None or detail.get("lifecycle_status") != "INDEXED" or not detail.get("current_version_id"):
                await runner._vector_store.delete_item_vectors(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_id=item_id,
                )
                reconciled_count += 1
            else:
                reconciled_count += await runner._vector_store.reconcile_item_vectors(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_id=item_id,
                    active_version_id=detail["current_version_id"],
                )
    else:
        items, _ = await runner._memory_repo.list_memories(
            workspace_id=workspace_id,
            user_id=user_id,
            limit=500,
            offset=0,
        )
        for item in items:
            if item.get("current_version_id"):
                reconciled_count += await runner._vector_store.reconcile_item_vectors(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_id=item["id"],
                    active_version_id=item["current_version_id"],
                )

    await runner._audit_repo.append_event(
        action="VECTORS_REBUILT",
        workspace_id=workspace_id,
        actor_id=user_id,
        resource_type="workspace",
        resource_id=str(workspace_id),
        payload={"reconciled_count": reconciled_count, "item_ids": [str(i) for i in raw_item_ids]},
        now=runner._now_fn(),
    )
    return "RECONCILED"
