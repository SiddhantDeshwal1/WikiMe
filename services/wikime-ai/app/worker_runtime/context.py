"""Shared worker constants, job-type identifiers, pure helpers, and stage error."""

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

logger = logging.getLogger("app.worker")

JOB_PROCESS_UPLOAD = "PROCESS_UPLOAD"
JOB_PUBLISH_MEMORY = "PUBLISH_MEMORY"
JOB_REBUILD_VECTORS = "REBUILD_VECTORS"
JOB_CLEANUP_EXPIRED_DRAFTS = "CLEANUP_EXPIRED_DRAFTS"
JOB_INGEST_SOURCE_INDEX = "INGEST_SOURCE_INDEX"
JOB_ENRICH_SOURCE_UNITS = "ENRICH_SOURCE_UNITS"
JOB_BACKFILL_GENERATION = "BACKFILL_GENERATION"

DEFAULT_HEARTBEAT_PATH = "/tmp/wikime-knowledge-worker.heartbeat"
DEFAULT_LEASE_SECONDS = 120
DEFAULT_POLL_SECONDS = 2.0
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 30.0
EMBED_BATCH_SIZE = 16
CHUNK_VECTOR_ROLE = "chunk"
KNOWLEDGE_WAKE_CHANNEL = "wikime:wake:knowledge"
DEFAULT_REDIS_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_REDIS_BACKOFF_MAX_SECONDS = 30.0
EXTRACTION_VERSION = "v1_049_1"
CHUNKING_VERSION = "v1_049_1"


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def next_daily_recovery_at(now: datetime, *, hour_utc: int = 3) -> datetime:
    """Return the next UTC daily recovery timestamp strictly after `now`."""
    utc_now = _ensure_utc(now)
    candidate = utc_now.replace(hour=hour_utc, minute=0, second=0, microsecond=0)
    if candidate <= utc_now:
        candidate += timedelta(days=1)
    return candidate


def default_claim_owner() -> str:
    """Build a unique identifier for this knowledge worker process instance."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _safe_resolve_upload_path(storage_root: Path, storage_key: str) -> Path:
    """Resolve an upload storage key strictly inside UPLOAD_STORAGE_ROOT."""
    if not storage_key or not storage_key.strip():
        raise FileNotFoundError("Upload source has empty storage_key.")
    root_resolved = storage_root.resolve()
    candidate = (root_resolved / storage_key.lstrip("/")).resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise ValueError(f"Unsafe upload storage_key outside root: {storage_key}")
    return candidate


def _chunks_to_db_dicts(
    chunks: Sequence[Any],
    *,
    upload_source_id: uuid.UUID | str | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for c in chunks:
        rows.append(
            {
                "chunk_index": c.chunk_index,
                "upload_source_id": upload_source_id,
                "source_filename": c.source_filename or None,
                "page_number": c.page_number,
                "section_heading": c.section_heading,
                "paragraph_start": c.paragraph_start,
                "paragraph_end": c.paragraph_end,
                "char_start": c.char_start,
                "char_end": c.char_end,
                "line_start": getattr(c, "line_start", None),
                "line_end": getattr(c, "line_end", None),
                "token_count": c.token_count,
                "chunk_text": c.text,
            }
        )
    return rows


class _JobStageError(Exception):
    """Internal wrapper carrying stage, code, and retryability for failed jobs."""

    def __init__(
        self,
        *,
        stage: str,
        code: str,
        message: str,
        retryable: bool,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.code = code
        self.message = message
        self.retryable = retryable
