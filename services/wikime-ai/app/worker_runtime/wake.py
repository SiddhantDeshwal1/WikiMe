"""Wakeup scheduling query and stdlib RESP2 Redis pub/sub listener."""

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

logger = logging.getLogger("app.worker")


async def get_next_wakeup_at(
    pool: asyncpg.Pool | None,
    *,
    job_repo: Any | None = None,
) -> datetime | None:
    """Inspect knowledge_jobs for earliest retry (`next_attempt_at`) or lease (`lease_expires_at`)."""
    if job_repo is not None and hasattr(job_repo, "get_next_wakeup_at"):
        val = await job_repo.get_next_wakeup_at()
        return _ensure_utc(val) if val is not None else None

    if pool is not None:
        async with pool.acquire() as conn:
            val = await conn.fetchval(
                """
                SELECT LEAST(
                    (
                        SELECT MIN(next_attempt_at)
                        FROM knowledge_jobs
                        WHERE status IN ('queued', 'failed')
                          AND attempt_count < max_attempts
                          AND (status = 'queued' OR retryable = TRUE)
                    ),
                    (
                        SELECT MIN(lease_expires_at)
                        FROM knowledge_jobs
                        WHERE status = 'running'
                          AND lease_expires_at IS NOT NULL
                    )
                );
                """
            )
            return _ensure_utc(val) if val is not None else None

    if job_repo is not None and hasattr(job_repo, "jobs"):
        candidates: list[datetime] = []
        for job in job_repo.jobs.values():
            status_val = job.get("status")
            if (
                status_val in {"queued", "failed"}
                and int(job.get("attempt_count", 0)) < int(job.get("max_attempts", 5))
                and (status_val == "queued" or bool(job.get("retryable", True)))
                and job.get("next_attempt_at") is not None
            ):
                candidates.append(_ensure_utc(job["next_attempt_at"]))
            elif status_val == "running" and job.get("lease_expires_at") is not None:
                candidates.append(_ensure_utc(job["lease_expires_at"]))
        return min(candidates) if candidates else None

    return None


def _encode_resp_command(*parts: str | bytes) -> bytes:
    chunks = [f"*{len(parts)}\r\n".encode("ascii")]
    for part in parts:
        raw = part if isinstance(part, bytes) else str(part).encode("utf-8")
        chunks.append(f"${len(raw)}\r\n".encode("ascii"))
        chunks.append(raw + b"\r\n")
    return b"".join(chunks)


async def _read_resp_frame(reader: asyncio.StreamReader) -> Any:
    line = await reader.readline()
    if not line:
        raise ConnectionError("Redis connection closed.")
    prefix = line[:1]
    body = line[1:].rstrip(b"\r\n")
    if prefix == b"+":
        return body.decode("utf-8", errors="replace")
    if prefix == b"-":
        raise ConnectionError(f"Redis protocol error: {body.decode('utf-8', errors='replace')}")
    if prefix == b":":
        return int(body)
    if prefix == b"$":
        length = int(body)
        if length == -1:
            return None
        data = await reader.readexactly(length)
        await reader.readexactly(2)
        return data
    if prefix == b"*":
        count = int(body)
        if count == -1:
            return None
        return [await _read_resp_frame(reader) for _ in range(count)]
    raise ConnectionError(f"Unexpected Redis RESP prefix: {prefix!r}")


async def _stdlib_subscribe_and_listen(
    *,
    redis_url: str,
    channel: str,
    stop_event: asyncio.Event,
    on_subscribed: Callable[[], None],
    on_message: Callable[[], None],
) -> None:
    """Minimal stdlib RESP2 pub/sub subscriber used when `redis.asyncio` is unavailable."""
    parsed = urlsplit(redis_url)
    scheme = parsed.scheme.lower()
    if scheme not in {"redis", "rediss"}:
        raise ValueError(f"Unsupported Redis URL scheme: {parsed.scheme!r}")

    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    use_ssl = scheme == "rediss"
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    db_path = parsed.path.lstrip("/")
    db_index = int(db_path) if db_path else 0

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=use_ssl),
        timeout=5.0,
    )
    try:
        if password is not None:
            if username:
                writer.write(_encode_resp_command("AUTH", username, password))
            else:
                writer.write(_encode_resp_command("AUTH", password))
            await writer.drain()
            await asyncio.wait_for(_read_resp_frame(reader), timeout=5.0)

        if db_index != 0:
            writer.write(_encode_resp_command("SELECT", str(db_index)))
            await writer.drain()
            await asyncio.wait_for(_read_resp_frame(reader), timeout=5.0)

        writer.write(_encode_resp_command("SUBSCRIBE", channel))
        await writer.drain()
        ack = await asyncio.wait_for(_read_resp_frame(reader), timeout=5.0)
        if not isinstance(ack, list):
            raise ConnectionError("Invalid Redis SUBSCRIBE acknowledgement.")
        on_subscribed()

        while not stop_event.is_set():
            try:
                frame = await asyncio.wait_for(_read_resp_frame(reader), timeout=1.0)
            except TimeoutError:
                continue
            if (
                isinstance(frame, list)
                and len(frame) >= 3
                and frame[0] in (b"message", "message")
            ):
                on_message()
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
