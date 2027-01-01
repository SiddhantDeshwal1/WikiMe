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

from app.worker_runtime import recovery as _recovery
from app.worker_runtime.handlers import (
    backfill_generation as _backfill_generation_handler,
    cleanup_expired_drafts as _cleanup_expired_drafts_handler,
    enrich_source_units as _enrich_source_units_handler,
    ingest_source_index as _ingest_source_index_handler,
    process_upload as _process_upload_handler,
    publish_memory as _publish_memory_handler,
    rebuild_vectors as _rebuild_vectors_handler,
)
from app.worker_runtime.wake import (
    _encode_resp_command,
    _read_resp_frame,
    _stdlib_subscribe_and_listen,
    get_next_wakeup_at,
)

logger = logging.getLogger("app.worker")

class KnowledgeWorkerRunner:
    """Durable job runner delegating per-job-type algorithms to focused handler modules."""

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
        model: str | None = None,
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
            model=(model or self._cfg.STRUCTURE_MODEL),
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

    async def _handle_process_upload(self, job: Mapping[str, Any], stage_ref: list[str]) -> str:
        return await _process_upload_handler._handle_process_upload(self, job, stage_ref)

    async def _reconstruct_draft_content(self, draft: Mapping[str, Any]) -> tuple[str, list[Any], str | None, uuid.UUID | None]:
        return await _process_upload_handler._reconstruct_draft_content(self, draft)

    async def _handle_publish_memory(self, job: Mapping[str, Any], stage_ref: list[str]) -> str:
        return await _publish_memory_handler._handle_publish_memory(self, job, stage_ref)

    async def _publish_deterministic_v2_build(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, ingest_id: uuid.UUID | str, item_id: uuid.UUID | str, item_version_id: uuid.UUID | str, title: str, summary: str, combined_text: str, exact_source_sha256: str, source_kind: str, draft: Mapping[str, Any], now: datetime) -> None:
        return await _publish_memory_handler._publish_deterministic_v2_build(self, workspace_id=workspace_id, user_id=user_id, ingest_id=ingest_id, item_id=item_id, item_version_id=item_version_id, title=title, summary=summary, combined_text=combined_text, exact_source_sha256=exact_source_sha256, source_kind=source_kind, draft=draft, now=now)

    async def _handle_rebuild_vectors(self, job: Mapping[str, Any], stage_ref: list[str]) -> str:
        return await _rebuild_vectors_handler._handle_rebuild_vectors(self, job, stage_ref)

    async def _delete_storage_files_for_sources(self, storage_keys: Sequence[str]) -> int:
        return await _cleanup_expired_drafts_handler._delete_storage_files_for_sources(self, storage_keys)

    async def _handle_cleanup_expired_drafts(self, job: Mapping[str, Any], stage_ref: list[str]) -> str:
        return await _cleanup_expired_drafts_handler._handle_cleanup_expired_drafts(self, job, stage_ref)

    async def _find_exact_source_duplicate(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, exclude_ingest_id: uuid.UUID | str | None, exact_sha256: str, exclude_source_revision_id: uuid.UUID | str | None=None, exclude_item_id: uuid.UUID | str | None=None) -> dict[str, Any] | None:
        return await _ingest_source_index_handler._find_exact_source_duplicate(self, workspace_id=workspace_id, user_id=user_id, exclude_ingest_id=exclude_ingest_id, exact_sha256=exact_sha256, exclude_source_revision_id=exclude_source_revision_id, exclude_item_id=exclude_item_id)

    async def _stage_and_publish_three_layer_build(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_id: uuid.UUID | str, item_version_id: uuid.UUID | str, source_revision_id: uuid.UUID | str, title: str, build_result: SectionBuildResult, exact_sha256: str, target_store: VectorIndex, generation_label: str | None=None, activate_staged_version: bool=False, activate_in_pg: bool=True, source_kind: str='file', suggested_tags: Sequence[str]=(), expected_embedding_provider: str | None=None, expected_embedding_model: str | None=None, expected_embedding_dimension: int | None=None, expected_embedding_fingerprint: str | None=None, now: datetime) -> dict[str, Any]:
        return await _ingest_source_index_handler._stage_and_publish_three_layer_build(self, workspace_id=workspace_id, user_id=user_id, item_id=item_id, item_version_id=item_version_id, source_revision_id=source_revision_id, title=title, build_result=build_result, exact_sha256=exact_sha256, target_store=target_store, generation_label=generation_label, activate_staged_version=activate_staged_version, activate_in_pg=activate_in_pg, source_kind=source_kind, suggested_tags=suggested_tags, expected_embedding_provider=expected_embedding_provider, expected_embedding_model=expected_embedding_model, expected_embedding_dimension=expected_embedding_dimension, expected_embedding_fingerprint=expected_embedding_fingerprint, now=now)

    async def _detect_and_record_overlaps(self, *, ingest_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_id: uuid.UUID | str, review_revision: int, approx_fingerprint: str | None, representative_vector: Sequence[float] | None, target_store: VectorIndex | None=None, now: datetime) -> list[str]:
        return await _ingest_source_index_handler._detect_and_record_overlaps(self, ingest_id=ingest_id, workspace_id=workspace_id, user_id=user_id, item_id=item_id, review_revision=review_revision, approx_fingerprint=approx_fingerprint, representative_vector=representative_vector, target_store=target_store, now=now)

    async def _handle_ingest_source_index(self, job: Mapping[str, Any], stage_ref: list[str]) -> str:
        return await _ingest_source_index_handler._handle_ingest_source_index(self, job, stage_ref)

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
        job_id: uuid.UUID | str | None = None,
        checkpoint_json: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await _enrich_source_units_handler._enrich_build_sections(
            self,
            workspace_id=workspace_id,
            user_id=user_id,
            build_id=build_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_revision_id,
            sections=sections,
            source_revision=source_revision,
            job_id=job_id,
            checkpoint_json=checkpoint_json,
        )

    async def _handle_enrich_source_units(self, job: Mapping[str, Any], stage_ref: list[str]) -> str:
        return await _enrich_source_units_handler._handle_enrich_source_units(self, job, stage_ref)

    async def _handle_backfill_generation(self, job: Mapping[str, Any], stage_ref: list[str]) -> str:
        return await _backfill_generation_handler._handle_backfill_generation(self, job, stage_ref)

    async def reconcile_interrupted_builds(
        self,
        *,
        workspace_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
        stale_before: datetime | None = None,
    ) -> dict[str, Any]:
        return await _recovery.reconcile_interrupted_builds(
            self,
            workspace_id=workspace_id,
            user_id=user_id,
            stale_before=stale_before,
        )

    async def _dispatch_job(
        self,
        job: Mapping[str, Any],
        stage_ref: list[str],
    ) -> str:
        job_type = str(job["job_type"])
        handler = _JOB_HANDLERS.get(job_type)
        if handler is None:
            raise _JobStageError(
                stage="DISPATCH",
                code="UNKNOWN_JOB_TYPE",
                message=f"Unsupported job_type: {job_type}",
                retryable=False,
            )
        return await handler(self, job, stage_ref)


_JOB_HANDLERS: dict[str, Callable[..., Any]] = {
    JOB_PROCESS_UPLOAD: lambda r, job, stage_ref: r._handle_process_upload(job, stage_ref),
    JOB_PUBLISH_MEMORY: lambda r, job, stage_ref: r._handle_publish_memory(job, stage_ref),
    JOB_REBUILD_VECTORS: lambda r, job, stage_ref: r._handle_rebuild_vectors(job, stage_ref),
    JOB_CLEANUP_EXPIRED_DRAFTS: lambda r, job, stage_ref: r._handle_cleanup_expired_drafts(job, stage_ref),
    JOB_INGEST_SOURCE_INDEX: lambda r, job, stage_ref: r._handle_ingest_source_index(job, stage_ref),
    JOB_ENRICH_SOURCE_UNITS: lambda r, job, stage_ref: r._handle_enrich_source_units(job, stage_ref),
    JOB_BACKFILL_GENERATION: lambda r, job, stage_ref: r._handle_backfill_generation(job, stage_ref),
}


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
    provider = build_model_provider(resolved_cfg, include_reranker=False)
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
