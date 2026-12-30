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


async def _resolve_workspace_stores(
    runner: KnowledgeWorkerRunner,
    workspace_id: uuid.UUID | str,
) -> list[VectorIndex]:
    """Return deduplicated vector stores covering default, active route, and dual-index soak."""
    stores: list[VectorIndex] = [runner._vector_store]
    seen_cols = {str(getattr(runner._vector_store, "collection_name", "") or "")}
    gens_repo = runner._get_generations_repo()
    if gens_repo is None:
        return stores
    try:
        snapshot = await gens_repo.get_workspace_route_snapshot(workspace_id=workspace_id)
    except asyncpg.UndefinedTableError:
        return stores
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Rebuild route lookup failed for workspace=%s (%s)",
            workspace_id,
            exc.__class__.__name__,
        )
        return stores

    candidate_cols: list[str] = []
    if snapshot is not None and getattr(snapshot, "collection_name", None):
        candidate_cols.append(str(snapshot.collection_name))
    dual_gen_id = getattr(snapshot, "dual_index_generation_id", None) if snapshot is not None else None
    if dual_gen_id is not None:
        try:
            dual_gen = await gens_repo.get_generation(generation_id=dual_gen_id)
            if dual_gen and dual_gen.get("collection_name"):
                candidate_cols.append(str(dual_gen["collection_name"]))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Rebuild dual-index lookup failed for workspace=%s (%s)",
                workspace_id,
                exc.__class__.__name__,
            )

    for col in candidate_cols:
        if not col or col in seen_cols:
            continue
        try:
            stores.append(await runner._resolve_target_vector_store(col))
            seen_cols.add(col)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Rebuild could not open routed collection=%s (%s)",
                col,
                exc.__class__.__name__,
            )
    return stores


async def _reconcile_store_item_vectors(
    store: VectorIndex,
    *,
    workspace_id: uuid.UUID | str,
    user_id: uuid.UUID | str,
    item_id: uuid.UUID | str,
    active_version_id: uuid.UUID | str,
    active_build_id: uuid.UUID | str | None = None,
) -> int:
    """Reconcile stale item vectors while preserving staged BUILDING points and active build_id."""
    raw_client = getattr(store, "_client", None)
    col_name = getattr(store, "collection_name", None)
    if raw_client is not None and col_name and hasattr(raw_client, "scroll") and hasattr(raw_client, "delete"):
        from qdrant_client.http import models as qmodels

        must_not: list[Any] = [
            qmodels.FieldCondition(
                key="item_version_id",
                match=qmodels.MatchValue(value=str(active_version_id)),
            ),
            qmodels.FieldCondition(
                key="status",
                match=qmodels.MatchValue(value="BUILDING"),
            ),
        ]
        stale_filter = qmodels.Filter(
            must=[
                qmodels.FieldCondition(key="workspace_id", match=qmodels.MatchValue(value=str(workspace_id))),
                qmodels.FieldCondition(key="user_id", match=qmodels.MatchValue(value=str(user_id))),
                qmodels.FieldCondition(key="item_id", match=qmodels.MatchValue(value=str(item_id))),
            ],
            must_not=must_not,
        )
        stale_ids: list[str] = []
        offset: Any = None
        while True:
            records, next_offset = await raw_client.scroll(
                collection_name=col_name,
                scroll_filter=stale_filter,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for rec in records:
                stale_ids.append(str(rec.id))
            if next_offset is None or not records:
                break
            offset = next_offset
        if active_build_id is not None:
            # Clean stale v2 builds attached to the active version without touching v1 buildless points.
            active_ver_filter = qmodels.Filter(
                must=[
                    qmodels.FieldCondition(key="workspace_id", match=qmodels.MatchValue(value=str(workspace_id))),
                    qmodels.FieldCondition(key="user_id", match=qmodels.MatchValue(value=str(user_id))),
                    qmodels.FieldCondition(key="item_id", match=qmodels.MatchValue(value=str(item_id))),
                    qmodels.FieldCondition(key="item_version_id", match=qmodels.MatchValue(value=str(active_version_id))),
                ],
                must_not=[
                    qmodels.FieldCondition(key="status", match=qmodels.MatchValue(value="BUILDING")),
                    qmodels.FieldCondition(key="build_id", match=qmodels.MatchValue(value=str(active_build_id))),
                ],
            )
            offset = None
            while True:
                records, next_offset = await raw_client.scroll(
                    collection_name=col_name,
                    scroll_filter=active_ver_filter,
                    limit=256,
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
                for rec in records:
                    pl = getattr(rec, "payload", None) or {}
                    if pl.get("build_id") is not None:
                        stale_ids.append(str(rec.id))
                if next_offset is None or not records:
                    break
                offset = next_offset
        if stale_ids:
            dedup_ids = list(dict.fromkeys(stale_ids))
            await raw_client.delete(
                collection_name=col_name,
                points_selector=qmodels.PointIdsList(points=dedup_ids),
                wait=True,
            )
            return len(dedup_ids)
        return 0

    return await store.reconcile_item_vectors(
        workspace_id=workspace_id,
        user_id=user_id,
        item_id=item_id,
        active_version_id=active_version_id,
    )


async def _handle_rebuild_vectors(
    runner: KnowledgeWorkerRunner,
    job: Mapping[str, Any],
    stage_ref: list[str],
) -> str:
    workspace_id = job["workspace_id"]
    user_id = job["user_id"]
    payload = job.get("payload") or {}
    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="RECONCILING")

    target_stores = await _resolve_workspace_stores(runner, workspace_id)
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
                for store in target_stores:
                    await store.delete_item_vectors(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        item_id=item_id,
                    )
                reconciled_count += 1
            else:
                for store in target_stores:
                    reconciled_count += await _reconcile_store_item_vectors(
                        store,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        item_id=item_id,
                        active_version_id=detail["current_version_id"],
                        active_build_id=detail.get("active_knowledge_build_id"),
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
                for store in target_stores:
                    reconciled_count += await _reconcile_store_item_vectors(
                        store,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        item_id=item["id"],
                        active_version_id=item["current_version_id"],
                        active_build_id=item.get("active_knowledge_build_id"),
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
