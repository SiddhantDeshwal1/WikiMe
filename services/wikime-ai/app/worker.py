"""Standalone durable PostgreSQL knowledge job worker (`python -m app.worker`)."""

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
from typing import Any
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

logger = logging.getLogger(__name__)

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


class KnowledgeWorkerRunner:
    """Durable PG job worker for legacy and V1_053 three-layer knowledge jobs."""

    def __init__(
        self,
        *,
        cfg: Settings,
        pool: asyncpg.Pool | None,
        vector_store: VectorIndex,
        model_provider: ModelProvider,
        extraction_runner: ExtractionRunner | None = None,
        job_repo: Any | None = None,
        ingest_repo: Any | None = None,
        memory_repo: Any | None = None,
        conflict_repo: Any | None = None,
        audit_repo: Any | None = None,
        evidence_repo: Any | None = None,
        sections_repo: Any | None = None,
        units_repo: Any | None = None,
        claim_owner: str | None = None,
        heartbeat_path: Path | str = DEFAULT_HEARTBEAT_PATH,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        idle_poll_seconds: float | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        now_fn: Callable[[], datetime] = _utc_now,
        metrics: WorkerReliabilityMetrics | None = None,
        lane_limiter: ProviderLaneLimiter | None = None,
        job_deadline_seconds: float | None = None,
        max_active_worker_tasks: int | None = None,
        redis_client: Any | None = None,
        wake_channel: str = KNOWLEDGE_WAKE_CHANNEL,
        redis_backoff_base_seconds: float = DEFAULT_REDIS_BACKOFF_BASE_SECONDS,
        redis_backoff_max_seconds: float = DEFAULT_REDIS_BACKOFF_MAX_SECONDS,
    ) -> None:
        self._cfg = cfg
        self._pool = pool
        self._vector_store = vector_store
        self._provider = model_provider
        self._extraction_runner = extraction_runner or SubprocessExtractionRunner(
            timeout_seconds=cfg.EXTRACTION_TIMEOUT_SECONDS,
            memory_limit_bytes=cfg.EXTRACTION_MEMORY_LIMIT_BYTES,
        )
        self._job_repo = job_repo or JobRepository(pool)
        self._ingest_repo = ingest_repo or IngestRepository(pool)
        self._memory_repo = memory_repo or MemoryRepository(pool)
        self._evidence_repo = (
            evidence_repo
            if evidence_repo is not None
            else (KnowledgeEvidenceRepository(pool) if pool is not None else None)
        )
        self._sections_repo = (
            sections_repo
            if sections_repo is not None
            else (KnowledgeSectionsRepository(pool) if pool is not None else None)
        )
        self._units_repo = (
            units_repo
            if units_repo is not None
            else (KnowledgeUnitsRepository(pool) if pool is not None else None)
        )
        self._conflict_repo = conflict_repo or ConflictRepository(pool)
        self._audit_repo = audit_repo or AuditRepository(pool)

        self._claim_owner = claim_owner or default_claim_owner()
        self._heartbeat_path = Path(heartbeat_path)
        self._poll_seconds = max(0.05, float(poll_seconds))
        self._idle_poll_seconds = (
            self._poll_seconds
            if idle_poll_seconds is None
            else max(self._poll_seconds, float(idle_poll_seconds))
        )
        self._idle_streak = 0
        self._lease_seconds = max(5, int(lease_seconds))
        self._heartbeat_interval_seconds = max(0.5, float(heartbeat_interval_seconds))
        self._now_fn = now_fn
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._redis_client = redis_client
        self._wake_channel = wake_channel
        self._redis_backoff_base_seconds = max(0.01, float(redis_backoff_base_seconds))
        self._redis_backoff_max_seconds = max(
            self._redis_backoff_base_seconds,
            float(redis_backoff_max_seconds),
        )
        self._redis_reconnect_attempts = 0
        self._daily_recovery_hour_utc = int(
            getattr(cfg, "KNOWLEDGE_DAILY_RECOVERY_HOUR_UTC", 3)
        )
        self._last_daily_recovery_at: datetime | None = None
        self._metrics = metrics or WorkerReliabilityMetrics()
        self._job_deadline_seconds = max(
            0.001,
            float(
                job_deadline_seconds
                if job_deadline_seconds is not None
                else cfg.WORKER_JOB_DEADLINE_SECONDS
            ),
        )
        resolved_max_tasks = max(
            1,
            int(
                max_active_worker_tasks
                if max_active_worker_tasks is not None
                else cfg.MAX_ACTIVE_WORKER_TASKS
            ),
        )
        client = getattr(model_provider, "client", None)
        if lane_limiter is not None:
            self._lane_limiter = lane_limiter
        elif isinstance(client, NvidiaHttpClient):
            client.lane_limiter.configure_worker_limits(
                worker_max_concurrent=cfg.WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS,
                max_active_worker_tasks=resolved_max_tasks,
            )
            self._lane_limiter = client.lane_limiter
        else:
            self._lane_limiter = ProviderLaneLimiter.from_settings(
                cfg,
                max_active_worker_tasks=resolved_max_tasks,
            )
        self._job_stage_started_mono: dict[str, float] = {}
        self._job_stage_durations_ms: dict[str, dict[str, float]] = {}

        self._chunker = TokenAwareChunker(target_tokens=400, overlap_tokens=50)
        self._summarizer = MapReduceSummarizer(
            model_provider,
            model=cfg.STRUCTURE_MODEL,
        )
        self._conflict_evaluator = ConflictEvaluator(
            model_provider=model_provider,
            vector_index=vector_store,
            memory_reader=self._memory_repo,
            conflict_model=cfg.CONFLICT_MODEL,
            embedding_model=cfg.EMBEDDING_MODEL,
        )

    @property
    def claim_owner(self) -> str:
        return self._claim_owner

    @property
    def metrics(self) -> WorkerReliabilityMetrics:
        return self._metrics

    @property
    def lane_limiter(self) -> ProviderLaneLimiter:
        return self._lane_limiter

    @property
    def redis_reconnect_attempts(self) -> int:
        return self._redis_reconnect_attempts

    def request_stop(self) -> None:
        """Signal the worker loop to exit cleanly after the current job."""
        self._stop_event.set()
        self._wake_event.set()

    def touch_heartbeat(self) -> None:
        """Update worker heartbeat file timestamp for container health checks."""
        try:
            self._heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
            self._heartbeat_path.write_text(
                self._now_fn().astimezone(UTC).isoformat(),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("Failed to touch heartbeat file: %s", exc)

    @contextlib.asynccontextmanager
    async def _transaction(self) -> AsyncIterator[asyncpg.Connection | None]:
        """Acquire a PG transaction + workspace lock when a pool is configured, else yield None."""
        if self._pool is None:
            yield None
            return
        async with self._pool.acquire() as conn, conn.transaction():
            yield conn

    async def _embed_batched(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            batch = list(texts[start : start + EMBED_BATCH_SIZE])
            batch_vecs = await self._provider.embed_texts(
                batch,
                input_type="passage",
                model=self._cfg.EMBEDDING_MODEL,
            )
            vectors.extend(batch_vecs)
        return vectors

    async def _heartbeat_loop(
        self,
        *,
        job_id: uuid.UUID | str,
        stage_ref: list[str],
    ) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(self._heartbeat_interval_seconds)
            self.touch_heartbeat()
            with contextlib.suppress(Exception):
                await self._job_repo.heartbeat_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    lease_seconds=self._lease_seconds,
                    stage=stage_ref[0],
                    now=self._now_fn(),
                )

    async def _update_stage(
        self,
        *,
        job_id: uuid.UUID | str,
        stage_ref: list[str],
        stage: str,
    ) -> None:
        job_key = str(job_id)
        prev_stage = stage_ref[0]
        now_mono = time.monotonic()
        prev_started = self._job_stage_started_mono.get(job_key)
        if prev_started is not None and prev_stage != stage:
            elapsed_ms = max(0.0, (now_mono - prev_started) * 1000.0)
            self._metrics.observe_stage_latency(prev_stage, elapsed_ms)
            durations = self._job_stage_durations_ms.setdefault(job_key, {})
            durations[prev_stage] = round(durations.get(prev_stage, 0.0) + elapsed_ms, 3)
        self._job_stage_started_mono[job_key] = now_mono
        stage_ref[0] = stage
        self.touch_heartbeat()
        await self._job_repo.heartbeat_job(
            job_id=job_id,
            worker_id=self._claim_owner,
            lease_seconds=self._lease_seconds,
            stage=stage,
            now=self._now_fn(),
        )

    async def _handle_process_upload(
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        ingest_id = job.get("ingest_id")
        workspace_id = job["workspace_id"]
        user_id = job["user_id"]
        if ingest_id is None:
            raise _JobStageError(
                stage="EXTRACTING",
                code="MISSING_INGEST_ID",
                message="PROCESS_UPLOAD job is missing ingest_id.",
                retryable=False,
            )

        draft = await self._ingest_repo.get_draft(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        if draft is None or draft["status"] in {"DISCARDED", "INDEXED"}:
            return "SKIPPED"

        if draft["status"] == "AWAITING_REVIEW":
            return "AWAITING_REVIEW"

        # 1. EXTRACTING stage
        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="EXTRACTING")
        if draft["status"] == "QUEUED":
            draft = await self._ingest_repo.transition_status(
                ingest_id=ingest_id,
                to_status="EXTRACTING",
                now=self._now_fn(),
            )
            draft["sources"] = (
                await self._ingest_repo.get_draft(
                    ingest_id=ingest_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                )
            )["sources"]

        upload_root = Path(self._cfg.UPLOAD_STORAGE_ROOT)
        extraction_results: list[ExtractionResult] = []
        text_parts: list[str] = []
        all_blocks = []

        raw_text = (draft.get("raw_text_input") or "").strip()
        if raw_text:
            text_parts.append(raw_text)
            blocks, _, _, assembled = parse_structured_paragraphs(
                raw_text,
                preserve_lossless=True,
            )
            all_blocks.extend(blocks)
            extraction_results.append(
                ExtractionResult(
                    detected_mime="text/plain",
                    text=assembled,
                    blocks=blocks,
                    page_count=None,
                    char_count=len(assembled),
                    metadata={"source_kind": "pasted_text"},
                )
            )

        t_extract_start = time.perf_counter()
        sources = draft.get("sources") or []
        for src in sources:
            if src.get("source_kind") != "file":
                continue
            src_id = src["id"]
            filename = src.get("original_filename") or ""
            declared_mime = src.get("declared_mime")
            storage_key = src.get("storage_key") or ""
            try:
                file_path = _safe_resolve_upload_path(upload_root, storage_key)
                file_bytes = await asyncio.to_thread(file_path.read_bytes)
                result = await asyncio.to_thread(
                    self._extraction_runner.extract_bytes,
                    file_bytes,
                    filename=filename,
                    declared_mime=declared_mime,
                    max_chars=self._cfg.MAX_EXTRACTED_CHARS,
                    max_pdf_pages=self._cfg.MAX_PDF_PAGES,
                )
            except ExtractionError as exc:
                await self._ingest_repo.update_upload_source_extraction(
                    source_id=src_id,
                    extraction_status="FAILED",
                    error_code=exc.code,
                    error_message=exc.message,
                )
                await self._ingest_repo.mark_failed(
                    ingest_id=ingest_id,
                    failure_stage="EXTRACTING",
                    failure_code=exc.code,
                    failure_message=exc.message,
                    retryable=bool(exc.retryable),
                    now=self._now_fn(),
                )
                raise _JobStageError(
                    stage="EXTRACTING",
                    code=exc.code,
                    message=exc.message,
                    retryable=bool(exc.retryable),
                ) from exc
            except (FileNotFoundError, OSError, ValueError) as exc:
                msg = f"Failed reading upload file ({exc.__class__.__name__})."
                await self._ingest_repo.update_upload_source_extraction(
                    source_id=src_id,
                    extraction_status="FAILED",
                    error_code="UPLOAD_FILE_MISSING",
                    error_message=msg,
                )
                await self._ingest_repo.mark_failed(
                    ingest_id=ingest_id,
                    failure_stage="EXTRACTING",
                    failure_code="UPLOAD_FILE_MISSING",
                    failure_message=msg,
                    retryable=False,
                    now=self._now_fn(),
                )
                raise _JobStageError(
                    stage="EXTRACTING",
                    code="UPLOAD_FILE_MISSING",
                    message=msg,
                    retryable=False,
                ) from exc

            preserve_ws = bool(
                result.metadata.get("preserve_whitespace") or result.metadata.get("is_code")
            )
            exact_sha256 = compute_exact_source_sha256(result.text)
            cached_text_chunks = self._chunker.chunk_extraction(
                result,
                source_filename=filename,
            )
            cached_chunks_payload = [
                chunk.model_dump(mode="json") for chunk in cached_text_chunks
            ]
            await self._ingest_repo.update_upload_source_extraction(
                source_id=src_id,
                extraction_status="EXTRACTED",
                page_count=result.page_count,
                char_count=result.char_count,
                metadata={
                    **result.metadata,
                    "extracted_text": result.text,
                    "exact_source_sha256": exact_sha256,
                    "cached_chunks": cached_chunks_payload,
                    "extraction_version": EXTRACTION_VERSION,
                    "chunking_version": CHUNKING_VERSION,
                },
            )
            extraction_results.append(result)
            if result.text.strip():
                text_parts.append(result.text if preserve_ws else result.text.strip())
            all_blocks.extend(result.blocks)

        extraction_ms = round(max(0.0, (time.perf_counter() - t_extract_start) * 1000.0), 3)

        try:
            enforce_submission_char_limit(
                extraction_results,
                max_total_chars=self._cfg.MAX_EXTRACTED_CHARS,
            )
        except ExtractionError as exc:
            await self._ingest_repo.mark_failed(
                ingest_id=ingest_id,
                failure_stage="EXTRACTING",
                failure_code=exc.code,
                failure_message=exc.message,
                retryable=False,
                now=self._now_fn(),
            )
            raise _JobStageError(
                stage="EXTRACTING",
                code=exc.code,
                message=exc.message,
                retryable=False,
            ) from exc

        any_preserve_ws = any(
            bool(r.metadata.get("preserve_whitespace") or r.metadata.get("is_code"))
            for r in extraction_results
        )
        combined_raw = "\n\n".join(p for p in text_parts if p)
        combined_text = combined_raw if any_preserve_ws else combined_raw.strip()
        if not combined_text.strip():
            await self._ingest_repo.mark_failed(
                ingest_id=ingest_id,
                failure_stage="EXTRACTING",
                failure_code="EMPTY_CONTENT",
                failure_message="No extractable text found in submission.",
                retryable=False,
                now=self._now_fn(),
            )
            raise _JobStageError(
                stage="EXTRACTING",
                code="EMPTY_CONTENT",
                message="No extractable text found in submission.",
                retryable=False,
            )

        # 2. ANALYZING stage
        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="ANALYZING")
        if draft["status"] == "EXTRACTING":
            await self._ingest_repo.transition_status(
                ingest_id=ingest_id,
                to_status="ANALYZING",
                now=self._now_fn(),
            )

        first_filename = next(
            (s.get("original_filename") or "" for s in sources if s.get("original_filename")),
            "",
        )

        try:
            t_sum_start = time.perf_counter()
            content_hash = compute_normalized_content_hash(combined_text)
            if self._cfg.KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED:
                first_ext = Path(first_filename).suffix.lstrip(".") if first_filename else None
                parsed_doc = parse_lossless_blocks(
                    combined_text,
                    document_title=first_filename or None,
                    file_extension=first_ext,
                )
                det_summary = build_deterministic_review_summary(
                    combined_text,
                    filename=first_filename,
                    file_extension=first_ext,
                    parsed_doc=parsed_doc,
                )
                structured = det_summary
                summarization_ms = round(max(0.0, (time.perf_counter() - t_sum_start) * 1000.0), 3)

                t_conf_start = time.perf_counter()
                exact_matches: list[dict[str, Any]] = []
                if hasattr(self._memory_repo, "find_items_by_content_hash"):
                    exact_matches = await self._memory_repo.find_items_by_content_hash(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        normalized_content_hash=content_hash,
                    )
                excluded = {str(draft["item_id"])} if draft.get("item_id") else set()
                exact_matches = [m for m in exact_matches if str(m.get("id")) not in excluded]
                overlap_dict = build_deterministic_overlap_result(
                    exact_matches=exact_matches,
                )
                conflict_eval_warnings = overlap_dict["warnings"]
                conflict_eval_conflicts = overlap_dict["conflicts"]
                conflict_eval_ms = round(max(0.0, (time.perf_counter() - t_conf_start) * 1000.0), 3)
            else:
                structured = await self._summarizer.summarize_blocks(
                    all_blocks,
                    full_text=combined_text,
                    filename=first_filename,
                )
                summarization_ms = round(max(0.0, (time.perf_counter() - t_sum_start) * 1000.0), 3)
                t_conf_start = time.perf_counter()
                conflict_eval = await self._conflict_evaluator.evaluate_candidate(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    title=structured.title,
                    summary=structured.summary,
                    claims=structured.claims,
                    normalized_content_hash=content_hash,
                    exclude_item_ids=[draft["item_id"]] if draft.get("item_id") else (),
                )
                conflict_eval_warnings = conflict_eval.warnings
                conflict_eval_conflicts = conflict_eval.conflicts
                conflict_eval_ms = round(max(0.0, (time.perf_counter() - t_conf_start) * 1000.0), 3)
        except Exception as exc:
            retryable = bool(getattr(exc, "retryable", True))
            code = getattr(exc, "code", exc.__class__.__name__.upper())
            message = str(exc) or f"Analysis failed ({exc.__class__.__name__})."
            await self._ingest_repo.mark_failed(
                ingest_id=ingest_id,
                failure_stage="ANALYZING",
                failure_code=code,
                failure_message=message[:1000],
                retryable=retryable,
                now=self._now_fn(),
            )
            raise _JobStageError(
                stage="ANALYZING",
                code=code,
                message=message[:1000],
                retryable=retryable,
            ) from exc

        for conflict in conflict_eval_conflicts:
            await self._conflict_repo.create_conflict(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
                existing_item_id=conflict["existing_item_id"],
                existing_version_id=conflict.get("existing_version_id"),
                review_revision=draft["review_revision"],
                conflict_scope="upload_review",
                match_kind=conflict["match_kind"],
                similarity_score=conflict["similarity_score"],
                requires_resolution=bool(conflict.get("requires_resolution", True)),
                claim_comparison=conflict.get("claim_comparison") or {},
                now=self._now_fn(),
            )

        await self._ingest_repo.save_analysis_result(
            ingest_id=ingest_id,
            proposed_title=structured.title,
            proposed_summary=structured.summary,
            proposed_topics=structured.topics,
            proposed_entities=structured.entities,
            proposed_claims=structured.claims,
            warnings=conflict_eval_warnings,
            now=self._now_fn(),
        )
        logger.info(
            "worker.process_upload.stages ingest_id=%s extraction_ms=%.3f summarization_ms=%.3f conflict_eval_ms=%.3f source_count=%d",
            ingest_id,
            extraction_ms,
            summarization_ms,
            conflict_eval_ms,
            len(sources),
        )
        return "AWAITING_REVIEW"

    async def _reconstruct_draft_content(
        self,
        draft: Mapping[str, Any],
    ) -> tuple[str, list[Any], str | None, uuid.UUID | None]:
        """Gather authoritative text chunks and metadata for PUBLISH_MEMORY."""
        upload_root = Path(self._cfg.UPLOAD_STORAGE_ROOT)
        sources = draft.get("sources") or []
        text_parts: list[str] = []
        chunks: list[Any] = []
        primary_source_id: uuid.UUID | None = None
        source_kind = "pasted_text"
        any_preserve_ws = False

        raw_text = (draft.get("raw_text_input") or "").strip()
        if raw_text:
            text_parts.append(raw_text)
            chunks.extend(self._chunker.chunk_text(raw_text))

        for src in sources:
            if src.get("source_kind") != "file":
                continue
            source_kind = "file"
            if primary_source_id is None:
                primary_source_id = src["id"]
            filename = src.get("original_filename") or ""
            meta = src.get("extraction_metadata") or {}
            preserve_ws = bool(meta.get("preserve_whitespace") or meta.get("is_code"))
            raw_extracted_text = meta.get("extracted_text")
            extracted_text = (
                raw_extracted_text
                if (isinstance(raw_extracted_text, str) and preserve_ws)
                else (raw_extracted_text or "").strip()
            )

            if extracted_text and extracted_text.strip():
                if preserve_ws:
                    any_preserve_ws = True
                text_parts.append(extracted_text)
                file_chunks: list[TextChunk] | None = None
                cached_raw = meta.get("cached_chunks")
                stored_sha = meta.get("exact_source_sha256")
                stored_ext_ver = meta.get("extraction_version")
                stored_chk_ver = meta.get("chunking_version")
                if (
                    isinstance(raw_extracted_text, str)
                    and isinstance(cached_raw, list)
                    and stored_ext_ver == EXTRACTION_VERSION
                    and stored_chk_ver == CHUNKING_VERSION
                    and stored_sha == compute_exact_source_sha256(raw_extracted_text)
                ):
                    try:
                        file_chunks = [TextChunk.model_validate(item) for item in cached_raw]
                    except Exception:
                        file_chunks = None
                if file_chunks is None:
                    if preserve_ws:
                        file_chunks = self._chunker.chunk_code_blocks(
                            build_code_blocks(extracted_text),
                            source_filename=filename,
                        )
                    else:
                        file_chunks = self._chunker.chunk_text(
                            extracted_text,
                            source_filename=filename,
                        )
            else:
                storage_key = src.get("storage_key") or ""
                file_path = _safe_resolve_upload_path(upload_root, storage_key)
                file_bytes = await asyncio.to_thread(file_path.read_bytes)
                extracted = await asyncio.to_thread(
                    self._extraction_runner.extract_bytes,
                    file_bytes,
                    filename=filename,
                    declared_mime=src.get("declared_mime"),
                    max_chars=self._cfg.MAX_EXTRACTED_CHARS,
                    max_pdf_pages=self._cfg.MAX_PDF_PAGES,
                )
                ext_preserve_ws = bool(
                    extracted.metadata.get("preserve_whitespace")
                    or extracted.metadata.get("is_code")
                )
                if ext_preserve_ws:
                    any_preserve_ws = True
                text_parts.append(
                    extracted.text if ext_preserve_ws else extracted.text.strip()
                )
                file_chunks = self._chunker.chunk_extraction(extracted, source_filename=filename)

            # Re-index sequentially across multi-file submissions
            base_idx = len(chunks)
            for offset, chunk in enumerate(file_chunks):
                chunks.append(chunk.model_copy(update={"chunk_index": base_idx + offset}))

        combined_raw = "\n\n".join(p for p in text_parts if p)
        combined_text = combined_raw if any_preserve_ws else combined_raw.strip()
        if not combined_text.strip():
            summary_fallback = (draft.get("proposed_summary") or "").strip()
            combined_text = summary_fallback
            if combined_text:
                chunks = self._chunker.chunk_text(combined_text)

        return combined_text, chunks, source_kind, primary_source_id

    async def _handle_publish_memory(
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        ingest_id = job.get("ingest_id")
        workspace_id = job["workspace_id"]
        user_id = job["user_id"]
        if ingest_id is None:
            raise _JobStageError(
                stage="PUBLISH_PREP",
                code="MISSING_INGEST_ID",
                message="PUBLISH_MEMORY job is missing ingest_id.",
                retryable=False,
            )

        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="PUBLISH_PREP")

        draft = await self._ingest_repo.get_draft(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        if draft is None:
            raise _JobStageError(
                stage="PUBLISH_PREP",
                code="DRAFT_NOT_FOUND",
                message=f"Ingest draft {ingest_id} not found.",
                retryable=False,
            )
        if draft["status"] == "INDEXED":
            return "INDEXED"
        if draft["status"] == "DISCARDED":
            return "SKIPPED"
        if draft["status"] != "INDEXING":
            raise _JobStageError(
                stage="PUBLISH_PREP",
                code="INVALID_DRAFT_STATUS",
                message=f"Expected INDEXING draft, found {draft['status']}.",
                retryable=False,
            )
        if int(job.get("target_revision", 1)) != int(draft["review_revision"]):
            raise _JobStageError(
                stage="PUBLISH_PREP",
                code="REVISION_MISMATCH",
                message=(
                    f"Job target_revision {job.get('target_revision')} != "
                    f"draft review_revision {draft['review_revision']}."
                ),
                retryable=False,
            )

        title = (draft.get("proposed_title") or "Untitled Memory").strip()
        summary = (draft.get("proposed_summary") or "").strip()
        topics = list(draft.get("proposed_topics") or [])
        entities = list(draft.get("proposed_entities") or [])
        claims = list(draft.get("proposed_claims") or [])

        combined_text, chunks, source_kind, primary_source_id = (
            await self._reconstruct_draft_content(draft)
        )
        content_hash = compute_normalized_content_hash(combined_text)
        exact_source_sha256 = compute_exact_source_sha256(combined_text)

        # Generate embeddings outside PG transaction lock
        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="EMBEDDING")
        summary_text = f"{title}\n\n{summary}".strip() if summary else title
        texts_to_embed = [summary_text, *(c.text for c in chunks)]
        t_embed_start = time.perf_counter()
        try:
            embeddings = await self._embed_batched(texts_to_embed)
        except NvidiaProviderError as exc:
            raise _JobStageError(
                stage="EMBEDDING",
                code=exc.code,
                message=exc.message,
                retryable=bool(exc.retryable),
            ) from exc
        embedding_ms = round(max(0.0, (time.perf_counter() - t_embed_start) * 1000.0), 3)

        summary_vector = embeddings[0]
        chunk_vectors = embeddings[1:]

        resolved_replacements = await self._conflict_repo.get_resolved_actions_for_ingest(
            ingest_id=ingest_id,
            review_revision=draft["review_revision"],
            actions=["REPLACE_EXISTING"],
        )
        replace_item_ids = [
            c["existing_item_id"]
            for c in resolved_replacements
            if c.get("existing_item_id") is not None
        ]
        payload = job.get("payload") or {}
        target_item_id = payload.get("target_item_id") or draft.get("item_id")
        if target_item_id is None and replace_item_ids:
            target_item_id = replace_item_ids[0]
            extra_superseded_ids = replace_item_ids[1:]
        else:
            extra_superseded_ids = [
                iid for iid in replace_item_ids if str(iid) != str(target_item_id)
            ]

        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="PUBLISHING")
        now = self._now_fn()
        published_item_id: Any = None
        published_version_id: Any = None
        previous_version_id: Any = None
        t_vec_pub_start = time.perf_counter()

        async with self._transaction() as conn:
            if conn is not None:
                await acquire_workspace_lock(conn, workspace_id, user_id)

            published = await self._memory_repo.publish_item_version(
                workspace_id=workspace_id,
                user_id=user_id,
                org_id=payload.get("org_id"),
                title=title,
                summary=summary,
                extracted_text=combined_text,
                source_kind=source_kind or "file",
                normalized_content_hash=content_hash,
                topics=topics,
                entities=entities,
                claims=claims,
                model_metadata={
                    "structure_model": self._cfg.STRUCTURE_MODEL,
                    "embedding_model": self._cfg.EMBEDDING_MODEL,
                    "embedding_dimension": self._cfg.EMBEDDING_DIMENSION,
                    "exact_source_sha256": exact_source_sha256,
                },
                chunks=_chunks_to_db_dicts(chunks, upload_source_id=primary_source_id),
                target_item_id=target_item_id,
                now=now,
                conn=conn,
            )
            published_item_id = published["item"]["id"]
            published_version_id = published["version"]["id"]
            previous_version_id = published.get("previous_version_id")
            inserted_chunks = published.get("chunks") or []

            # Build deterministic UUIDv5 Qdrant points (summary + chunk points)
            summary_point = VectorPoint(
                item_id=published_item_id,
                item_version_id=published_version_id,
                workspace_id=workspace_id,
                user_id=user_id,
                vector_role="summary",
                vector=summary_vector,
                status="INDEXED",
                point_id=make_point_id(published_version_id, "summary"),
                payload={"title": title, "summary": summary},
            )
            vector_points: list[VectorPoint] = [summary_point]
            chunk_point_updates: list[tuple[Any, uuid.UUID]] = []

            for idx, (chunk_row, vec) in enumerate(zip(inserted_chunks, chunk_vectors)):
                c_index = int(chunk_row.get("chunk_index", idx))
                pid = make_point_id(published_version_id, "chunk", c_index)
                chunk_point_updates.append((chunk_row["id"], pid))
                vector_points.append(
                    VectorPoint(
                        item_id=published_item_id,
                        item_version_id=published_version_id,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        vector_role="chunk",
                        chunk_index=c_index,
                        vector=vec,
                        status="INDEXED",
                        point_id=pid,
                        payload={
                            "chunk_id": str(chunk_row["id"]),
                            "title": title,
                        },
                    )
                )

            if conn is not None and chunk_point_updates:
                await conn.executemany(
                    "UPDATE memory_chunks SET qdrant_point_id = $2 WHERE id = $1;",
                    chunk_point_updates,
                )

            # Upsert vectors before committing PG so failed Qdrant writes roll back PG cleanly
            await self._vector_store.upsert_version_points(points=vector_points)

            for sup_id in extra_superseded_ids:
                await self._memory_repo.mark_item_superseded(
                    item_id=sup_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    now=now,
                    conn=conn,
                )

            for src in draft.get("sources") or []:
                await self._ingest_repo.update_upload_source_extraction(
                    source_id=src["id"],
                    extraction_status=src.get("extraction_status", "EXTRACTED"),
                    char_count=int(src.get("char_count", 0)),
                    item_id=published_item_id,
                    item_version_id=published_version_id,
                    conn=conn,
                )

        vector_publish_ms = round(max(0.0, (time.perf_counter() - t_vec_pub_start) * 1000.0), 3)

        # Deterministic lossless v2 structural blocks, heading-path chunks, identifiers, and active build.
        # Runs BEFORE mark_indexed so callers polling status='INDEXED' observe both v1 and v2 parity.
        if self._evidence_repo is not None and self._pool is not None and combined_text.strip():
            await self._publish_deterministic_v2_build(
                workspace_id=workspace_id,
                user_id=user_id,
                ingest_id=ingest_id,
                item_id=published_item_id,
                item_version_id=published_version_id,
                title=title,
                summary=summary,
                combined_text=combined_text,
                exact_source_sha256=exact_source_sha256,
                source_kind=source_kind or "file",
                draft=draft,
                now=now,
            )

        async with self._transaction() as conn:
            if conn is not None:
                await acquire_workspace_lock(conn, workspace_id, user_id)
            await self._ingest_repo.mark_indexed(
                ingest_id=ingest_id,
                item_id=published_item_id,
                item_version_id=published_version_id,
                now=now,
                conn=conn,
            )

            await self._audit_repo.append_event(
                action="MEMORY_PUBLISHED",
                workspace_id=workspace_id,
                actor_id=user_id,
                resource_type="item",
                resource_id=str(published_item_id),
                payload={
                    "ingest_id": str(ingest_id),
                    "item_version_id": str(published_version_id),
                    "chunk_count": len(inserted_chunks),
                    "superseded_item_ids": [str(sid) for sid in extra_superseded_ids],
                },
                now=now,
                conn=conn,
            )

        logger.info(
            "worker.publish_memory.stages ingest_id=%s embedding_ms=%.3f vector_publish_ms=%.3f chunk_count=%d",
            ingest_id,
            embedding_ms,
            vector_publish_ms,
            len(chunks),
        )

        # Post-commit cleanup of superseded Qdrant vectors; schedule REBUILD_VECTORS on partial failure
        cleanup_failures: list[str] = []
        if previous_version_id is not None:
            try:
                await self._vector_store.reconcile_item_vectors(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_id=published_item_id,
                    active_version_id=published_version_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Superseded version cleanup failed (%s)", exc.__class__.__name__)
                cleanup_failures.append(str(published_item_id))

        for sup_id in extra_superseded_ids:
            try:
                await self._vector_store.delete_item_vectors(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_id=sup_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Superseded item cleanup failed (%s)", exc.__class__.__name__)
                cleanup_failures.append(str(sup_id))

        if cleanup_failures:
            await self._job_repo.enqueue_job(
                workspace_id=workspace_id,
                user_id=user_id,
                job_type="REBUILD_VECTORS",
                ingest_id=ingest_id,
                payload={"item_ids": list(dict.fromkeys(cleanup_failures))},
                now=self._now_fn(),
            )

        return "INDEXED"

    async def _publish_deterministic_v2_build(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        ingest_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        title: str,
        summary: str,
        combined_text: str,
        exact_source_sha256: str,
        source_kind: str,
        draft: Mapping[str, Any],
        now: datetime,
    ) -> None:
        """Persist lossless v2 source revision, blocks, heading-path chunks, identifiers, and active build (0 LLM calls)."""
        assert self._evidence_repo is not None and self._pool is not None
        from wikime_db.contracts import CONTRACT_SCHEMA_VERSION, ProcessingManifest

        sources = draft.get("sources") or []
        first_filename = next(
            (s.get("original_filename") or "" for s in sources if s.get("original_filename")),
            "",
        )
        file_ext = Path(first_filename).suffix.lstrip(".") if first_filename else None
        parsed_doc = parse_lossless_blocks(
            combined_text,
            document_title=title or first_filename or None,
            file_extension=file_ext,
        )
        v2_chunker = V2BoundedChunker(
            target_tokens=self._cfg.CHUNK_TARGET_TOKENS,
            hard_max_tokens=self._cfg.CHUNK_HARD_MAX_TOKENS,
            overlap_tokens=self._cfg.CHUNK_OVERLAP_TOKENS,
        )
        chunking_res = v2_chunker.chunk_document(parsed_doc)
        fp = embedding_fingerprint_from_settings(self._cfg)

        # 1. Create immutable source revision & structural blocks first so manifest references its ID
        src_rev = await self._evidence_repo.create_source_revision(
            workspace_id=workspace_id,
            user_id=user_id,
            source_kind="file" if source_kind == "file" else "pasted_text",
            exact_text=combined_text,
            exact_sha256=exact_source_sha256,
            ingest_id=ingest_id,
            provenance_quality="extracted_file" if source_kind == "file" else "exact_original",
            metadata={"original_filename": first_filename} if first_filename else {},
            ingested_at=now,
        )
        source_revision_id = src_rev["id"]
        await self._evidence_repo.record_memory_version_sources(
            item_version_id=item_version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            sources=[{"source_revision_id": source_revision_id, "source_role": "primary"}],
            now=now,
        )

        block_dicts = [
            {
                "block_order": b.block_index,
                "block_type": b.block_type,
                "heading_path": list(b.heading_path),
                "char_start": b.start,
                "char_end": b.end,
                "block_text": b.text,
            }
            for b in parsed_doc.blocks
        ]
        if block_dicts:
            await self._evidence_repo.insert_blocks(
                source_revision_id=source_revision_id,
                workspace_id=workspace_id,
                user_id=user_id,
                blocks=block_dicts,
                now=now,
            )

        config_payload = json.dumps(
            {
                "chunk_target_tokens": self._cfg.CHUNK_TARGET_TOKENS,
                "chunk_hard_max_tokens": self._cfg.CHUNK_HARD_MAX_TOKENS,
                "chunk_overlap_tokens": self._cfg.CHUNK_OVERLAP_TOKENS,
                "embedding": fp.to_manifest_dict(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        config_checksum = hashlib.sha256(config_payload.encode("utf-8")).hexdigest()
        manifest = ProcessingManifest(
            schema_version=CONTRACT_SCHEMA_VERSION,
            parser_version="lossless_v2_kf1",
            tokenizer_version="pinned_cl100k_or_regex_v1",
            chunker_version="v2_bounded_kf1",
            prompt_versions={"contextualizer": "deterministic_heading_path_v1"},
            model_versions={"embedding": self._cfg.EMBEDDING_MODEL},
            embedding_dimension=self._cfg.EMBEDDING_DIMENSION,
            source_revision_id=str(source_revision_id),
            source_sha256=exact_source_sha256,
            config_checksum=config_checksum,
            embedding_generation=fp.generation_fingerprint,
        )
        manifest_fp = manifest.manifest_fingerprint

        # 2. Deterministic heading-path contextualization (ZERO LLM calls)
        contextualizer = ChunkContextualizer()
        artifacts = await contextualizer.contextualize_chunks(
            parsed_doc,
            chunking_res.chunks,
            manifest=manifest,
            document_title=title or first_filename or None,
            chat_model=None,
            enable_llm_contextualization=False,
        )
        identifiers = extract_chunk_identifiers(artifacts)

        # 3. Embed retrieval_text (heading path + exact text) using configured non-generative embedder
        retrieval_texts = [art.retrieval_text for art in artifacts]
        v2_chunk_vectors = await self._embed_batched(retrieval_texts) if retrieval_texts else []
        if len(v2_chunk_vectors) != len(artifacts):
            raise RuntimeError(
                f"v2 embedding count mismatch: got {len(v2_chunk_vectors)} for {len(artifacts)} chunks."
            )

        # 4. Stage build, insert chunks/identifiers, upsert Qdrant points, validate parity, and activate
        build_row = await self._evidence_repo.create_index_build(
            item_id=item_id,
            item_version_id=item_version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            manifest_fingerprint=manifest_fp,
            manifest_json={
                **manifest.model_dump(mode="json"),
                "embedding_fingerprint": fp.generation_fingerprint,
                "embedding": fp.to_manifest_dict(),
            },
            expected_summary_count=0,
            expected_chunk_count=len(artifacts),
            expected_identifier_count=len(identifiers),
            embedding_fingerprint=fp.generation_fingerprint,
            now=now,
        )
        build_id = build_row["id"]
        await self._evidence_repo.transition_build_state(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            to_state="BUILDING",
            now=now,
        )

        chunk_payloads: list[dict[str, Any]] = []
        v2_points: list[VectorPoint] = []
        for art, vec in zip(artifacts, v2_chunk_vectors):
            pid = make_v2_point_id(build_id, "chunk", source_revision_id, art.chunk_index)
            chunk_payloads.append(
                {
                    "item_id": item_id,
                    "item_version_id": item_version_id,
                    "source_revision_id": source_revision_id,
                    "chunk_index": art.chunk_index,
                    "section_heading_path": list(art.heading_path),
                    "exact_text": art.exact_text,
                    "contextual_prefix": art.contextual_prefix,
                    "retrieval_text": art.retrieval_text,
                    "exact_token_count": art.exact_token_count,
                    "retrieval_token_count": art.retrieval_token_count,
                    "source_spans": [sp.model_dump(mode="json") for sp in art.source_spans],
                    "qdrant_point_id": pid,
                }
            )
            v2_points.append(
                VectorPoint(
                    item_id=item_id,
                    item_version_id=item_version_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    vector_role="chunk",
                    chunk_index=art.chunk_index,
                    vector=vec,
                    status="INDEXED",
                    point_id=pid,
                    payload={
                        "build_id": str(build_id),
                        "source_revision_id": str(source_revision_id),
                        "section_heading_path": list(art.heading_path),
                        "title": title,
                    },
                )
            )

        inserted_v2_chunks = await self._evidence_repo.insert_build_chunks(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            chunks=chunk_payloads,
            now=now,
        )
        chunk_id_by_idx = {int(r["chunk_index"]): r["id"] for r in inserted_v2_chunks}
        for pt in v2_points:
            if pt.chunk_index is not None and pt.chunk_index in chunk_id_by_idx:
                pt.payload["chunk_id"] = str(chunk_id_by_idx[pt.chunk_index])

        ident_rows = [
            {
                "chunk_id": chunk_id_by_idx[ident.chunk_index],
                "source_revision_id": source_revision_id,
                "exact_identifier": ident.exact_identifier,
                "folded_identifier": ident.folded_identifier,
                "char_start": ident.char_start,
                "char_end": ident.char_end,
            }
            for ident in identifiers
            if ident.chunk_index in chunk_id_by_idx
        ]
        if ident_rows:
            await self._evidence_repo.insert_chunk_identifiers(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                identifiers=ident_rows,
                now=now,
            )

        # Verify PG chunk count & span parity before Qdrant upsert & activation
        if len(inserted_v2_chunks) != len(artifacts):
            await self._evidence_repo.transition_build_state(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                to_state="FAILED",
                failure_code="PARITY_MISMATCH",
                failure_message="Inserted v2 chunk count did not match expected artifact count.",
                now=now,
            )
            raise RuntimeError("v2 chunk count parity check failed.")

        if v2_points:
            await self._vector_store.upsert_version_points(points=v2_points)

        await self._evidence_repo.transition_build_state(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            to_state="VALIDATED",
            now=now,
        )
        await self._evidence_repo.activate_build(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            now=now,
        )

    async def _handle_rebuild_vectors(
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        workspace_id = job["workspace_id"]
        user_id = job["user_id"]
        payload = job.get("payload") or {}
        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="RECONCILING")

        raw_item_ids = list(payload.get("item_ids") or [])
        if payload.get("item_id"):
            raw_item_ids.append(payload["item_id"])

        reconciled_count = 0
        if raw_item_ids:
            for item_id in raw_item_ids:
                detail = await self._memory_repo.get_memory_detail(
                    item_id=item_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                )
                if detail is None or detail.get("lifecycle_status") != "INDEXED" or not detail.get("current_version_id"):
                    await self._vector_store.delete_item_vectors(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        item_id=item_id,
                    )
                    reconciled_count += 1
                else:
                    reconciled_count += await self._vector_store.reconcile_item_vectors(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        item_id=item_id,
                        active_version_id=detail["current_version_id"],
                    )
        else:
            items, _ = await self._memory_repo.list_memories(
                workspace_id=workspace_id,
                user_id=user_id,
                limit=500,
                offset=0,
            )
            for item in items:
                if item.get("current_version_id"):
                    reconciled_count += await self._vector_store.reconcile_item_vectors(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        item_id=item["id"],
                        active_version_id=item["current_version_id"],
                    )

        await self._audit_repo.append_event(
            action="VECTORS_REBUILT",
            workspace_id=workspace_id,
            actor_id=user_id,
            resource_type="workspace",
            resource_id=str(workspace_id),
            payload={"reconciled_count": reconciled_count, "item_ids": [str(i) for i in raw_item_ids]},
            now=self._now_fn(),
        )
        return "RECONCILED"

    async def _delete_storage_files_for_sources(
        self,
        storage_keys: Sequence[str],
    ) -> int:
        upload_root = Path(self._cfg.UPLOAD_STORAGE_ROOT)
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
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="CLEANING_UP")
        now = self._now_fn()
        expired = await self._ingest_repo.expire_stale_drafts(now=now, limit=100)

        storage_keys: list[str] = []
        for draft in expired:
            for key in draft.get("storage_keys") or []:
                if key:
                    storage_keys.append(str(key))
            for src in draft.get("sources") or []:
                if src.get("storage_key"):
                    storage_keys.append(str(src["storage_key"]))

        # Also query upload_sources belonging to DISCARDED/FAILED drafts older than 7 days when PG pool is active
        if self._pool is not None:
            cutoff = now - timedelta(days=7)
            async with self._pool.acquire() as conn:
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

        deleted_files = await self._delete_storage_files_for_sources(
            list(dict.fromkeys(storage_keys))
        )
        items_removed = deleted_files + len(expired)
        self._metrics.record_cleanup_run(items_removed=items_removed)
        return "CLEANED_UP"

    def _build_page_map_from_blocks(
        self,
        blocks: Sequence[Any],
    ) -> list[dict[str, Any]]:
        """Derive contiguous page_map entries from extracted block spans when page numbers exist."""
        spans_by_page: dict[int, list[int]] = {}
        for blk in blocks:
            page_num = getattr(blk, "page_number", None)
            if page_num is None:
                continue
            start = int(getattr(blk, "char_start", 0))
            end = int(getattr(blk, "char_end", 0))
            if end <= start:
                continue
            p = int(page_num)
            if p not in spans_by_page:
                spans_by_page[p] = [start, end]
            else:
                spans_by_page[p][0] = min(spans_by_page[p][0], start)
                spans_by_page[p][1] = max(spans_by_page[p][1], end)
        return [
            {"page_number": p, "char_start": s, "char_end": e}
            for p, (s, e) in sorted(spans_by_page.items())
        ]

    async def _call_llm_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.0,
    ) -> str:
        """Invoke model provider for plain text completion (supports generate_text or stream_chat)."""
        gen_text = getattr(self._provider, "generate_text", None)
        if callable(gen_text):
            return str(
                await gen_text(
                    system_prompt,
                    user_prompt,
                    temperature=temperature,
                )
            )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        chunks: list[str] = []
        async for token in self._provider.stream_chat(
            messages=messages,
            model=self._cfg.STRUCTURE_MODEL,
            temperature=temperature,
            enable_thinking=False,
        ):
            chunks.append(token)
        return "".join(chunks)

    async def _resolve_target_vector_store(
        self,
        target_collection: str | None,
    ) -> VectorIndex:
        """Return a vector store targeting `target_collection` when specified."""
        col = (target_collection or "").strip()
        if not col or col == self._vector_store.collection_name:
            return self._vector_store
        raw_client = getattr(self._vector_store, "_client", None)
        if raw_client is not None:
            target = QdrantVectorStore(
                client=raw_client,
                collection_name=col,
                dimension=self._vector_store.dimension,
            )
            await target.ensure_collection()
            return target
        raise _JobStageError(
            stage="BACKFILL",
            code="TARGET_COLLECTION_UNSUPPORTED",
            message=f"Vector store cannot target alternate collection '{col}'.",
            retryable=False,
        )

    async def _find_exact_source_duplicate(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        exclude_ingest_id: uuid.UUID | str | None,
        exact_sha256: str,
        exclude_source_revision_id: uuid.UUID | str | None = None,
        exclude_item_id: uuid.UUID | str | None = None,
    ) -> dict[str, Any] | None:
        """Return an existing active source revision matching exact_sha256 for this tenant."""
        if self._pool is None:
            return None
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        excl_id = uuid.UUID(str(exclude_ingest_id)) if exclude_ingest_id is not None else None
        excl_rev_id = (
            uuid.UUID(str(exclude_source_revision_id))
            if exclude_source_revision_id is not None
            else None
        )
        excl_item_id = uuid.UUID(str(exclude_item_id)) if exclude_item_id is not None else None
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT ksr.id, ksr.ingest_id
                FROM knowledge_source_revisions ksr
                WHERE ksr.workspace_id = $1
                  AND ksr.user_id = $2
                  AND ksr.deleted_at IS NULL
                  AND ksr.exact_sha256 = $3
                  AND ($4::uuid IS NULL OR ksr.ingest_id IS NULL OR ksr.ingest_id <> $4::uuid)
                  AND ($5::uuid IS NULL OR ksr.id <> $5::uuid)
                  AND (
                      NOT EXISTS (
                          SELECT 1
                          FROM memory_version_sources mvs
                          WHERE mvs.source_revision_id = ksr.id
                      )
                      OR EXISTS (
                          SELECT 1
                          FROM memory_version_sources mvs
                          JOIN item_versions iv ON iv.id = mvs.item_version_id
                          JOIN items i ON i.id = iv.item_id
                          WHERE mvs.source_revision_id = ksr.id
                            AND i.deleted_at IS NULL
                            AND i.lifecycle_status = 'INDEXED'
                            AND ($6::uuid IS NULL OR i.id <> $6::uuid)
                      )
                  )
                ORDER BY ksr.created_at ASC
                LIMIT 1;
                """,
                ws_id,
                uid,
                exact_sha256,
                excl_id,
                excl_rev_id,
                excl_item_id,
            )
            return dict(row) if row is not None else None

    async def _stage_and_publish_three_layer_build(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        title: str,
        build_result: SectionBuildResult,
        exact_sha256: str,
        target_store: VectorIndex,
        generation_label: str | None = None,
        activate_staged_version: bool = False,
        activate_in_pg: bool = True,
        source_kind: str = "file",
        suggested_tags: Sequence[str] = (),
        now: datetime,
    ) -> dict[str, Any]:
        """Persist sections/chunks/identifiers/structural units, verify 4-count PG+Qdrant parity, promote & activate."""
        assert self._evidence_repo is not None
        assert self._sections_repo is not None
        assert self._units_repo is not None

        from wikime_db.contracts import CONTRACT_SCHEMA_VERSION, ProcessingManifest

        raw_sections = sorted(
            build_result.sections,
            key=lambda s: int(s["section_order"]),
        )
        retained_orders: set[int] = {
            int(s["section_order"])
            for s in raw_sections
            if str(s.get("exact_text") or "").strip()
        }
        sections_to_insert: list[dict[str, Any]] = []
        for sec in raw_sections:
            sec_order = int(sec["section_order"])
            if sec_order not in retained_orders:
                continue
            parent_idx = sec.get("parent_section_index")
            parent_order = (
                int(parent_idx)
                if parent_idx is not None and int(parent_idx) in retained_orders
                else None
            )
            sections_to_insert.append(
                {
                    **sec,
                    "section_index": sec_order,
                    "parent_section_order": parent_order,
                }
            )

        section_chunks = chunk_sections(
            sections_to_insert,
            document_title=title,
            target_tokens=self._cfg.CHUNK_TARGET_TOKENS,
            hard_max_tokens=self._cfg.CHUNK_HARD_MAX_TOKENS,
        )
        structural_units = [
            dict(u)
            for u in build_result.structural_units
            if int(u.get("section_order", -1)) in retained_orders
        ]
        identifier_count = sum(len(c.identifiers) for c in section_chunks)

        retrieval_texts = [c.retrieval_text for c in section_chunks]
        try:
            chunk_vectors = await self._embed_batched(retrieval_texts) if retrieval_texts else []
        except NvidiaProviderError as exc:
            raise _JobStageError(
                stage="EMBEDDING",
                code=exc.code,
                message=exc.message,
                retryable=bool(exc.retryable),
            ) from exc

        if len(chunk_vectors) != len(section_chunks):
            raise _JobStageError(
                stage="EMBEDDING",
                code="EMBEDDING_COUNT_MISMATCH",
                message=(
                    f"Expected {len(section_chunks)} chunk embeddings, "
                    f"received {len(chunk_vectors)}."
                ),
                retryable=True,
            )

        fp = embedding_fingerprint_from_settings(self._cfg)
        config_payload = json.dumps(
            {
                "pipeline": "v1_053_three_layer",
                "chunk_target_tokens": self._cfg.CHUNK_TARGET_TOKENS,
                "chunk_hard_max_tokens": self._cfg.CHUNK_HARD_MAX_TOKENS,
                "embedding": fp.to_manifest_dict(),
                "generation_label": generation_label,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        config_checksum = hashlib.sha256(config_payload.encode("utf-8")).hexdigest()
        manifest = ProcessingManifest(
            schema_version=CONTRACT_SCHEMA_VERSION,
            parser_version="v1_053_section_builder",
            tokenizer_version="pinned_cl100k_or_regex_v1",
            chunker_version="v1_053_section_chunker",
            prompt_versions={"enricher": "stage1_zero_llm"},
            model_versions={"embedding": self._cfg.EMBEDDING_MODEL},
            embedding_dimension=self._cfg.EMBEDDING_DIMENSION,
            source_revision_id=str(source_revision_id),
            source_sha256=exact_sha256,
            config_checksum=config_checksum,
            embedding_generation=fp.generation_fingerprint,
        )

        # Persist build + sections + chunks + identifiers + deterministic units atomically in PG
        async with self._transaction() as conn:
            if conn is not None:
                await acquire_workspace_lock(conn, workspace_id, user_id)

            build_row = await self._evidence_repo.create_index_build(
                item_id=item_id,
                item_version_id=item_version_id,
                workspace_id=workspace_id,
                user_id=user_id,
                manifest_fingerprint=manifest.manifest_fingerprint,
                manifest_json={
                    **manifest.model_dump(mode="json"),
                    "embedding_fingerprint": fp.generation_fingerprint,
                    "embedding": fp.to_manifest_dict(),
                },
                expected_summary_count=0,
                expected_chunk_count=len(section_chunks),
                expected_identifier_count=identifier_count,
                embedding_fingerprint=fp.generation_fingerprint,
                generation_label=generation_label,
                now=now,
                conn=conn,
            )
            build_id = build_row["id"]
            if conn is not None:
                await conn.execute(
                    """
                    UPDATE knowledge_index_builds
                    SET expected_section_count = $2,
                        expected_chunk_count = $3,
                        expected_unit_count = $4,
                        expected_identifier_count = $5
                    WHERE id = $1 AND workspace_id = $6 AND user_id = $7;
                    """,
                    build_id,
                    len(sections_to_insert),
                    len(section_chunks),
                    len(structural_units),
                    identifier_count,
                    uuid.UUID(str(workspace_id)),
                    uuid.UUID(str(user_id)),
                )

            await self._evidence_repo.transition_build_state(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                to_state="BUILDING",
                now=now,
                conn=conn,
            )

            inserted_sections = await self._sections_repo.insert_build_sections(
                build_id=build_id,
                item_id=item_id,
                item_version_id=item_version_id,
                source_revision_id=source_revision_id,
                workspace_id=workspace_id,
                user_id=user_id,
                sections=sections_to_insert,
                conn=conn,
            )
            sec_id_by_order = {
                int(s["section_order"]): s["id"] for s in inserted_sections
            }
            heading_path_by_order = {
                int(s["section_order"]): list(s.get("heading_path") or [])
                for s in inserted_sections
            }

            chunk_rows_in: list[dict[str, Any]] = []
            point_specs: list[dict[str, Any]] = []
            expected_point_ids: list[str] = []
            expected_section_ids_by_pid: dict[str, str] = {}
            for chunk, vec in zip(section_chunks, chunk_vectors):
                pid = make_v2_point_id(
                    build_id,
                    CHUNK_VECTOR_ROLE,
                    source_revision_id,
                    chunk.chunk_index,
                )
                sec_id = sec_id_by_order.get(int(chunk.section_index))
                heading_path = heading_path_by_order.get(int(chunk.section_index), [])
                chunk_rows_in.append(
                    {
                        "item_id": item_id,
                        "item_version_id": item_version_id,
                        "source_revision_id": source_revision_id,
                        "chunk_index": chunk.chunk_index,
                        "section_heading_path": heading_path,
                        "exact_text": chunk.exact_text,
                        "contextual_prefix": chunk.retrieval_prefix,
                        "retrieval_text": chunk.retrieval_text,
                        "exact_token_count": chunk.token_count,
                        "retrieval_token_count": estimate_tokens(chunk.retrieval_text),
                        "source_spans": [
                            {
                                "char_start": chunk.char_start,
                                "char_end": chunk.char_end,
                                "line_start": chunk.line_start,
                                "line_end": chunk.line_end,
                                **(
                                    {"page_number": chunk.page_number}
                                    if chunk.page_number is not None
                                    else {}
                                ),
                            }
                        ],
                        "qdrant_point_id": pid,
                    }
                )
                expected_point_ids.append(str(pid))
                if sec_id is not None:
                    expected_section_ids_by_pid[str(pid)] = str(sec_id)
                point_specs.append(
                    {
                        "point_id": pid,
                        "chunk_index": chunk.chunk_index,
                        "vector": vec,
                        "payload": {
                            "build_id": str(build_id),
                            "source_revision_id": str(source_revision_id),
                            "section_id": str(sec_id) if sec_id is not None else None,
                            "section_heading_path": heading_path,
                            "title": title,
                            "tags": list(suggested_tags),
                            "embedding_fingerprint": fp.generation_fingerprint,
                        },
                    }
                )

            inserted_chunks = await self._evidence_repo.insert_build_chunks(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                chunks=chunk_rows_in,
                now=now,
                conn=conn,
            )
            chunk_id_by_idx = {int(r["chunk_index"]): r["id"] for r in inserted_chunks}

            if conn is not None and inserted_chunks:
                sec_link_updates = [
                    (
                        chunk_id_by_idx[chunk.chunk_index],
                        sec_id_by_order.get(int(chunk.section_index)),
                        chunk.line_start,
                        chunk.line_end,
                        uuid.UUID(str(workspace_id)),
                        uuid.UUID(str(user_id)),
                    )
                    for chunk in section_chunks
                    if chunk.chunk_index in chunk_id_by_idx
                ]
                await conn.executemany(
                    """
                    UPDATE knowledge_chunks
                    SET section_id = $2, line_start = $3, line_end = $4
                    WHERE id = $1 AND workspace_id = $5 AND user_id = $6;
                    """,
                    sec_link_updates,
                )

            for ps in point_specs:
                cid = chunk_id_by_idx.get(ps["chunk_index"])
                if cid is not None:
                    ps["payload"]["chunk_id"] = str(cid)

            ident_rows: list[dict[str, Any]] = []
            for chunk in section_chunks:
                cid = chunk_id_by_idx.get(chunk.chunk_index)
                if cid is None:
                    continue
                for ident in chunk.identifiers:
                    ident_rows.append(
                        {
                            "chunk_id": cid,
                            "source_revision_id": source_revision_id,
                            "exact_identifier": ident.value,
                            "folded_identifier": ident.value.casefold(),
                            "char_start": ident.char_start,
                            "char_end": ident.char_end,
                        }
                    )
            if ident_rows:
                await self._evidence_repo.insert_chunk_identifiers(
                    build_id=build_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    identifiers=ident_rows,
                    now=now,
                    conn=conn,
                )

            units_to_insert: list[dict[str, Any]] = []
            for u in structural_units:
                sec_order = int(u["section_order"])
                units_to_insert.append(
                    {
                        **u,
                        "extraction_origin": "deterministic_structural",
                        "section_id": sec_id_by_order.get(sec_order),
                    }
                )
            if units_to_insert:
                await self._units_repo.insert_build_units(
                    build_id=build_id,
                    item_id=item_id,
                    item_version_id=item_version_id,
                    source_revision_id=source_revision_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    units=units_to_insert,
                    conn=conn,
                )

        # Stage in Qdrant with status="BUILDING", run 4-count PG + Qdrant parity, then promote & activate
        spec = IndexBuildSpec(
            build_id=str(build_id),
            workspace_id=str(workspace_id),
            item_id=str(item_id),
            item_version_id=str(item_version_id),
            source_revision_id=str(source_revision_id),
            expected_section_count=len(sections_to_insert),
            expected_chunk_count=len(section_chunks),
            expected_unit_count=len(units_to_insert),
            expected_identifier_count=len(ident_rows),
            expected_point_ids=tuple(expected_point_ids),
            expected_embedding_fingerprint=fp.generation_fingerprint,
            require_sample_search=True,
            collection_name=target_store.collection_name,
        )

        expected_point_id_set = set(expected_point_ids)

        async def _stage_points(_spec: IndexBuildSpec, staged: list[dict[str, Any]]) -> None:
            vec_points = [
                VectorPoint(
                    item_id=item_id,
                    item_version_id=item_version_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    vector_role=CHUNK_VECTOR_ROLE,
                    chunk_index=pt["chunk_index"],
                    vector=pt["vector"],
                    status="BUILDING",
                    point_id=pt["point_id"],
                    payload=pt["payload"],
                    build_id=build_id,
                    source_revision_id=source_revision_id,
                )
                for pt in staged
            ]
            if vec_points:
                await target_store.upsert_version_points(points=vec_points)

        async def _check_pg_parity(_spec: IndexBuildSpec) -> dict[str, Any]:
            pg_res = await self._sections_repo.verify_build_parity_pg(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
            )
            counts = pg_res.get("counts") or {}
            errors = list(pg_res.get("errors") or [])
            if not pg_res.get("ok") and not errors:
                errors.append("pg_parity_failed")
            stored_fp: str | None = fp.generation_fingerprint
            if self._pool is not None:
                async with self._pool.acquire() as conn:
                    stored_fp = await conn.fetchval(
                        """
                        SELECT embedding_fingerprint
                        FROM knowledge_index_builds
                        WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                        """,
                        uuid.UUID(str(build_id)),
                        uuid.UUID(str(workspace_id)),
                        uuid.UUID(str(user_id)),
                    )
            return {
                "section_count": int(counts.get("sections", 0)),
                "chunk_count": int(counts.get("chunks", 0)),
                "unit_count": int(counts.get("units", 0)),
                "identifier_count": int(counts.get("identifiers", 0)),
                "embedding_fingerprint": stored_fp,
                "mismatches": errors,
            }

        async def _check_qdrant_parity(_spec: IndexBuildSpec) -> dict[str, Any]:
            q_res = await target_store.verify_build_vector_parity(
                workspace_id=workspace_id,
                user_id=user_id,
                build_id=build_id,
                expected_point_ids=expected_point_ids,
                expected_status="BUILDING",
                expected_section_ids=(
                    expected_section_ids_by_pid if expected_section_ids_by_pid else None
                ),
            )
            mismatches = list(q_res.get("payload_mismatches") or [])
            if not q_res.get("ok") and not mismatches and not q_res.get("missing_ids"):
                mismatches.append("qdrant_parity_failed")
            fp_mismatches: list[str] = []
            observed_fp: str | None = None
            retrieve_fn = getattr(target_store, "retrieve_points_by_ids", None)
            if expected_point_ids and callable(retrieve_fn):
                retrieved = await retrieve_fn(
                    point_ids=expected_point_ids,
                    with_payload=True,
                    with_vectors=False,
                )
                for hit in retrieved:
                    got_fp = (hit.payload or {}).get("embedding_fingerprint")
                    if got_fp is None or str(got_fp).strip() != fp.generation_fingerprint:
                        fp_mismatches.append(str(hit.point_id))
                    elif observed_fp is None:
                        observed_fp = str(got_fp).strip()
            elif not expected_point_ids:
                observed_fp = fp.generation_fingerprint
            return {
                "point_count": int(q_res.get("actual_count", 0)),
                "missing_point_ids": list(q_res.get("missing_ids") or []),
                "mismatches": mismatches,
                "status": "BUILDING",
                "embedding_fingerprint": observed_fp if not fp_mismatches else None,
                "embedding_fingerprint_mismatches": fp_mismatches,
            }

        async def _promote_points(_spec: IndexBuildSpec) -> None:
            if expected_point_ids:
                await target_store.set_build_points_status(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    build_id=build_id,
                    status="INDEXED",
                )

        async def _sample_search(_spec: IndexBuildSpec) -> dict[str, Any]:
            if not point_specs:
                return {"ok": True, "hit_count": 0}
            hits = await target_store.search(
                query_vector=point_specs[0]["vector"],
                workspace_id=workspace_id,
                user_id=user_id,
                build_id=build_id,
                status="BUILDING",
                vector_roles=(CHUNK_VECTOR_ROLE,),
                limit=5,
            )
            if not hits:
                return {"ok": False, "hit_count": 0}

            first_payload = dict(getattr(hits[0], "payload", None) or {})
            for hit in hits:
                pl = dict(getattr(hit, "payload", None) or {})
                pid = str(getattr(hit, "point_id", "") or "")
                fp_val = pl.get("embedding_fingerprint")
                fp_ok = fp_val is None or str(fp_val).strip() == fp.generation_fingerprint
                if (
                    str(pl.get("build_id") or "") == str(build_id)
                    and str(pl.get("item_id") or "") == str(item_id)
                    and str(pl.get("item_version_id") or "") == str(item_version_id)
                    and str(pl.get("source_revision_id") or "") == str(source_revision_id)
                    and (not expected_point_id_set or pid in expected_point_id_set)
                    and fp_ok
                ):
                    return {
                        "ok": True,
                        "hit_count": len(hits),
                        "matched_build_id": str(pl.get("build_id") or ""),
                        "matched_item_id": str(pl.get("item_id") or ""),
                        "matched_item_version_id": str(pl.get("item_version_id") or ""),
                        "matched_source_revision_id": str(pl.get("source_revision_id") or ""),
                        "matched_point_id": pid,
                        "fingerprint_matched": fp_ok,
                    }

            first_fp = first_payload.get("embedding_fingerprint")
            first_fp_ok = first_fp is None or str(first_fp).strip() == fp.generation_fingerprint
            return {
                "ok": False,
                "hit_count": len(hits),
                "matched_build_id": str(first_payload.get("build_id") or ""),
                "matched_item_id": str(first_payload.get("item_id") or ""),
                "matched_item_version_id": str(first_payload.get("item_version_id") or ""),
                "matched_source_revision_id": str(first_payload.get("source_revision_id") or ""),
                "matched_point_id": str(getattr(hits[0], "point_id", "") or ""),
                "fingerprint_matched": first_fp_ok,
            }

        async def _activate_build(_spec: IndexBuildSpec) -> None:
            async with self._transaction() as conn:
                if conn is not None:
                    await acquire_workspace_lock(conn, workspace_id, user_id)
                await self._evidence_repo.transition_build_state(
                    build_id=build_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    to_state="VALIDATED",
                    now=now,
                    conn=conn,
                )
                if activate_in_pg:
                    if activate_staged_version:
                        await self._memory_repo.activate_staged_item_version(
                            item_id=item_id,
                            item_version_id=item_version_id,
                            workspace_id=workspace_id,
                            user_id=user_id,
                            source_kind=source_kind,
                            now=now,
                            conn=conn,
                        )
                    await self._evidence_repo.activate_build(
                        build_id=build_id,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        now=now,
                        conn=conn,
                    )

        async def _mark_build_failed(
            _spec: IndexBuildSpec,
            reason: str,
            details: dict[str, Any],
        ) -> None:
            with contextlib.suppress(Exception):
                await target_store.delete_build_vectors(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    build_id=build_id,
                )
            await self._evidence_repo.transition_build_state(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                to_state="FAILED",
                failure_code=reason,
                failure_message=json.dumps(details, default=str)[:1000],
                now=now,
            )
            if activate_staged_version:
                await self._memory_repo.fail_staged_item_version(
                    item_id=item_id,
                    item_version_id=item_version_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    now=now,
                )

        publisher = StagedIndexPublisher(
            stage_points=_stage_points,
            check_pg_parity=_check_pg_parity,
            check_qdrant_parity=_check_qdrant_parity,
            promote_points=_promote_points,
            activate_build=_activate_build,
            mark_build_failed=_mark_build_failed,
            sample_search=_sample_search,
        )
        publish_res = await publisher.publish(spec, point_specs)
        return {
            "build_id": build_id,
            "item_id": item_id,
            "item_version_id": item_version_id,
            "source_revision_id": source_revision_id,
            "section_count": len(sections_to_insert),
            "chunk_count": len(section_chunks),
            "unit_count": len(units_to_insert),
            "identifier_count": len(ident_rows),
            "promoted_point_count": publish_res.promoted_point_count,
            "parity": publish_res.parity,
            "sections": inserted_sections,
            "embedding_fingerprint": fp.generation_fingerprint,
            "representative_vector": list(point_specs[0]["vector"]) if point_specs else None,
        }

    def _get_generations_repo(self) -> Any | None:
        """Lazily construct KnowledgeGenerationsRepository when available."""
        if self._pool is None:
            return None
        try:
            from wikime_db.repositories.generations import (
                KnowledgeGenerationsRepository,
            )
        except Exception:  # noqa: BLE001 - optional until 0014 repo is installed
            return None
        try:
            return KnowledgeGenerationsRepository(self._pool)
        except Exception:  # noqa: BLE001
            return None

    async def _is_build_route_protected(
        self,
        gens_repo: Any | None,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> bool:
        """Return True if build_id is protected by any workspace generation route."""
        if gens_repo is None or not hasattr(gens_repo, "is_build_referenced_by_route"):
            return False
        try:
            return bool(
                await gens_repo.is_build_referenced_by_route(
                    build_id=build_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                )
            )
        except asyncpg.UndefinedTableError:
            return False
        except Exception as exc:  # noqa: BLE001 - fail safe: keep protected on lookup error
            logger.warning(
                "Route protection check failed for build=%s (%s); preserving build",
                build_id,
                exc.__class__.__name__,
            )
            return True

    async def _detect_and_record_overlaps(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        review_revision: int,
        approx_fingerprint: str | None,
        representative_vector: Sequence[float] | None,
        now: datetime,
    ) -> list[str]:
        """Run tenant-scoped overlap detection and persist review-only conflict suggestions."""
        if representative_vector is None:
            return []
        try:
            hits = await self._vector_store.search(
                query_vector=representative_vector,
                workspace_id=workspace_id,
                user_id=user_id,
                limit=10,
                vector_roles=(CHUNK_VECTOR_ROLE,),
                status="INDEXED",
                exclude_item_ids=[item_id],
            )
        except Exception as exc:  # noqa: BLE001 - overlap check must not abort Stage 1 searchability
            logger.warning(
                "Overlap candidate search skipped for item=%s (%s)",
                item_id,
                exc.__class__.__name__,
            )
            return []

        if not hits:
            return []

        # Fetch raw vectors for exact cosine similarity when underlying Qdrant client supports it.
        vectors_by_pid: dict[str, list[float]] = {}
        raw_client = getattr(self._vector_store, "_client", None)
        col_name = getattr(self._vector_store, "collection_name", None)
        if raw_client is not None and col_name and hasattr(raw_client, "retrieve"):
            try:
                recs = await raw_client.retrieve(
                    collection_name=col_name,
                    ids=[str(h.point_id) for h in hits],
                    with_payload=False,
                    with_vectors=True,
                )
                for rec in recs or []:
                    vec = getattr(rec, "vector", None)
                    if isinstance(vec, Mapping):
                        vec = next(iter(vec.values()), None)
                    if isinstance(vec, Sequence) and not isinstance(vec, (str, bytes)):
                        vectors_by_pid[str(getattr(rec, "id", ""))] = [float(v) for v in vec]
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Overlap raw vector fetch skipped for item=%s (%s)",
                    item_id,
                    exc.__class__.__name__,
                )

        existing_fp_by_item: dict[str, str] = {}
        cand_item_ids: list[uuid.UUID] = []
        for h in hits:
            raw_iid = (h.payload or {}).get("item_id")
            if raw_iid:
                with contextlib.suppress(ValueError):
                    cand_item_ids.append(uuid.UUID(str(raw_iid)))
        if self._pool is not None and cand_item_ids:
            try:
                async with self._pool.acquire() as conn:
                    rows = await conn.fetch(
                        """
                        SELECT i.id AS item_id, ksr.approx_fingerprint
                        FROM items i
                        JOIN memory_version_sources mvs
                          ON mvs.item_version_id = i.current_version_id
                         AND mvs.workspace_id = i.workspace_id
                         AND mvs.user_id = i.user_id
                        JOIN knowledge_source_revisions ksr
                          ON ksr.id = mvs.source_revision_id
                         AND ksr.workspace_id = i.workspace_id
                         AND ksr.user_id = i.user_id
                        WHERE i.workspace_id = $1
                          AND i.user_id = $2
                          AND i.id = ANY($3::uuid[])
                          AND i.deleted_at IS NULL
                          AND i.lifecycle_status = 'INDEXED'
                          AND ksr.deleted_at IS NULL
                          AND ksr.approx_fingerprint IS NOT NULL;
                        """,
                        uuid.UUID(str(workspace_id)),
                        uuid.UUID(str(user_id)),
                        list(dict.fromkeys(cand_item_ids)),
                    )
                    for row in rows:
                        existing_fp_by_item[str(row["item_id"])] = str(row["approx_fingerprint"])
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Overlap fingerprint lookup skipped for item=%s (%s)",
                    item_id,
                    exc.__class__.__name__,
                )

        existing_items: list[dict[str, Any]] = []
        for h in hits:
            pl = h.payload or {}
            cand_iid = str(pl.get("item_id") or "")
            if not cand_iid or cand_iid == str(item_id):
                continue
            vec = vectors_by_pid.get(str(h.point_id))
            fp_val = existing_fp_by_item.get(cand_iid)
            if vec is None and fp_val is None:
                continue
            existing_items.append(
                {
                    "id": cand_iid,
                    "item_version_id": pl.get("item_version_id"),
                    "approx_fingerprint": fp_val,
                    "embedding": vec,
                }
            )

        if not existing_items:
            return []

        findings = detect_overlaps(
            approx_fingerprint,
            representative_vector,
            existing_items,
        )
        # Keep highest-priority finding per existing item_id
        deduped: list[Any] = []
        seen_existing: set[str] = set()
        for f in findings:
            if f.kind not in {"NEAR_DUPLICATE", "SIMILARITY_WARNING"}:
                continue
            if not f.existing_id or f.existing_id in seen_existing:
                continue
            seen_existing.add(f.existing_id)
            deduped.append(f)

        reasons: list[str] = []
        ver_by_item = {
            e["id"]: e.get("item_version_id") for e in existing_items if e.get("id")
        }
        for f in deduped:
            if f.kind not in reasons:
                reasons.append(f.kind)
            if self._conflict_repo is None:
                continue
            try:
                existing_uuid = uuid.UUID(str(f.existing_id))
            except ValueError:
                continue
            raw_ver = ver_by_item.get(f.existing_id)
            existing_ver_id: uuid.UUID | None = None
            if raw_ver:
                with contextlib.suppress(ValueError):
                    existing_ver_id = uuid.UUID(str(raw_ver))
            try:
                await self._conflict_repo.create_conflict(
                    ingest_id=ingest_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    existing_item_id=existing_uuid,
                    existing_version_id=existing_ver_id,
                    review_revision=review_revision,
                    conflict_scope="upload_review",
                    match_kind=f.kind,
                    similarity_score=float(f.similarity_score),
                    requires_resolution=(f.kind == "NEAR_DUPLICATE"),
                    claim_comparison={
                        "auto_merge_allowed": False,
                        "exact_hash_match": bool(f.exact_hash_match),
                        "allow_duplicate_vectors": bool(f.allow_duplicate_vectors),
                        "reason": f.reason,
                        "existing_id": f.existing_id,
                    },
                    now=now,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Overlap conflict record insert skipped for ingest=%s (%s)",
                    ingest_id,
                    exc.__class__.__name__,
                )
        return reasons

    async def reconcile_interrupted_builds(
        self,
        *,
        workspace_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
        stale_before: datetime | None = None,
    ) -> dict[str, Any]:
        """Reconcile orphaned unactivated builds and unprotected superseded build vectors."""
        summary: dict[str, Any] = {
            "workspaces_scanned": 0,
            "orphaned_reconciled": 0,
            "superseded_cleaned": 0,
            "skipped_route_protected": 0,
            "drafts_marked_failed": 0,
            "errors": 0,
        }
        if self._evidence_repo is None:
            return summary

        now = self._now_fn()
        grace_seconds = float(getattr(self._cfg, "INTERRUPTED_BUILD_GRACE_SECONDS", 300.0))
        effective_stale_before = (
            stale_before
            if stale_before is not None
            else (now - timedelta(seconds=grace_seconds))
        )

        scopes: list[tuple[uuid.UUID, uuid.UUID]] = []
        if workspace_id is not None and user_id is not None:
            scopes.append((uuid.UUID(str(workspace_id)), uuid.UUID(str(user_id))))
        elif self._pool is not None:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT DISTINCT b.workspace_id, b.user_id
                    FROM knowledge_index_builds b
                    JOIN items i
                      ON i.id = b.item_id
                     AND i.workspace_id = b.workspace_id
                     AND i.user_id = b.user_id
                    JOIN item_versions iv
                      ON iv.id = b.item_version_id
                     AND iv.workspace_id = b.workspace_id
                     AND iv.user_id = b.user_id
                    WHERE (
                        b.state IN ('PENDING', 'BUILDING', 'VALIDATED')
                        AND b.id IS DISTINCT FROM i.active_knowledge_build_id
                    ) OR (
                        b.state = 'FAILED'
                        AND iv.status = 'INDEXING'
                        AND b.id IS DISTINCT FROM i.active_knowledge_build_id
                    ) OR (
                        i.deleted_at IS NOT NULL
                        OR i.lifecycle_status IN ('SUPERSEDED', 'DELETED', 'DISCARDED')
                        OR iv.status IN ('SUPERSEDED', 'DELETED', 'DISCARDED')
                        OR (
                            i.current_version_id IS NOT NULL
                            AND b.item_version_id <> i.current_version_id
                            AND b.id IS DISTINCT FROM i.active_knowledge_build_id
                        )
                    );
                    """
                )
                scopes = [(row["workspace_id"], row["user_id"]) for row in rows]
        else:
            return summary

        gens_repo = self._get_generations_repo()
        for ws_id, uid in scopes:
            summary["workspaces_scanned"] += 1
            try:
                report = await self._evidence_repo.list_orphaned_or_superseded_builds(
                    workspace_id=ws_id,
                    user_id=uid,
                    stale_before=effective_stale_before,
                )
            except Exception as exc:  # noqa: BLE001
                summary["errors"] += 1
                logger.warning(
                    "Interrupted build scan failed for workspace=%s (%s)",
                    ws_id,
                    exc.__class__.__name__,
                )
                continue

            for build in report.get("orphaned_inactive") or []:
                bid = build["id"]
                b_state = str(build.get("state") or "").upper()
                if b_state not in {"PENDING", "BUILDING", "VALIDATED", "FAILED"}:
                    continue
                if build.get("item_active_knowledge_build_id") is not None and str(bid) == str(
                    build.get("item_active_knowledge_build_id")
                ):
                    continue
                if await self._is_build_route_protected(
                    gens_repo,
                    build_id=bid,
                    workspace_id=ws_id,
                    user_id=uid,
                ):
                    summary["skipped_route_protected"] += 1
                    continue

                try:
                    # Deletes both BUILDING and accidentally promoted INDEXED points for this build_id.
                    delete_fn = getattr(self._vector_store, "delete_build_vectors", None)
                    if callable(delete_fn):
                        await delete_fn(
                            workspace_id=ws_id,
                            user_id=uid,
                            build_id=bid,
                        )
                    if b_state != "FAILED":
                        await self._evidence_repo.transition_build_state(
                            build_id=bid,
                            workspace_id=ws_id,
                            user_id=uid,
                            to_state="FAILED",
                            failure_code="INTERRUPTED_BUILD_RECONCILED",
                            failure_message=(
                                f"Reconciled interrupted {b_state} build that was never activated."
                            ),
                            now=now,
                        )
                    if build.get("item_version_status") == "INDEXING":
                        await self._memory_repo.fail_staged_item_version(
                            item_id=build["item_id"],
                            item_version_id=build["item_version_id"],
                            workspace_id=ws_id,
                            user_id=uid,
                            now=now,
                        )

                    if self._pool is not None:
                        async with self._pool.acquire() as conn:
                            draft_rows = await conn.fetch(
                                """
                                SELECT d.id
                                FROM ingest_drafts d
                                WHERE d.workspace_id = $1
                                  AND d.user_id = $2
                                  AND d.source_state IN ('received', 'organizing')
                                  AND (d.item_version_id = $3 OR d.item_id = $4)
                                  AND NOT EXISTS (
                                      SELECT 1
                                      FROM knowledge_jobs j
                                      WHERE j.ingest_id = d.id
                                        AND j.workspace_id = d.workspace_id
                                        AND j.user_id = d.user_id
                                        AND j.status IN ('queued', 'running')
                                  );
                                """,
                                ws_id,
                                uid,
                                build["item_version_id"],
                                build["item_id"],
                            )
                        for d_row in draft_rows:
                            await self._ingest_repo.transition_source_state(
                                ingest_id=d_row["id"],
                                workspace_id=ws_id,
                                user_id=uid,
                                source_state="failed",
                                enrichment_status="failed",
                                needs_review_reasons=["INTERRUPTED_BUILD_RECONCILED"],
                                now=now,
                            )
                            summary["drafts_marked_failed"] += 1
                    summary["orphaned_reconciled"] += 1
                except Exception as exc:  # noqa: BLE001
                    summary["errors"] += 1
                    logger.warning(
                        "Failed reconciling orphaned build=%s (%s: %s)",
                        bid,
                        exc.__class__.__name__,
                        exc,
                    )

            for build in report.get("superseded_builds") or []:
                bid = build["id"]
                if build.get("item_active_knowledge_build_id") is not None and str(bid) == str(
                    build.get("item_active_knowledge_build_id")
                ):
                    continue
                if await self._is_build_route_protected(
                    gens_repo,
                    build_id=bid,
                    workspace_id=ws_id,
                    user_id=uid,
                ):
                    summary["skipped_route_protected"] += 1
                    continue
                try:
                    delete_fn = getattr(self._vector_store, "delete_build_vectors", None)
                    if callable(delete_fn):
                        await delete_fn(
                            workspace_id=ws_id,
                            user_id=uid,
                            build_id=bid,
                        )
                    summary["superseded_cleaned"] += 1
                except Exception as exc:  # noqa: BLE001
                    summary["errors"] += 1
                    logger.warning(
                        "Failed cleaning superseded build=%s (%s)",
                        bid,
                        exc.__class__.__name__,
                    )
        return summary

    async def _handle_ingest_source_index(
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        """V1_053 Stage 1 zero-LLM single-source indexing with staged parity verification."""
        ingest_id = job.get("ingest_id")
        workspace_id = job["workspace_id"]
        user_id = job["user_id"]
        if ingest_id is None:
            raise _JobStageError(
                stage="SOURCE_EXTRACT",
                code="MISSING_INGEST_ID",
                message="INGEST_SOURCE_INDEX job is missing ingest_id.",
                retryable=False,
            )
        if self._evidence_repo is None or self._sections_repo is None or self._units_repo is None:
            raise _JobStageError(
                stage="SOURCE_INDEX",
                code="REPOS_NOT_CONFIGURED",
                message="Three-layer repositories are not configured on worker.",
                retryable=False,
            )

        draft = await self._ingest_repo.get_draft(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        if draft is None or draft["status"] == "DISCARDED":
            return "SKIPPED"

        sources = list(draft.get("sources") or [])
        if len(sources) > 1:
            raise _JobStageError(
                stage="SOURCE_EXTRACT",
                code="MULTIPLE_SOURCES_IN_SINGLE_DRAFT",
                message="INGEST_SOURCE_INDEX must process strictly one source per draft.",
                retryable=False,
            )
        single_src = sources[0] if sources else None
        now = self._now_fn()

        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="SOURCE_EXTRACT")

        upload_root = Path(self._cfg.UPLOAD_STORAGE_ROOT)
        is_file = single_src is not None and single_src.get("source_kind") == "file"
        filename = (single_src.get("original_filename") or "") if single_src else ""
        file_ext = Path(filename).suffix.lstrip(".") or None if filename else None
        extracted_text = ""
        completeness: str = "complete"
        extracted_page_count: int | None = None
        unreadable_pages: list[int] = []
        extraction_warnings: list[str] = []
        extractor_engine: str | None = None
        page_map: list[dict[str, Any]] = []
        total_page_count: int | None = None

        if is_file and single_src is not None:
            src_id = single_src["id"]
            storage_key = single_src.get("storage_key") or ""
            try:
                file_path = _safe_resolve_upload_path(upload_root, storage_key)
                file_bytes = await asyncio.to_thread(file_path.read_bytes)
                ext_res = await asyncio.to_thread(
                    self._extraction_runner.extract_bytes,
                    file_bytes,
                    filename=filename,
                    declared_mime=single_src.get("declared_mime"),
                    max_chars=self._cfg.MAX_EXTRACTED_CHARS,
                    max_pdf_pages=self._cfg.MAX_PDF_PAGES,
                )
            except (ExtractionError, FileNotFoundError, OSError, ValueError) as exc:
                err_code = getattr(exc, "code", "EXTRACTION_FAILED")
                err_msg = getattr(exc, "message", str(exc)) or err_code
                await self._ingest_repo.update_source_completeness(
                    source_id=src_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    extraction_completeness="failed",
                    extracted_page_count=0,
                    unreadable_pages=[],
                    extraction_warnings=[err_code],
                    extractor_engine="extraction_runner",
                )
                await self._ingest_repo.update_upload_source_extraction(
                    source_id=src_id,
                    extraction_status="FAILED",
                    error_code=err_code,
                    error_message=err_msg[:1000],
                )
                await self._ingest_repo.transition_source_state(
                    ingest_id=ingest_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    source_state="needs_review",
                    enrichment_status="skipped",
                    needs_review_reasons=["EXTRACTION_FAILED"],
                    now=now,
                )
                return "NEEDS_REVIEW"

            extracted_text = ext_res.text or ""
            completeness = ext_res.extraction_completeness or "complete"
            unreadable_pages = [int(p) for p in (ext_res.unreadable_pages or [])]
            extraction_warnings = [str(w) for w in (ext_res.extraction_warnings or [])]
            extractor_engine = ext_res.extractor_engine or "unknown"
            total_page_count = ext_res.page_count
            extracted_page_count = (
                int(ext_res.extracted_page_count)
                if ext_res.extracted_page_count is not None
                else (
                    max(0, int(total_page_count) - len(unreadable_pages))
                    if total_page_count is not None
                    else None
                )
            )
            page_map = self._build_page_map_from_blocks(ext_res.blocks)
            if not extracted_text.strip():
                completeness = "failed"
                if "EMPTY_CONTENT" not in extraction_warnings:
                    extraction_warnings.append("EMPTY_CONTENT")

            await self._ingest_repo.update_source_completeness(
                source_id=src_id,
                workspace_id=workspace_id,
                user_id=user_id,
                extraction_completeness=completeness,
                extracted_page_count=extracted_page_count,
                unreadable_pages=unreadable_pages,
                extraction_warnings=extraction_warnings,
                extractor_engine=extractor_engine,
            )
            await self._ingest_repo.update_upload_source_extraction(
                source_id=src_id,
                extraction_status="FAILED" if completeness == "failed" else "EXTRACTED",
                page_count=total_page_count,
                char_count=len(extracted_text),
                metadata={
                    **(ext_res.metadata or {}),
                    "extraction_completeness": completeness,
                    "unreadable_pages": unreadable_pages,
                    "extractor_engine": extractor_engine,
                },
            )
        else:
            extracted_text = (draft.get("raw_text_input") or "")
            if not extracted_text.strip() and single_src is not None:
                meta = single_src.get("extraction_metadata") or {}
                if isinstance(meta.get("extracted_text"), str):
                    extracted_text = meta["extracted_text"]
            extractor_engine = "raw_text"
            if not extracted_text.strip():
                completeness = "failed"
                extraction_warnings = ["EMPTY_CONTENT"]
            if single_src is not None:
                await self._ingest_repo.update_source_completeness(
                    source_id=single_src["id"],
                    workspace_id=workspace_id,
                    user_id=user_id,
                    extraction_completeness=completeness,
                    extracted_page_count=None,
                    unreadable_pages=[],
                    extraction_warnings=extraction_warnings,
                    extractor_engine=extractor_engine,
                )

        title = (
            (draft.get("proposed_title") or "").strip()
            or (Path(filename).stem if filename else "")
            or "Untitled Source"
        )
        source_id_str = str(single_src["id"]) if single_src is not None else str(ingest_id)

        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="SOURCE_INDEX")

        staged_holder: dict[str, Any] = {}
        suggested_tags: list[str] = []

        async def _find_dup(exact_sha256: str, _normalized_hash: str) -> dict[str, Any] | None:
            return await self._find_exact_source_duplicate(
                workspace_id=workspace_id,
                user_id=user_id,
                exclude_ingest_id=ingest_id,
                exact_sha256=exact_sha256,
                exclude_source_revision_id=draft.get("source_revision_id"),
                exclude_item_id=draft.get("item_id"),
            )

        async def _persist_stage1(payload: Stage1PersistPayload) -> dict[str, Any]:
            nonlocal suggested_tags
            suggested_tags = extract_deterministic_tags(
                [s.get("heading_path") or [] for s in payload.build_result.sections]
            )
            source_kind_db = "file" if is_file else "pasted_text"
            incomplete_build_ids_to_clean: list[uuid.UUID] = []
            async with self._transaction() as conn:
                if conn is not None:
                    await acquire_workspace_lock(conn, workspace_id, user_id)

                reused_item_id: uuid.UUID | None = None
                reused_version_id: uuid.UUID | None = None
                reused_source_rev_id: uuid.UUID | None = None
                if conn is not None and draft.get("item_id") and draft.get("item_version_id"):
                    cand_ver = await conn.fetchrow(
                        """
                        SELECT iv.id, iv.item_id
                        FROM item_versions iv
                        WHERE iv.id = $1
                          AND iv.item_id = $2
                          AND iv.workspace_id = $3
                          AND iv.user_id = $4
                          AND iv.status = 'INDEXING'
                        FOR UPDATE;
                        """,
                        uuid.UUID(str(draft["item_version_id"])),
                        uuid.UUID(str(draft["item_id"])),
                        uuid.UUID(str(workspace_id)),
                        uuid.UUID(str(user_id)),
                    )
                    if cand_ver is not None:
                        reused_item_id = cand_ver["item_id"]
                        reused_version_id = cand_ver["id"]
                        if draft.get("source_revision_id"):
                            cand_rev = await conn.fetchrow(
                                """
                                SELECT id, exact_sha256
                                FROM knowledge_source_revisions
                                WHERE id = $1
                                  AND workspace_id = $2
                                  AND user_id = $3
                                  AND deleted_at IS NULL;
                                """,
                                uuid.UUID(str(draft["source_revision_id"])),
                                uuid.UUID(str(workspace_id)),
                                uuid.UUID(str(user_id)),
                            )
                            if cand_rev is not None and str(cand_rev["exact_sha256"]) == payload.hashes.exact_sha256:
                                reused_source_rev_id = cand_rev["id"]

                        stale_builds = await conn.fetch(
                            """
                            SELECT id, state
                            FROM knowledge_index_builds
                            WHERE item_version_id = $1
                              AND workspace_id = $2
                              AND user_id = $3
                              AND state IN ('PENDING', 'BUILDING', 'VALIDATED', 'FAILED');
                            """,
                            reused_version_id,
                            uuid.UUID(str(workspace_id)),
                            uuid.UUID(str(user_id)),
                        )
                        for sb in stale_builds:
                            incomplete_build_ids_to_clean.append(sb["id"])
                            if str(sb["state"]).upper() != "FAILED":
                                await self._evidence_repo.transition_build_state(
                                    build_id=sb["id"],
                                    workspace_id=workspace_id,
                                    user_id=user_id,
                                    to_state="FAILED",
                                    failure_code="INTERRUPTED_BUILD_RECONCILED",
                                    failure_message="Cleaned stale incomplete build before retry.",
                                    now=now,
                                    conn=conn,
                                )

                if reused_item_id is not None and reused_version_id is not None:
                    item_id = reused_item_id
                    item_version_id = reused_version_id
                else:
                    published = await self._memory_repo.publish_item_version(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        title=title,
                        summary="",
                        extracted_text=payload.request.source_text,
                        source_kind=source_kind_db,
                        normalized_content_hash=payload.hashes.normalized_content_hash,
                        topics=suggested_tags,
                        model_metadata={
                            "pipeline": "v1_053_three_layer",
                            "embedding_model": self._cfg.EMBEDDING_MODEL,
                            "embedding_dimension": self._cfg.EMBEDDING_DIMENSION,
                            "exact_source_sha256": payload.hashes.exact_sha256,
                        },
                        chunks=(),
                        publish_immediately=False,
                        target_item_id=draft.get("item_id"),
                        now=now,
                        conn=conn,
                    )
                    item_id = published["item"]["id"]
                    item_version_id = published["version"]["id"]

                if reused_source_rev_id is not None:
                    source_revision_id = reused_source_rev_id
                else:
                    src_rev = await self._evidence_repo.create_source_revision(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        source_kind=source_kind_db,
                        exact_text=payload.request.source_text,
                        exact_sha256=payload.hashes.exact_sha256,
                        approx_fingerprint=payload.hashes.approx_fingerprint,
                        ingest_id=ingest_id,
                        provenance_quality="extracted_file" if is_file else "exact_original",
                        metadata={
                            **({"original_filename": filename} if filename else {}),
                            "extractor_engine": extractor_engine,
                        },
                        ingested_at=now,
                        conn=conn,
                    )
                    source_revision_id = src_rev["id"]
                    if conn is not None:
                        await conn.execute(
                            """
                            UPDATE knowledge_source_revisions
                            SET extraction_completeness = $2,
                                unreadable_pages = $3::jsonb,
                                is_partial_source = $4
                            WHERE id = $1 AND workspace_id = $5 AND user_id = $6;
                            """,
                            source_revision_id,
                            payload.request.extraction_completeness,
                            json.dumps(list(payload.unreadable_pages)),
                            bool(payload.is_partial_source),
                            uuid.UUID(str(workspace_id)),
                            uuid.UUID(str(user_id)),
                        )

                    await self._evidence_repo.record_memory_version_sources(
                        item_version_id=item_version_id,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        sources=[
                            {
                                "source_revision_id": source_revision_id,
                                "source_role": "primary",
                            }
                        ],
                        now=now,
                        conn=conn,
                    )

                if conn is not None:
                    await conn.execute(
                        """
                        UPDATE ingest_drafts
                        SET item_id = $2,
                            item_version_id = $3,
                            source_revision_id = $4,
                            updated_at = $5
                        WHERE id = $1 AND workspace_id = $6 AND user_id = $7;
                        """,
                        uuid.UUID(str(ingest_id)),
                        uuid.UUID(str(item_id)),
                        uuid.UUID(str(item_version_id)),
                        uuid.UUID(str(source_revision_id)),
                        now,
                        uuid.UUID(str(workspace_id)),
                        uuid.UUID(str(user_id)),
                    )

                if single_src is not None:
                    await self._ingest_repo.update_upload_source_extraction(
                        source_id=single_src["id"],
                        extraction_status="EXTRACTED",
                        page_count=total_page_count,
                        char_count=len(payload.request.source_text),
                        item_id=item_id,
                        item_version_id=item_version_id,
                        conn=conn,
                    )

            for stale_bid in incomplete_build_ids_to_clean:
                with contextlib.suppress(Exception):
                    await primary_store.delete_build_vectors(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        build_id=stale_bid,
                    )
                if primary_store is not self._vector_store:
                    with contextlib.suppress(Exception):
                        await self._vector_store.delete_build_vectors(
                            workspace_id=workspace_id,
                            user_id=user_id,
                            build_id=stale_bid,
                        )

            staged_holder["item_id"] = item_id
            staged_holder["item_version_id"] = item_version_id
            staged_holder["source_revision_id"] = source_revision_id
            return staged_holder

        # Phase 2: resolve workspace route snapshot BEFORE publishing so primary builds
        # always target the active generation's collection and record into its manifest.
        gens_repo = self._get_generations_repo()
        route_snapshot = None
        if gens_repo is not None:
            try:
                route_snapshot = await gens_repo.get_workspace_route_snapshot(
                    workspace_id=workspace_id
                )
            except asyncpg.UndefinedTableError:
                route_snapshot = None
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Workspace route lookup failed for workspace=%s (%s)",
                    workspace_id,
                    exc.__class__.__name__,
                )
                route_snapshot = None

        primary_store = self._vector_store
        primary_gen_label: str | None = None
        if route_snapshot is not None and getattr(route_snapshot, "collection_name", None):
            primary_store = await self._resolve_target_vector_store(
                str(route_snapshot.collection_name)
            )
            primary_gen_label = str(getattr(route_snapshot, "generation_label", "") or "") or None

        async def _publish_and_verify(payload: Stage1PersistPayload, ref: Any) -> int:
            res = await self._stage_and_publish_three_layer_build(
                workspace_id=workspace_id,
                user_id=user_id,
                item_id=ref["item_id"],
                item_version_id=ref["item_version_id"],
                source_revision_id=ref["source_revision_id"],
                title=title,
                build_result=payload.build_result,
                exact_sha256=payload.hashes.exact_sha256,
                target_store=primary_store,
                generation_label=primary_gen_label,
                activate_staged_version=True,
                source_kind="file" if is_file else "pasted_text",
                suggested_tags=suggested_tags,
                now=now,
            )
            ref.update(res)
            return int(res["promoted_point_count"])

        async def _check_parity(
            _payload: Stage1PersistPayload,
            ref: Any,
            _vector_count: int,
        ) -> ParityCheckOutcome:
            parity = ref.get("parity")
            if parity is None:
                return ParityCheckOutcome(ok=False, details={"error": "missing_parity_report"})
            return ParityCheckOutcome(
                ok=bool(parity.passed),
                details={
                    "mismatches": list(parity.mismatches),
                    "pg_counts": dict(parity.pg_counts),
                    "qdrant_counts": dict(parity.qdrant_counts),
                },
            )

        indexer = Stage1SourceIndexer(
            find_exact_duplicate=_find_dup,
            persist_stage1=_persist_stage1,
            publish_vectors=_publish_and_verify,
            check_parity=_check_parity,
        )
        req = Stage1IndexRequest(
            source_id=source_id_str,
            source_text=extracted_text,
            document_title=title,
            file_extension=file_ext,
            extraction_completeness=completeness,  # type: ignore[arg-type]
            unreadable_pages=tuple(unreadable_pages),
            extracted_page_count=extracted_page_count,
            page_map=tuple(page_map) if page_map else None,
            batch_id=str(draft["batch_id"]) if draft.get("batch_id") else None,
        )

        try:
            stage1_res = await indexer.index_source(req)
        except ParityCheckError as exc:
            await self._ingest_repo.transition_source_state(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
                source_state="failed",
                enrichment_status="failed",
                needs_review_reasons=["PARITY_CHECK_FAILED"],
                now=now,
            )
            raise _JobStageError(
                stage="PARITY_CHECK",
                code="PARITY_CHECK_FAILED",
                message=exc.message,
                retryable=False,
            ) from exc

        if stage1_res.source_state == "failed":
            await self._ingest_repo.transition_source_state(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
                source_state="failed",
                enrichment_status="failed",
                needs_review_reasons=list(stage1_res.reasons or ["PARITY_CHECK_FAILED"]),
                now=now,
            )
            raise _JobStageError(
                stage="PARITY_CHECK",
                code="PARITY_CHECK_FAILED",
                message="Stage 1 indexing failed parity verification.",
                retryable=False,
            )

        if stage1_res.source_state == "needs_review" and not stage1_res.persistence_ref:
            # EXACT_DUPLICATE or EXTRACTION_FAILED -> zero vectors written
            await self._ingest_repo.transition_source_state(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
                source_state="needs_review",
                enrichment_status=stage1_res.enrichment_status,
                needs_review_reasons=list(stage1_res.reasons),
                now=now,
            )
            return "NEEDS_REVIEW"

        ref = stage1_res.persistence_ref or {}

        # Phase 2: record primary build in the active generation manifest AND mirror into
        # the dual-index generation's collection during soak (superseding prior versions).
        if (
            gens_repo is not None
            and route_snapshot is not None
            and ref.get("source_revision_id") is not None
            and ref.get("build_id") is not None
        ):
            try:
                await gens_repo.record_generation_build(
                    generation_id=route_snapshot.generation_id,
                    build_id=ref["build_id"],
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_id=ref["item_id"],
                    item_version_id=ref["item_version_id"],
                    source_revision_id=ref["source_revision_id"],
                    is_active=True,
                    supersede_prior_versions=True,
                    now=now,
                )
            except Exception as exc:
                logger.exception(
                    "Primary generation manifest record failed for ingest=%s generation=%s",
                    ingest_id,
                    route_snapshot.generation_id,
                )
                raise _JobStageError(
                    stage="PARITY_CHECK",
                    code="GENERATION_MANIFEST_RECORD_FAILED",
                    message=f"Failed to record build in active generation manifest: {exc}",
                    retryable=True,
                ) from exc

            dual_gen_id = getattr(route_snapshot, "dual_index_generation_id", None)
            if dual_gen_id is not None:
                try:
                    dual_gen = await gens_repo.get_generation(generation_id=dual_gen_id)
                    if dual_gen and dual_gen.get("collection_name"):
                        dual_store = await self._resolve_target_vector_store(
                            str(dual_gen["collection_name"])
                        )
                        dual_build = await self._stage_and_publish_three_layer_build(
                            workspace_id=workspace_id,
                            user_id=user_id,
                            item_id=ref["item_id"],
                            item_version_id=ref["item_version_id"],
                            source_revision_id=ref["source_revision_id"],
                            title=title,
                            build_result=build_sections_and_structural_units(
                                extracted_text,
                                document_title=title,
                                file_extension=file_ext,
                            ),
                            exact_sha256=stage1_res.exact_sha256,
                            target_store=dual_store,
                            generation_label=str(dual_gen.get("generation_label") or ""),
                            activate_staged_version=False,
                            activate_in_pg=False,
                            source_kind="file" if is_file else "pasted_text",
                            suggested_tags=suggested_tags,
                            now=now,
                        )
                        await gens_repo.record_generation_build(
                            generation_id=dual_gen_id,
                            build_id=dual_build["build_id"],
                            workspace_id=workspace_id,
                            user_id=user_id,
                            item_id=ref["item_id"],
                            item_version_id=ref["item_version_id"],
                            source_revision_id=ref["source_revision_id"],
                            is_active=True,
                            supersede_prior_versions=True,
                            now=now,
                        )
                except Exception as exc:  # noqa: BLE001 - soak dual-index must not break primary write
                    logger.warning(
                        "Dual-index soak build failed for ingest=%s generation=%s (%s: %s)",
                        ingest_id,
                        dual_gen_id,
                        exc.__class__.__name__,
                        exc,
                    )

        # Phase 1.4 near-duplicate / similarity warning detection (never auto-merged).
        final_source_state = stage1_res.source_state
        final_reasons = list(stage1_res.reasons)
        if ref.get("item_id") is not None and ref.get("representative_vector") is not None:
            overlap_reasons = await self._detect_and_record_overlaps(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
                item_id=ref["item_id"],
                review_revision=int(draft.get("review_revision") or 1),
                approx_fingerprint=stage1_res.approx_fingerprint,
                representative_vector=ref.get("representative_vector"),
                now=now,
            )
            for reason in overlap_reasons:
                if reason not in final_reasons:
                    final_reasons.append(reason)
            if "NEAR_DUPLICATE" in overlap_reasons:
                final_source_state = "needs_review"

        await self._ingest_repo.transition_source_state(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_state=final_source_state,
            enrichment_status=stage1_res.enrichment_status,
            needs_review_reasons=final_reasons,
            suggested_tags=suggested_tags,
            now=now,
        )

        if stage1_res.enqueue_enrichment and ref.get("build_id") is not None:
            build_id_str = str(ref["build_id"])
            await self._job_repo.enqueue_job(
                workspace_id=workspace_id,
                user_id=user_id,
                job_type="ENRICH_SOURCE_UNITS",
                ingest_id=ingest_id,
                source_revision_id=ref["source_revision_id"],
                build_id=ref["build_id"],
                idempotency_key=f"enrich:{build_id_str}",
                payload={
                    "ingest_id": str(ingest_id),
                    "build_id": build_id_str,
                    "item_id": str(ref["item_id"]),
                    "item_version_id": str(ref["item_version_id"]),
                    "source_revision_id": str(ref["source_revision_id"]),
                },
                now=now,
            )

        return (
            "NEEDS_REVIEW"
            if final_source_state == "needs_review"
            else "SOURCE_SEARCHABLE"
        )

    async def _enrich_build_sections(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        sections: Sequence[Mapping[str, Any]],
        source_revision: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Run BoundedUnitEnricher over active sections, persist units & selective summaries."""
        assert self._sections_repo is not None and self._units_repo is not None

        source_text = str(source_revision.get("exact_text") or "")
        first_non_empty = next(
            (ln.strip() for ln in source_text.splitlines() if ln.strip()),
            "",
        )
        source_header_text = first_non_empty[:200]
        attributed_author = source_revision.get("attributed_author")

        enricher = BoundedUnitEnricher(
            llm_call=self._call_llm_text,
            max_section_tokens=2500,
            temperature=0.0,
            max_repair_attempts=1,
        )

        accepted_units: list[dict[str, Any]] = []
        rejected_count = 0
        for sec in sections:
            sec_order = int(sec["section_order"])
            res = await enricher.enrich_section(
                section_text=str(sec.get("exact_text") or ""),
                full_source_text=source_text,
                section_char_offset=int(sec.get("char_start", 0)),
                heading_path=list(sec.get("heading_path") or []),
                source_header_text=source_header_text,
                attributed_author=attributed_author,
                section_order=sec_order,
            )
            if res.enrichment_status == "degraded_unknown":
                return {
                    "ok": False,
                    "error": res.error or "LLM enrichment degraded.",
                    "accepted_count": 0,
                    "has_uncertain_personal": False,
                    "summary_count": 0,
                }
            rejected_count += len(res.rejected_units)
            heading_display = str(sec.get("heading_display") or "").strip()
            prefix = f"[{heading_display}] " if heading_display else ""
            for unit in res.accepted_units:
                accepted_units.append(
                    {
                        **unit,
                        "section_id": sec["id"],
                        "contextual_prefix": prefix,
                        "retrieval_text": f"{prefix}{unit['exact_text']}".strip(),
                    }
                )

        # Persist atomically and keep expected_unit_count aligned for 4-count PG parity
        async with self._transaction() as conn:
            if conn is not None:
                await acquire_workspace_lock(conn, workspace_id, user_id)
                await conn.execute(
                    """
                    DELETE FROM knowledge_units
                    WHERE build_id = $1
                      AND workspace_id = $2
                      AND user_id = $3
                      AND extraction_origin = 'bounded_ai';
                    """,
                    uuid.UUID(str(build_id)),
                    uuid.UUID(str(workspace_id)),
                    uuid.UUID(str(user_id)),
                )
            if accepted_units:
                await self._units_repo.insert_build_units(
                    build_id=build_id,
                    item_id=item_id,
                    item_version_id=item_version_id,
                    source_revision_id=source_revision_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    units=accepted_units,
                    conn=conn,
                )
            if conn is not None:
                total_units = int(
                    await conn.fetchval(
                        """
                        SELECT COUNT(*)::int
                        FROM knowledge_units
                        WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3;
                        """,
                        uuid.UUID(str(build_id)),
                        uuid.UUID(str(workspace_id)),
                        uuid.UUID(str(user_id)),
                    )
                    or 0
                )
                await conn.execute(
                    """
                    UPDATE knowledge_index_builds
                    SET expected_unit_count = $2
                    WHERE id = $1 AND workspace_id = $3 AND user_id = $4;
                    """,
                    uuid.UUID(str(build_id)),
                    total_units,
                    uuid.UUID(str(workspace_id)),
                    uuid.UUID(str(user_id)),
                )

        # Layer 3 selective retrieval-only section summaries (gated by ENABLE_SECTION_SUMMARIES)
        summary_count = 0
        total_tokens = estimate_tokens(source_text)
        if getattr(self._cfg, "ENABLE_SECTION_SUMMARIES", False) and should_generate_section_summary(
            total_tokens, len(sections)
        ):
            summaries_to_insert: list[dict[str, Any]] = []
            for sec in sections:
                sec_text = str(sec.get("exact_text") or "").strip()
                if not sec_text:
                    continue
                try:
                    summary_text = (
                        await self._call_llm_text(
                            "Summarize the following document section concisely in 1-2 factual sentences. Do not invent facts or dates.",
                            sec_text[:4000],
                            temperature=0.0,
                        )
                    ).strip()
                except Exception as exc:  # noqa: BLE001 - optional retrieval aid never fails persisted units
                    logger.warning(
                        "Section summary generation skipped for build=%s section=%s (%s)",
                        build_id,
                        sec.get("id"),
                        exc.__class__.__name__,
                    )
                    continue
                if not summary_text:
                    continue
                span: dict[str, Any] = {
                    "char_start": int(sec["char_start"]),
                    "char_end": int(sec["char_end"]),
                }
                if sec.get("line_start") is not None:
                    span["line_start"] = int(sec["line_start"])
                if sec.get("line_end") is not None:
                    span["line_end"] = int(sec["line_end"])
                summaries_to_insert.append(
                    build_section_summary_record(
                        summary_text=summary_text,
                        source_spans=[span],
                        build_id=str(build_id),
                        item_id=str(item_id),
                        source_revision_id=str(source_revision_id),
                        section_id=str(sec["id"]),
                        section_order=int(sec["section_order"]),
                        is_retrieval_aid=True,
                    )
                )
            if summaries_to_insert:
                async with self._transaction() as conn:
                    if conn is not None:
                        await acquire_workspace_lock(conn, workspace_id, user_id)
                        await conn.execute(
                            """
                            DELETE FROM knowledge_section_summaries
                            WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3;
                            """,
                            uuid.UUID(str(build_id)),
                            uuid.UUID(str(workspace_id)),
                            uuid.UUID(str(user_id)),
                        )
                    await self._sections_repo.insert_section_summaries(
                        build_id=build_id,
                        item_id=item_id,
                        source_revision_id=source_revision_id,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        summaries=summaries_to_insert,
                        conn=conn,
                    )
                    summary_count = len(summaries_to_insert)

        has_uncertain = any(
            u.get("publication_state") == "NEEDS_REVIEW" for u in accepted_units
        )
        return {
            "ok": True,
            "accepted_count": len(accepted_units),
            "rejected_count": rejected_count,
            "has_uncertain_personal": has_uncertain,
            "summary_count": summary_count,
        }

    async def _handle_enrich_source_units(
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        """V1_053 Stage 2 bounded per-section AI enrichment preserving Stage 1 searchability."""
        workspace_id = job["workspace_id"]
        user_id = job["user_id"]
        payload = job.get("payload") or {}
        ingest_id = job.get("ingest_id") or payload.get("ingest_id")
        build_id = job.get("build_id") or payload.get("build_id")
        source_revision_id = job.get("source_revision_id") or payload.get("source_revision_id")

        if self._evidence_repo is None or self._sections_repo is None or self._units_repo is None:
            raise _JobStageError(
                stage="ENRICHING",
                code="REPOS_NOT_CONFIGURED",
                message="Three-layer repositories are not configured on worker.",
                retryable=False,
            )

        if build_id is None and ingest_id is not None and self._pool is not None:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT i.active_knowledge_build_id, d.source_revision_id
                    FROM ingest_drafts d
                    LEFT JOIN items i
                      ON i.id = d.item_id
                     AND i.workspace_id = d.workspace_id
                     AND i.user_id = d.user_id
                    WHERE d.id = $1 AND d.workspace_id = $2 AND d.user_id = $3;
                    """,
                    uuid.UUID(str(ingest_id)),
                    uuid.UUID(str(workspace_id)),
                    uuid.UUID(str(user_id)),
                )
                if row is not None:
                    build_id = build_id or row["active_knowledge_build_id"]
                    source_revision_id = source_revision_id or row["source_revision_id"]

        if build_id is None:
            raise _JobStageError(
                stage="ENRICHING",
                code="MISSING_BUILD_ID",
                message="ENRICH_SOURCE_UNITS job is missing build_id.",
                retryable=False,
            )

        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="ENRICHING")
        now = self._now_fn()

        draft: dict[str, Any] | None = None
        prev_source_state = "source_searchable"
        existing_reasons: list[str] = []
        if ingest_id is not None:
            draft = await self._ingest_repo.get_draft(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
            )
            if draft is not None:
                prev_source_state = str(draft.get("source_state") or "source_searchable")
                existing_reasons = [str(r) for r in (draft.get("needs_review_reasons") or [])]

        if self._pool is None:
            raise _JobStageError(
                stage="ENRICHING",
                code="POOL_NOT_CONFIGURED",
                message="Database pool is required for ENRICH_SOURCE_UNITS.",
                retryable=False,
            )

        async with self._pool.acquire() as conn:
            build_row = await conn.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                uuid.UUID(str(build_id)),
                uuid.UUID(str(workspace_id)),
                uuid.UUID(str(user_id)),
            )
            if build_row is None:
                raise _JobStageError(
                    stage="ENRICHING",
                    code="BUILD_NOT_FOUND",
                    message=f"Build {build_id} not found for tenant.",
                    retryable=False,
                )
            if build_row["state"] != "ACTIVE":
                raise _JobStageError(
                    stage="ENRICHING",
                    code="BUILD_NOT_ACTIVE",
                    message=f"Expected ACTIVE build for enrichment, got {build_row['state']}.",
                    retryable=False,
                )
            sec_rows = await conn.fetch(
                """
                SELECT * FROM knowledge_sections
                WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3
                ORDER BY section_order ASC;
                """,
                uuid.UUID(str(build_id)),
                uuid.UUID(str(workspace_id)),
                uuid.UUID(str(user_id)),
            )

        sections = [
            {
                **dict(r),
                "heading_path": (
                    json.loads(r["heading_path"])
                    if isinstance(r["heading_path"], str)
                    else list(r["heading_path"] or [])
                ),
            }
            for r in sec_rows
        ]
        if source_revision_id is None and sections:
            source_revision_id = sections[0]["source_revision_id"]
        if source_revision_id is None:
            raise _JobStageError(
                stage="ENRICHING",
                code="MISSING_SOURCE_REVISION_ID",
                message="Unable to resolve source_revision_id for enrichment.",
                retryable=False,
            )

        source_rev = await self._evidence_repo.get_source_revision(
            source_revision_id=source_revision_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        if source_rev is None:
            raise _JobStageError(
                stage="ENRICHING",
                code="SOURCE_REVISION_NOT_FOUND",
                message=f"Source revision {source_revision_id} not found.",
                retryable=False,
            )

        if draft is not None and ingest_id is not None:
            await self._ingest_repo.transition_source_state(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
                source_state="organizing",
                enrichment_status="running",
                needs_review_reasons=existing_reasons,
                now=now,
            )

        enrich_outcome = await self._enrich_build_sections(
            workspace_id=workspace_id,
            user_id=user_id,
            build_id=build_id,
            item_id=build_row["item_id"],
            item_version_id=build_row["item_version_id"],
            source_revision_id=source_revision_id,
            sections=sections,
            source_revision=source_rev,
        )

        if not enrich_outcome["ok"]:
            if draft is not None and ingest_id is not None:
                fallback_state = (
                    "needs_review" if prev_source_state == "needs_review" else "source_searchable"
                )
                await self._ingest_repo.transition_source_state(
                    ingest_id=ingest_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    source_state=fallback_state,
                    enrichment_status="degraded_unknown",
                    needs_review_reasons=existing_reasons,
                    now=now,
                )
            raise _JobStageError(
                stage="ENRICHING",
                code="ENRICHMENT_LLM_OUTAGE",
                message=str(enrich_outcome["error"]),
                retryable=True,
            )

        final_reasons = list(existing_reasons)
        if enrich_outcome["has_uncertain_personal"]:
            if "UNCERTAIN_PERSONAL_FACT" not in final_reasons:
                final_reasons.append("UNCERTAIN_PERSONAL_FACT")
            final_state = "needs_review"
        elif prev_source_state == "needs_review" and final_reasons:
            final_state = "needs_review"
        else:
            final_state = "source_searchable"

        if draft is not None and ingest_id is not None:
            await self._ingest_repo.transition_source_state(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
                source_state=final_state,
                enrichment_status="completed",
                needs_review_reasons=final_reasons,
                now=now,
            )

        return "NEEDS_REVIEW" if final_state == "needs_review" else "ENRICHED"

    async def _handle_backfill_generation(
        self,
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
        if self._evidence_repo is None or self._sections_repo is None or self._units_repo is None:
            raise _JobStageError(
                stage="BACKFILL",
                code="REPOS_NOT_CONFIGURED",
                message="Three-layer repositories are not configured on worker.",
                retryable=False,
            )

        await self._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="BACKFILL")
        detail = await self._memory_repo.get_memory_detail(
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
        now = self._now_fn()

        # Reuse existing immutable source revision when linked, else create backfill revision
        source_rev: dict[str, Any] | None = None
        if self._pool is not None:
            async with self._pool.acquire() as conn:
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
            source_rev = await self._evidence_repo.create_backfill_source_revision(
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

        target_store = await self._resolve_target_vector_store(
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
            res = await self._stage_and_publish_three_layer_build(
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
            enrich_outcome = await self._enrich_build_sections(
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

    async def _dispatch_job(
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        job_type = job["job_type"]
        if job_type == "PROCESS_UPLOAD":
            return await self._handle_process_upload(job, stage_ref)
        if job_type == "PUBLISH_MEMORY":
            return await self._handle_publish_memory(job, stage_ref)
        if job_type == "REBUILD_VECTORS":
            return await self._handle_rebuild_vectors(job, stage_ref)
        if job_type == "CLEANUP_EXPIRED_DRAFTS":
            return await self._handle_cleanup_expired_drafts(job, stage_ref)
        if job_type == "INGEST_SOURCE_INDEX":
            return await self._handle_ingest_source_index(job, stage_ref)
        if job_type == "ENRICH_SOURCE_UNITS":
            return await self._handle_enrich_source_units(job, stage_ref)
        if job_type == "BACKFILL_GENERATION":
            return await self._handle_backfill_generation(job, stage_ref)
        raise _JobStageError(
            stage="DISPATCH",
            code="UNKNOWN_JOB_TYPE",
            message=f"Unsupported job_type: {job_type}",
            retryable=False,
        )

    def _emit_job_diagnostic(
        self,
        *,
        job: Mapping[str, Any],
        stage_durations_ms: Mapping[str, float],
        error_code: str | None = None,
        level: int = logging.INFO,
    ) -> None:
        if not getattr(self._cfg, "V2_DIAGNOSTIC_LOGGING_ENABLED", True):
            return
        RedactedDiagnosticEvent(
            request_id=str(job["id"]),
            workspace_id=str(job["workspace_id"]) if job.get("workspace_id") is not None else None,
            user_id=str(job["user_id"]) if job.get("user_id") is not None else None,
            pipeline_version="worker",
            stage_durations_ms=dict(stage_durations_ms),
            error_code=error_code,
        ).emit_log(logger, level=level, message="worker.job.diagnostic")

    def _finalize_stage_timing(self, job_key: str, active_stage: str) -> dict[str, float]:
        now_mono = time.monotonic()
        started = self._job_stage_started_mono.pop(job_key, None)
        durations = self._job_stage_durations_ms.pop(job_key, {})
        if started is not None:
            elapsed_ms = max(0.0, (now_mono - started) * 1000.0)
            self._metrics.observe_stage_latency(active_stage, elapsed_ms)
            durations[active_stage] = round(durations.get(active_stage, 0.0) + elapsed_ms, 3)
        return durations

    async def _mark_ingest_source_failed_if_terminal(
        self,
        job: Mapping[str, Any],
        *,
        error_code: str,
        retryable: bool,
        failed_job: Mapping[str, Any] | None = None,
        now: datetime,
    ) -> None:
        if job.get("job_type") != "INGEST_SOURCE_INDEX":
            return
        ingest_id = job.get("ingest_id")
        if ingest_id is None:
            return
        is_dead_letter = (
            isinstance(failed_job, Mapping)
            and failed_job.get("status") == "dead_letter"
        )
        attempt_val = job.get("attempt_count")
        if attempt_val is None:
            attempt_val = job.get("attempts")
        attempts_exhausted = int(attempt_val or 0) >= int(job.get("max_attempts") or 1)
        if not (not retryable or is_dead_letter or attempts_exhausted):
            return
        with contextlib.suppress(Exception):
            await self._ingest_repo.transition_source_state(
                ingest_id=ingest_id,
                workspace_id=job["workspace_id"],
                user_id=job["user_id"],
                source_state="failed",
                enrichment_status="failed",
                needs_review_reasons=[error_code],
                now=now,
            )

    async def process_job(self, job: Mapping[str, Any]) -> str:
        """Execute a single claimed knowledge_jobs record with bounded tasks, lane isolation, and metrics."""
        job_id = job["id"]
        job_key = str(job_id)
        job_type = job["job_type"]
        stage_ref = [str(job.get("last_stage") or "CLAIMED")]

        async with self._lane_limiter.acquire_worker_task(), use_provider_lane("worker"):
            started_mono = time.monotonic()
            self._job_stage_started_mono[job_key] = started_mono
            self._job_stage_durations_ms[job_key] = {}
            hb_task = asyncio.create_task(
                self._heartbeat_loop(job_id=job_id, stage_ref=stage_ref)
            )
            try:
                final_stage = await asyncio.wait_for(
                    self._dispatch_job(job, stage_ref),
                    timeout=self._job_deadline_seconds,
                )

                await self._job_repo.complete_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    stage=final_stage,
                    now=self._now_fn(),
                )
                total_ms = max(0.0, (time.monotonic() - started_mono) * 1000.0)
                stage_durations = self._finalize_stage_timing(job_key, stage_ref[0])
                self._metrics.record_job_completed(job_type=job_type, duration_ms=total_ms)
                self._emit_job_diagnostic(job=job, stage_durations_ms=stage_durations)
                return final_stage
            except TimeoutError:
                stage_durations = self._finalize_stage_timing(job_key, stage_ref[0])
                self._metrics.record_job_deadline_exceeded(job_type=job_type)
                self._metrics.record_job_failed("JOB_DEADLINE_EXCEEDED", job_type=job_type)
                now = self._now_fn()
                failed_job = await self._job_repo.fail_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    error_code="JOB_DEADLINE_EXCEEDED",
                    error_message=f"Worker job exceeded deadline ({self._job_deadline_seconds:.1f}s).",
                    retryable=True,
                    stage=stage_ref[0],
                    now=now,
                )
                await self._mark_ingest_source_failed_if_terminal(
                    job,
                    error_code="JOB_DEADLINE_EXCEEDED",
                    retryable=True,
                    failed_job=failed_job,
                    now=now,
                )
                self._emit_job_diagnostic(
                    job=job,
                    stage_durations_ms=stage_durations,
                    error_code="JOB_DEADLINE_EXCEEDED",
                    level=logging.WARNING,
                )
                return f"FAILED:{stage_ref[0]}"
            except asyncio.CancelledError:
                stage_durations = self._finalize_stage_timing(job_key, stage_ref[0])
                self._metrics.record_job_cancelled(job_type=job_type)
                self._emit_job_diagnostic(
                    job=job,
                    stage_durations_ms=stage_durations,
                    error_code="JOB_CANCELLED",
                    level=logging.WARNING,
                )
                raise
            except _JobStageError as exc:
                stage_durations = self._finalize_stage_timing(job_key, exc.stage)
                is_provider = isinstance(exc.__cause__, NvidiaProviderError) or (
                    "NVIDIA" in exc.code or "RATE_LIMIT" in exc.code or "PROVIDER" in exc.code
                )
                self._metrics.record_job_failed(
                    exc.code,
                    job_type=job_type,
                    is_provider_failure=is_provider,
                )
                now = self._now_fn()
                failed_job = await self._job_repo.fail_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    error_code=exc.code,
                    error_message=exc.message,
                    retryable=exc.retryable,
                    stage=exc.stage,
                    now=now,
                )
                await self._mark_ingest_source_failed_if_terminal(
                    job,
                    error_code=exc.code,
                    retryable=exc.retryable,
                    failed_job=failed_job,
                    now=now,
                )
                self._emit_job_diagnostic(
                    job=job,
                    stage_durations_ms=stage_durations,
                    error_code=exc.code,
                    level=logging.WARNING,
                )
                return f"FAILED:{exc.stage}"
            except Exception as exc:  # noqa: BLE001
                stage_durations = self._finalize_stage_timing(job_key, stage_ref[0])
                retryable = bool(getattr(exc, "retryable", True))
                code = str(getattr(exc, "code", exc.__class__.__name__.upper()))
                self._metrics.record_job_failed(
                    code,
                    job_type=job_type,
                    is_provider_failure=isinstance(exc, NvidiaProviderError),
                )
                now = self._now_fn()
                failed_job = await self._job_repo.fail_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    error_code=code,
                    error_message=str(exc)[:1000] or exc.__class__.__name__,
                    retryable=retryable,
                    stage=stage_ref[0],
                    now=now,
                )
                await self._mark_ingest_source_failed_if_terminal(
                    job,
                    error_code=code,
                    retryable=retryable,
                    failed_job=failed_job,
                    now=now,
                )
                self._emit_job_diagnostic(
                    job=job,
                    stage_durations_ms=stage_durations,
                    error_code=code,
                    level=logging.WARNING,
                )
                return f"FAILED:{stage_ref[0]}"
            finally:
                self._job_stage_started_mono.pop(job_key, None)
                self._job_stage_durations_ms.pop(job_key, None)
                hb_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hb_task

    def _next_idle_delay(self) -> float:
        """Compute exponential backoff delay when no knowledge jobs are queued."""
        delay = min(
            self._idle_poll_seconds,
            self._poll_seconds * (2 ** min(self._idle_streak, 30)),
        )
        self._idle_streak += 1
        return delay

    def _next_daily_recovery_at(self, now: datetime) -> datetime:
        candidate = next_daily_recovery_at(now, hour_utc=self._daily_recovery_hour_utc)
        if self._last_daily_recovery_at is not None and candidate <= self._last_daily_recovery_at:
            candidate = self._last_daily_recovery_at + timedelta(days=1)
        return candidate

    def _is_redis_wake_configured(self) -> bool:
        if self._redis_client is not None:
            return True
        return bool(
            getattr(self._cfg, "REDIS_WAKE_ENABLED", True)
            and (getattr(self._cfg, "REDIS_URL", "") or "").strip()
        )

    async def _subscribe_with_redis_client(self, client: Any) -> None:
        pubsub = client.pubsub()
        try:
            await pubsub.subscribe(self._wake_channel)
            self._redis_reconnect_attempts = 0
            while not self._stop_event.is_set():
                msg = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
                if msg is not None and msg.get("type") == "message":
                    self._wake_event.set()
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(self._wake_channel)
            with contextlib.suppress(Exception):
                aclose = getattr(pubsub, "aclose", None) or getattr(pubsub, "close", None)
                if callable(aclose):
                    res = aclose()
                    if asyncio.iscoroutine(res):
                        await res

    async def _run_redis_wake_once(self) -> None:
        if self._redis_client is not None:
            await self._subscribe_with_redis_client(self._redis_client)
            return

        redis_url = (getattr(self._cfg, "REDIS_URL", "") or "").strip()
        try:
            import redis.asyncio as redis_async  # type: ignore[import-not-found]
        except ImportError:
            def _on_subscribed() -> None:
                self._redis_reconnect_attempts = 0

            await _stdlib_subscribe_and_listen(
                redis_url=redis_url,
                channel=self._wake_channel,
                stop_event=self._stop_event,
                on_subscribed=_on_subscribed,
                on_message=self._wake_event.set,
            )
            return

        client = redis_async.from_url(redis_url, decode_responses=True)
        try:
            await self._subscribe_with_redis_client(client)
        finally:
            with contextlib.suppress(Exception):
                await client.aclose()

    async def _redis_wake_loop(self) -> None:
        """Listen for Redis wake signals with reconnect backoff; never queries PostgreSQL."""
        consecutive_failures = 0
        while not self._stop_event.is_set():
            try:
                await self._run_redis_wake_once()
                consecutive_failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if self._stop_event.is_set():
                    break
                self._redis_reconnect_attempts += 1
                delay = min(
                    self._redis_backoff_max_seconds,
                    self._redis_backoff_base_seconds * (2 ** min(consecutive_failures, 10)),
                )
                consecutive_failures += 1
                logger.warning(
                    "Knowledge worker Redis wake listener disconnected (%s); retrying in %.2fs",
                    exc.__class__.__name__,
                    delay,
                )
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)

    async def _wait_for_next_wakeup(self) -> str:
        """Sleep until Redis wake signal, earliest retry/lease timer, 03:00 UTC recovery, or stop."""
        if self._stop_event.is_set():
            return "stopped"
        if self._wake_event.is_set():
            self._wake_event.clear()
            return "redis_wake"

        try:
            next_due_at = await get_next_wakeup_at(self._pool, job_repo=self._job_repo)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Knowledge worker next-wakeup query failed (%s)",
                exc.__class__.__name__,
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_seconds)
            return "stopped" if self._stop_event.is_set() else "error_backoff"

        now = _ensure_utc(self._now_fn())
        if next_due_at is not None and next_due_at <= now:
            return "due_now"

        daily_at = self._next_daily_recovery_at(now)
        if next_due_at is not None and next_due_at <= daily_at:
            target_at = next_due_at
            reason = "retry_or_lease"
        else:
            target_at = daily_at
            reason = "daily_recovery"

        timeout_seconds = max(0.0, (target_at - now).total_seconds())
        stop_task = asyncio.create_task(self._stop_event.wait())
        wake_task = asyncio.create_task(self._wake_event.wait())
        try:
            done, pending = await asyncio.wait(
                {stop_task, wake_task},
                timeout=timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            if self._stop_event.is_set():
                return "stopped"
            if wake_task in done or self._wake_event.is_set():
                self._wake_event.clear()
                return "redis_wake"
            if reason == "daily_recovery":
                self._last_daily_recovery_at = daily_at
            return reason
        except BaseException:
            for task in (stop_task, wake_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stop_task, wake_task, return_exceptions=True)
            raise

    async def run_once(self) -> dict[str, Any] | None:
        """Reap exhausted leases, claim at most one job, and execute it."""
        self.touch_heartbeat()
        now = self._now_fn()
        reaped = await self._job_repo.reap_exhausted_leases(now=now)
        if reaped:
            self._metrics.record_leases_reaped(int(reaped))
        job = await self._job_repo.claim_next_job(
            worker_id=self._claim_owner,
            lease_seconds=self._lease_seconds,
            now=now,
        )
        if job is None:
            return None

        self._idle_streak = 0
        outcome = await self.process_job(job)
        return {"job_id": str(job["id"]), "job_type": job["job_type"], "outcome": outcome}

    async def run_forever(self, *, max_iterations: int | None = None) -> None:
        """Drain due knowledge_jobs and wait on Redis wake signals, retry/lease timers, or daily recovery."""
        iterations = 0
        redis_enabled = self._is_redis_wake_configured()
        logger.info(
            "Starting knowledge worker loop (claim_owner=%s, redis_wake=%s, daily_recovery_hour_utc=%d)",
            self._claim_owner,
            redis_enabled,
            self._daily_recovery_hour_utc,
        )
        self.touch_heartbeat()
        try:
            startup_reconcile = await self.reconcile_interrupted_builds()
            if startup_reconcile.get("orphaned_reconciled") or startup_reconcile.get("superseded_cleaned"):
                logger.info("Startup interrupted-build reconciliation: %s", startup_reconcile)
        except Exception as exc:  # noqa: BLE001 - non-fatal on startup if pool/table unavailable
            logger.warning(
                "Startup interrupted-build reconciliation skipped (%s)",
                exc.__class__.__name__,
            )
        redis_task: asyncio.Task[None] | None = None
        if redis_enabled:
            redis_task = asyncio.create_task(self._redis_wake_loop())

        try:
            while not self._stop_event.is_set():
                if max_iterations is not None and iterations >= max_iterations:
                    break

                # Startup / wake drain loop
                while not self._stop_event.is_set():
                    if max_iterations is not None and iterations >= max_iterations:
                        break
                    iterations += 1
                    self._wake_event.clear()
                    try:
                        result = await self.run_once()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "Knowledge worker iteration error (%s)",
                            exc.__class__.__name__,
                        )
                        break
                    if result is None:
                        break
                    self._idle_streak = 0

                if self._stop_event.is_set():
                    break
                if max_iterations is not None and iterations >= max_iterations:
                    break

                wake_reason = await self._wait_for_next_wakeup()
                if wake_reason == "stopped":
                    break
                if wake_reason == "daily_recovery":
                    try:
                        recovery_res = await self.reconcile_interrupted_builds()
                        logger.info("Daily interrupted-build reconciliation: %s", recovery_res)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "Daily interrupted-build reconciliation skipped (%s)",
                            exc.__class__.__name__,
                        )
        finally:
            if redis_task is not None:
                redis_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await redis_task
            logger.info("Knowledge worker loop stopped (claim_owner=%s)", self._claim_owner)


