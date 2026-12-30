"""Startup and daily interrupted/superseded build reconciliation."""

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


async def _resolve_recovery_stores(
    runner: KnowledgeWorkerRunner,
    gens_repo: Any | None,
    workspace_id: uuid.UUID | str,
) -> list[VectorIndex]:
    """Return deduplicated vector stores for default, active route, and dual-index soak."""
    stores: list[VectorIndex] = [runner._vector_store]
    seen_cols = {str(getattr(runner._vector_store, "collection_name", "") or "")}
    if gens_repo is None:
        return stores
    try:
        snapshot = await gens_repo.get_workspace_route_snapshot(workspace_id=workspace_id)
    except asyncpg.UndefinedTableError:
        return stores
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Recovery route lookup failed for workspace=%s (%s)",
            workspace_id,
            exc.__class__.__name__,
        )
        return stores

    cols: list[str] = []
    if snapshot is not None and getattr(snapshot, "collection_name", None):
        cols.append(str(snapshot.collection_name))
    dual_gen_id = getattr(snapshot, "dual_index_generation_id", None) if snapshot is not None else None
    if dual_gen_id is not None:
        try:
            dual_gen = await gens_repo.get_generation(generation_id=dual_gen_id)
            if dual_gen and dual_gen.get("collection_name"):
                cols.append(str(dual_gen["collection_name"]))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Recovery dual-index lookup failed for workspace=%s (%s)",
                workspace_id,
                exc.__class__.__name__,
            )
    for col in cols:
        if not col or col in seen_cols:
            continue
        try:
            stores.append(await runner._resolve_target_vector_store(col))
            seen_cols.add(col)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Recovery could not open routed collection=%s (%s)",
                col,
                exc.__class__.__name__,
            )
    return stores


async def reconcile_interrupted_builds(
    runner: KnowledgeWorkerRunner,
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
    if runner._evidence_repo is None:
        return summary

    now = runner._now_fn()
    grace_seconds = float(getattr(runner._cfg, "INTERRUPTED_BUILD_GRACE_SECONDS", 300.0))
    effective_stale_before = (
        stale_before
        if stale_before is not None
        else (now - timedelta(seconds=grace_seconds))
    )

    scopes: list[tuple[uuid.UUID, uuid.UUID]] = []
    if workspace_id is not None and user_id is not None:
        scopes.append((uuid.UUID(str(workspace_id)), uuid.UUID(str(user_id))))
    elif runner._pool is not None:
        async with runner._pool.acquire() as conn:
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

    gens_repo = runner._get_generations_repo()
    for ws_id, uid in scopes:
        summary["workspaces_scanned"] += 1
        try:
            report = await runner._evidence_repo.list_orphaned_or_superseded_builds(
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

        target_stores = await _resolve_recovery_stores(runner, gens_repo, ws_id)

        for build in report.get("orphaned_inactive") or []:
            bid = build["id"]
            b_state = str(build.get("state") or "").upper()
            if b_state not in {"PENDING", "BUILDING", "VALIDATED", "FAILED"}:
                continue
            if build.get("item_active_knowledge_build_id") is not None and str(bid) == str(
                build.get("item_active_knowledge_build_id")
            ):
                continue
            if await runner._is_build_route_protected(
                gens_repo,
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
            ):
                summary["skipped_route_protected"] += 1
                continue

            try:
                # Deletes both BUILDING and accidentally promoted INDEXED points for this build_id.
                for store in target_stores:
                    delete_fn = getattr(store, "delete_build_vectors", None)
                    if callable(delete_fn):
                        await delete_fn(
                            workspace_id=ws_id,
                            user_id=uid,
                            build_id=bid,
                        )
                if b_state != "FAILED":
                    await runner._evidence_repo.transition_build_state(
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
                    await runner._memory_repo.fail_staged_item_version(
                        item_id=build["item_id"],
                        item_version_id=build["item_version_id"],
                        workspace_id=ws_id,
                        user_id=uid,
                        now=now,
                    )

                if runner._pool is not None:
                    async with runner._pool.acquire() as conn:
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
                        await runner._ingest_repo.transition_source_state(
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
            if await runner._is_build_route_protected(
                gens_repo,
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
            ):
                summary["skipped_route_protected"] += 1
                continue
            try:
                for store in target_stores:
                    delete_fn = getattr(store, "delete_build_vectors", None)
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
