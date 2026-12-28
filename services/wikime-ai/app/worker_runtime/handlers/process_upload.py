"""PROCESS_UPLOAD job handler."""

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


async def _handle_process_upload(
    runner: KnowledgeWorkerRunner,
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

    draft = await runner._ingest_repo.get_draft(
        ingest_id=ingest_id,
        workspace_id=workspace_id,
        user_id=user_id,
    )
    if draft is None or draft["status"] in {"DISCARDED", "INDEXED"}:
        return "SKIPPED"

    if draft["status"] == "AWAITING_REVIEW":
        return "AWAITING_REVIEW"

    # 1. EXTRACTING stage
    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="EXTRACTING")
    if draft["status"] == "QUEUED":
        draft = await runner._ingest_repo.transition_status(
            ingest_id=ingest_id,
            to_status="EXTRACTING",
            now=runner._now_fn(),
        )
        draft["sources"] = (
            await runner._ingest_repo.get_draft(
                ingest_id=ingest_id,
                workspace_id=workspace_id,
                user_id=user_id,
            )
        )["sources"]

    upload_root = Path(runner._cfg.UPLOAD_STORAGE_ROOT)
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
                runner._extraction_runner.extract_bytes,
                file_bytes,
                filename=filename,
                declared_mime=declared_mime,
                max_chars=runner._cfg.MAX_EXTRACTED_CHARS,
                max_pdf_pages=runner._cfg.MAX_PDF_PAGES,
            )
        except ExtractionError as exc:
            await runner._ingest_repo.update_upload_source_extraction(
                source_id=src_id,
                extraction_status="FAILED",
                error_code=exc.code,
                error_message=exc.message,
            )
            await runner._ingest_repo.mark_failed(
                ingest_id=ingest_id,
                failure_stage="EXTRACTING",
                failure_code=exc.code,
                failure_message=exc.message,
                retryable=bool(exc.retryable),
                now=runner._now_fn(),
            )
            raise _JobStageError(
                stage="EXTRACTING",
                code=exc.code,
                message=exc.message,
                retryable=bool(exc.retryable),
            ) from exc
        except (FileNotFoundError, OSError, ValueError) as exc:
            msg = f"Failed reading upload file ({exc.__class__.__name__})."
            await runner._ingest_repo.update_upload_source_extraction(
                source_id=src_id,
                extraction_status="FAILED",
                error_code="UPLOAD_FILE_MISSING",
                error_message=msg,
            )
            await runner._ingest_repo.mark_failed(
                ingest_id=ingest_id,
                failure_stage="EXTRACTING",
                failure_code="UPLOAD_FILE_MISSING",
                failure_message=msg,
                retryable=False,
                now=runner._now_fn(),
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
        cached_text_chunks = runner._chunker.chunk_extraction(
            result,
            source_filename=filename,
        )
        cached_chunks_payload = [
            chunk.model_dump(mode="json") for chunk in cached_text_chunks
        ]
        await runner._ingest_repo.update_upload_source_extraction(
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
            max_total_chars=runner._cfg.MAX_EXTRACTED_CHARS,
        )
    except ExtractionError as exc:
        await runner._ingest_repo.mark_failed(
            ingest_id=ingest_id,
            failure_stage="EXTRACTING",
            failure_code=exc.code,
            failure_message=exc.message,
            retryable=False,
            now=runner._now_fn(),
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
        await runner._ingest_repo.mark_failed(
            ingest_id=ingest_id,
            failure_stage="EXTRACTING",
            failure_code="EMPTY_CONTENT",
            failure_message="No extractable text found in submission.",
            retryable=False,
            now=runner._now_fn(),
        )
        raise _JobStageError(
            stage="EXTRACTING",
            code="EMPTY_CONTENT",
            message="No extractable text found in submission.",
            retryable=False,
        )

    # 2. ANALYZING stage
    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="ANALYZING")
    if draft["status"] == "EXTRACTING":
        await runner._ingest_repo.transition_status(
            ingest_id=ingest_id,
            to_status="ANALYZING",
            now=runner._now_fn(),
        )

    first_filename = next(
        (s.get("original_filename") or "" for s in sources if s.get("original_filename")),
        "",
    )

    try:
        t_sum_start = time.perf_counter()
        content_hash = compute_normalized_content_hash(combined_text)
        if runner._cfg.KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED:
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
            if hasattr(runner._memory_repo, "find_items_by_content_hash"):
                exact_matches = await runner._memory_repo.find_items_by_content_hash(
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
            structured = await runner._summarizer.summarize_blocks(
                all_blocks,
                full_text=combined_text,
                filename=first_filename,
            )
            summarization_ms = round(max(0.0, (time.perf_counter() - t_sum_start) * 1000.0), 3)
            t_conf_start = time.perf_counter()
            conflict_eval = await runner._conflict_evaluator.evaluate_candidate(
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
        await runner._ingest_repo.mark_failed(
            ingest_id=ingest_id,
            failure_stage="ANALYZING",
            failure_code=code,
            failure_message=message[:1000],
            retryable=retryable,
            now=runner._now_fn(),
        )
        raise _JobStageError(
            stage="ANALYZING",
            code=code,
            message=message[:1000],
            retryable=retryable,
        ) from exc

    for conflict in conflict_eval_conflicts:
        await runner._conflict_repo.create_conflict(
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
            now=runner._now_fn(),
        )

    await runner._ingest_repo.save_analysis_result(
        ingest_id=ingest_id,
        proposed_title=structured.title,
        proposed_summary=structured.summary,
        proposed_topics=structured.topics,
        proposed_entities=structured.entities,
        proposed_claims=structured.claims,
        warnings=conflict_eval_warnings,
        now=runner._now_fn(),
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
    runner: KnowledgeWorkerRunner,
    draft: Mapping[str, Any],
) -> tuple[str, list[Any], str | None, uuid.UUID | None]:
    """Gather authoritative text chunks and metadata for PUBLISH_MEMORY."""
    upload_root = Path(runner._cfg.UPLOAD_STORAGE_ROOT)
    sources = draft.get("sources") or []
    text_parts: list[str] = []
    chunks: list[Any] = []
    primary_source_id: uuid.UUID | None = None
    source_kind = "pasted_text"
    any_preserve_ws = False

    raw_text = (draft.get("raw_text_input") or "").strip()
    if raw_text:
        text_parts.append(raw_text)
        chunks.extend(runner._chunker.chunk_text(raw_text))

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
                    file_chunks = runner._chunker.chunk_code_blocks(
                        build_code_blocks(extracted_text),
                        source_filename=filename,
                    )
                else:
                    file_chunks = runner._chunker.chunk_text(
                        extracted_text,
                        source_filename=filename,
                    )
        else:
            storage_key = src.get("storage_key") or ""
            file_path = _safe_resolve_upload_path(upload_root, storage_key)
            file_bytes = await asyncio.to_thread(file_path.read_bytes)
            extracted = await asyncio.to_thread(
                runner._extraction_runner.extract_bytes,
                file_bytes,
                filename=filename,
                declared_mime=src.get("declared_mime"),
                max_chars=runner._cfg.MAX_EXTRACTED_CHARS,
                max_pdf_pages=runner._cfg.MAX_PDF_PAGES,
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
            file_chunks = runner._chunker.chunk_extraction(extracted, source_filename=filename)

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
            chunks = runner._chunker.chunk_text(combined_text)

    return combined_text, chunks, source_kind, primary_source_id
