"""Standalone durable PostgreSQL knowledge job worker (`python -m app.worker`)."""

from __future__ import annotations

import asyncio
import contextlib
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
    MemoryRepository,
)

from app.chunking.chunker import TokenAwareChunker
from app.chunking.summarizer import MapReduceSummarizer
from app.config import Settings, get_settings
from app.conflicts.evaluator import ConflictEvaluator
from app.conflicts.rules import compute_normalized_content_hash
from app.extraction.protocols import ExtractionError, ExtractionResult, ExtractionRunner
from app.extraction.runner import (
    SubprocessExtractionRunner,
    enforce_submission_char_limit,
)
from app.extraction.text_md import parse_structured_paragraphs
from app.nvidia import NvidiaModelProvider
from app.nvidia.client import NvidiaHttpClient
from app.nvidia.protocols import ModelProvider
from app.nvidia.schemas import NvidiaProviderError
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
    """Durable PG job worker handling PROCESS_UPLOAD, PUBLISH_MEMORY, REBUILD_VECTORS, CLEANUP_EXPIRED_DRAFTS."""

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

    def request_stop(self) -> None:
        """Signal the worker loop to exit cleanly after the current job."""
        self._stop_event.set()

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
            blocks, _, _, assembled = parse_structured_paragraphs(raw_text)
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

            await self._ingest_repo.update_upload_source_extraction(
                source_id=src_id,
                extraction_status="EXTRACTED",
                page_count=result.page_count,
                char_count=result.char_count,
                metadata={
                    **result.metadata,
                    "extracted_text": result.text,
                    "exact_source_sha256": compute_exact_source_sha256(result.text),
                },
            )
            extraction_results.append(result)
            if result.text.strip():
                text_parts.append(result.text.strip())
            all_blocks.extend(result.blocks)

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

        combined_text = "\n\n".join(p for p in text_parts if p).strip()
        if not combined_text:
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
            structured = await self._summarizer.summarize_blocks(
                all_blocks,
                full_text=combined_text,
                filename=first_filename,
            )
            content_hash = compute_normalized_content_hash(combined_text)
            conflict_eval = await self._conflict_evaluator.evaluate_candidate(
                workspace_id=workspace_id,
                user_id=user_id,
                title=structured.title,
                summary=structured.summary,
                claims=structured.claims,
                normalized_content_hash=content_hash,
                exclude_item_ids=[draft["item_id"]] if draft.get("item_id") else (),
            )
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

        for conflict in conflict_eval.conflicts:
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
            warnings=conflict_eval.warnings,
            now=self._now_fn(),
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
            extracted_text = (meta.get("extracted_text") or "").strip()

            if extracted_text:
                text_parts.append(extracted_text)
                file_chunks = self._chunker.chunk_text(extracted_text, source_filename=filename)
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
                text_parts.append(extracted.text.strip())
                file_chunks = self._chunker.chunk_extraction(extracted, source_filename=filename)

            # Re-index sequentially across multi-file submissions
            base_idx = len(chunks)
            for offset, chunk in enumerate(file_chunks):
                chunks.append(chunk.model_copy(update={"chunk_index": base_idx + offset}))

        combined_text = "\n\n".join(p for p in text_parts if p).strip()
        if not combined_text:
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
        try:
            embeddings = await self._embed_batched(texts_to_embed)
        except NvidiaProviderError as exc:
            raise _JobStageError(
                stage="EMBEDDING",
                code=exc.code,
                message=exc.message,
                retryable=bool(exc.retryable),
            ) from exc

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
                await self._job_repo.fail_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    error_code="JOB_DEADLINE_EXCEEDED",
                    error_message=f"Worker job exceeded deadline ({self._job_deadline_seconds:.1f}s).",
                    retryable=True,
                    stage=stage_ref[0],
                    now=self._now_fn(),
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
                await self._job_repo.fail_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    error_code=exc.code,
                    error_message=exc.message,
                    retryable=exc.retryable,
                    stage=exc.stage,
                    now=self._now_fn(),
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
                await self._job_repo.fail_job(
                    job_id=job_id,
                    worker_id=self._claim_owner,
                    error_code=code,
                    error_message=str(exc)[:1000] or exc.__class__.__name__,
                    retryable=retryable,
                    stage=stage_ref[0],
                    now=self._now_fn(),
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
        """Poll knowledge_jobs continuously until stop is requested."""
        iterations = 0
        logger.info(
            "Starting knowledge worker loop (claim_owner=%s, poll_seconds=%.2f, idle_poll_seconds=%.2f)",
            self._claim_owner,
            self._poll_seconds,
            self._idle_poll_seconds,
        )
        self.touch_heartbeat()
        while not self._stop_event.is_set():
            if max_iterations is not None and iterations >= max_iterations:
                break
            iterations += 1
            try:
                result = await self.run_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Knowledge worker iteration error (%s)",
                    exc.__class__.__name__,
                )
                result = None

            if self._stop_event.is_set():
                break
            if max_iterations is not None and iterations >= max_iterations:
                break

            if result is not None:
                self._idle_streak = 0
            else:
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self._next_idle_delay(),
                    )
                except TimeoutError:
                    continue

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
    provider = NvidiaModelProvider.from_settings(resolved_cfg)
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
