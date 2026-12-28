"""ENRICH_SOURCE_UNITS job handler."""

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


async def _enrich_build_sections(
    runner: KnowledgeWorkerRunner,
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
    assert runner._sections_repo is not None and runner._units_repo is not None

    source_text = str(source_revision.get("exact_text") or "")
    first_non_empty = next(
        (ln.strip() for ln in source_text.splitlines() if ln.strip()),
        "",
    )
    source_header_text = first_non_empty[:200]
    attributed_author = source_revision.get("attributed_author")

    enricher = BoundedUnitEnricher(
        llm_call=runner._call_llm_text,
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
    async with runner._transaction() as conn:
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
            await runner._units_repo.insert_build_units(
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
    if getattr(runner._cfg, "ENABLE_SECTION_SUMMARIES", False) and should_generate_section_summary(
        total_tokens, len(sections)
    ):
        summaries_to_insert: list[dict[str, Any]] = []
        for sec in sections:
            sec_text = str(sec.get("exact_text") or "").strip()
            if not sec_text:
                continue
            try:
                summary_text = (
                    await runner._call_llm_text(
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
            async with runner._transaction() as conn:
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
                await runner._sections_repo.insert_section_summaries(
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
    runner: KnowledgeWorkerRunner,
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

    if runner._evidence_repo is None or runner._sections_repo is None or runner._units_repo is None:
        raise _JobStageError(
            stage="ENRICHING",
            code="REPOS_NOT_CONFIGURED",
            message="Three-layer repositories are not configured on worker.",
            retryable=False,
        )

    if build_id is None and ingest_id is not None and runner._pool is not None:
        async with runner._pool.acquire() as conn:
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

    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="ENRICHING")
    now = runner._now_fn()

    draft: dict[str, Any] | None = None
    prev_source_state = "source_searchable"
    existing_reasons: list[str] = []
    if ingest_id is not None:
        draft = await runner._ingest_repo.get_draft(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        if draft is not None:
            prev_source_state = str(draft.get("source_state") or "source_searchable")
            existing_reasons = [str(r) for r in (draft.get("needs_review_reasons") or [])]

    if runner._pool is None:
        raise _JobStageError(
            stage="ENRICHING",
            code="POOL_NOT_CONFIGURED",
            message="Database pool is required for ENRICH_SOURCE_UNITS.",
            retryable=False,
        )

    async with runner._pool.acquire() as conn:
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

    source_rev = await runner._evidence_repo.get_source_revision(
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
        await runner._ingest_repo.transition_source_state(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_state="organizing",
            enrichment_status="running",
            needs_review_reasons=existing_reasons,
            now=now,
        )

    enrich_outcome = await runner._enrich_build_sections(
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
            await runner._ingest_repo.transition_source_state(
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
        await runner._ingest_repo.transition_source_state(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_state=final_state,
            enrichment_status="completed",
            needs_review_reasons=final_reasons,
            now=now,
        )

    return "NEEDS_REVIEW" if final_state == "needs_review" else "ENRICHED"