def _install_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    runner: KnowledgeWorkerRunner,
) -> None:
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, runner.request_stop)
        except NotImplementedError:
            signal.signal(sig, lambda _signum, _frame: runner.request_stop())


async def main_async(cfg: Settings | None = None) -> None:
    """Connect PostgreSQL, Qdrant, and NVIDIA NIM provider and run worker loop."""
    resolved_cfg = cfg or get_settings()
    if not resolved_cfg.AI_ENABLED:
        logger.info(
            "Knowledge worker disabled (AI_ENABLED=false); exiting cleanly without opening PostgreSQL or Qdrant connections."
        )
        return
    if not resolved_cfg.POSTGRES_URL:
        raise RuntimeError("POSTGRES_URL must be configured for wikime-knowledge-worker.")

    pool = await create_pool(
        resolved_cfg.POSTGRES_URL,
        min_size=0,
        max_size=5,
        max_inactive_connection_lifetime=60.0,
    )
    vector_store = QdrantVectorStore(
        url=resolved_cfg.QDRANT_URL,
        api_key=resolved_cfg.QDRANT_API_KEY or None,
        collection_name=resolved_cfg.QDRANT_COLLECTION_NAME,
        dimension=resolved_cfg.EMBEDDING_DIMENSION,
    )
    provider = build_model_provider(resolved_cfg)
    runner = KnowledgeWorkerRunner(
        cfg=resolved_cfg,
        pool=pool,
        vector_store=vector_store,
        model_provider=provider,
        poll_seconds=resolved_cfg.KNOWLEDGE_WORKER_POLL_SECONDS,
        idle_poll_seconds=resolved_cfg.KNOWLEDGE_WORKER_IDLE_POLL_SECONDS,
    )
    _install_signal_handlers(asyncio.get_running_loop(), runner)
    try:
        async with provider:
            await runner.run_forever()
    finally:
        await vector_store.close()
        await close_pool(pool)


def main() -> None:
    """CLI entrypoint for `python -m app.worker`."""
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        )
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
