"""INGEST_SOURCE_INDEX staged three-layer job handler."""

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


async def _find_exact_source_duplicate(
    runner: KnowledgeWorkerRunner,
    *,
    workspace_id: uuid.UUID | str,
    user_id: uuid.UUID | str,
    exclude_ingest_id: uuid.UUID | str | None,
    exact_sha256: str,
    exclude_source_revision_id: uuid.UUID | str | None = None,
    exclude_item_id: uuid.UUID | str | None = None,
) -> dict[str, Any] | None:
    """Return an existing active source revision matching exact_sha256 for this tenant."""
    if runner._pool is None:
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
    async with runner._pool.acquire() as conn:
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
    runner: KnowledgeWorkerRunner,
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
    expected_embedding_provider: str | None = None,
    expected_embedding_model: str | None = None,
    expected_embedding_dimension: int | None = None,
    expected_embedding_fingerprint: str | None = None,
    now: datetime,
) -> dict[str, Any]:
    """Persist sections/chunks/identifiers/structural units, verify 4-count PG+Qdrant parity, promote & activate."""
    assert runner._evidence_repo is not None
    assert runner._sections_repo is not None
    assert runner._units_repo is not None

    from wikime_db.contracts import CONTRACT_SCHEMA_VERSION, ProcessingManifest

    fp = embedding_fingerprint_from_settings(runner._cfg)
    mismatches: list[str] = []
    if expected_embedding_provider and str(runner._cfg.EMBEDDING_PROVIDER).strip().lower() != str(expected_embedding_provider).strip().lower():
        mismatches.append(f"provider:{runner._cfg.EMBEDDING_PROVIDER}!={expected_embedding_provider}")
    if expected_embedding_model and str(runner._cfg.EMBEDDING_MODEL).strip() != str(expected_embedding_model).strip():
        mismatches.append(f"model:{runner._cfg.EMBEDDING_MODEL}!={expected_embedding_model}")
    if expected_embedding_dimension is not None and int(runner._cfg.EMBEDDING_DIMENSION) != int(expected_embedding_dimension):
        mismatches.append(f"dimension:{runner._cfg.EMBEDDING_DIMENSION}!={expected_embedding_dimension}")
    if expected_embedding_fingerprint and fp.generation_fingerprint != str(expected_embedding_fingerprint).strip():
        mismatches.append(f"fingerprint:{fp.generation_fingerprint}!={expected_embedding_fingerprint}")
    if mismatches:
        raise _JobStageError(
            stage="EMBEDDING",
            code="EMBEDDING_CONFIG_MISMATCH",
            message=(
                f"Worker embedding config does not match target generation "
                f"({generation_label or target_store.collection_name}): {', '.join(mismatches)}"
            ),
            retryable=False,
        )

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
        target_tokens=runner._cfg.CHUNK_TARGET_TOKENS,
        hard_max_tokens=runner._cfg.CHUNK_HARD_MAX_TOKENS,
    )
    structural_units = [
        dict(u)
        for u in build_result.structural_units
        if int(u.get("section_order", -1)) in retained_orders
    ]
    identifier_count = sum(len(c.identifiers) for c in section_chunks)

    retrieval_texts = [c.retrieval_text for c in section_chunks]
    try:
        chunk_vectors = await runner._embed_batched(retrieval_texts) if retrieval_texts else []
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

    config_payload = json.dumps(
        {
            "pipeline": "v1_053_three_layer",
            "chunk_target_tokens": runner._cfg.CHUNK_TARGET_TOKENS,
            "chunk_hard_max_tokens": runner._cfg.CHUNK_HARD_MAX_TOKENS,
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
        model_versions={"embedding": runner._cfg.EMBEDDING_MODEL},
        embedding_dimension=runner._cfg.EMBEDDING_DIMENSION,
        source_revision_id=str(source_revision_id),
        source_sha256=exact_sha256,
        config_checksum=config_checksum,
        embedding_generation=fp.generation_fingerprint,
    )

    # Persist build + sections + chunks + identifiers + deterministic units atomically in PG
    async with runner._transaction() as conn:
        if conn is not None:
            await acquire_workspace_lock(conn, workspace_id, user_id)

        build_row = await runner._evidence_repo.create_index_build(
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

        await runner._evidence_repo.transition_build_state(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            to_state="BUILDING",
            now=now,
            conn=conn,
        )

        inserted_sections = await runner._sections_repo.insert_build_sections(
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
                            "start": chunk.char_start,
                            "end": chunk.char_end,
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

        inserted_chunks = await runner._evidence_repo.insert_build_chunks(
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
            await runner._evidence_repo.insert_chunk_identifiers(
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
            await runner._units_repo.insert_build_units(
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
        pg_res = await runner._sections_repo.verify_build_parity_pg(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        counts = pg_res.get("counts") or {}
        errors = list(pg_res.get("errors") or [])
        if not pg_res.get("ok") and not errors:
            errors.append("pg_parity_failed")
        stored_fp: str | None = fp.generation_fingerprint
        if runner._pool is not None:
            async with runner._pool.acquire() as conn:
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
        async with runner._transaction() as conn:
            if conn is not None:
                await acquire_workspace_lock(conn, workspace_id, user_id)
            await runner._evidence_repo.transition_build_state(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                to_state="VALIDATED",
                now=now,
                conn=conn,
            )
            if activate_in_pg:
                if activate_staged_version:
                    await runner._memory_repo.activate_staged_item_version(
                        item_id=item_id,
                        item_version_id=item_version_id,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        source_kind=source_kind,
                        now=now,
                        conn=conn,
                    )
                await runner._evidence_repo.activate_build(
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
        await runner._evidence_repo.transition_build_state(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            to_state="FAILED",
            failure_code=reason,
            failure_message=json.dumps(details, default=str)[:1000],
            now=now,
        )
        if activate_staged_version:
            await runner._memory_repo.fail_staged_item_version(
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


async def _detect_and_record_overlaps(
    runner: KnowledgeWorkerRunner,
    *,
    ingest_id: uuid.UUID | str,
    workspace_id: uuid.UUID | str,
    user_id: uuid.UUID | str,
    item_id: uuid.UUID | str,
    review_revision: int,
    approx_fingerprint: str | None,
    representative_vector: Sequence[float] | None,
    target_store: VectorIndex | None = None,
    now: datetime,
) -> list[str]:
    """Run tenant-scoped overlap detection and persist review-only conflict suggestions."""
    if representative_vector is None:
        return []
    overlap_store = target_store if target_store is not None else runner._vector_store
    try:
        hits = await overlap_store.search(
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
    raw_client = getattr(overlap_store, "_client", None)
    col_name = getattr(overlap_store, "collection_name", None)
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
    if runner._pool is not None and cand_item_ids:
        try:
            async with runner._pool.acquire() as conn:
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
        if runner._conflict_repo is None:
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
            await runner._conflict_repo.create_conflict(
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


async def _handle_ingest_source_index(
    runner: KnowledgeWorkerRunner,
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
    if runner._evidence_repo is None or runner._sections_repo is None or runner._units_repo is None:
        raise _JobStageError(
            stage="SOURCE_INDEX",
            code="REPOS_NOT_CONFIGURED",
            message="Three-layer repositories are not configured on worker.",
            retryable=False,
        )

    draft = await runner._ingest_repo.get_draft(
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
    now = runner._now_fn()

    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="SOURCE_EXTRACT")

    upload_root = Path(runner._cfg.UPLOAD_STORAGE_ROOT)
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
                runner._extraction_runner.extract_bytes,
                file_bytes,
                filename=filename,
                declared_mime=single_src.get("declared_mime"),
                max_chars=runner._cfg.MAX_EXTRACTED_CHARS,
                max_pdf_pages=runner._cfg.MAX_PDF_PAGES,
            )
        except (ExtractionError, FileNotFoundError, OSError, ValueError) as exc:
            err_code = getattr(exc, "code", "EXTRACTION_FAILED")
            err_msg = getattr(exc, "message", str(exc)) or err_code
            await runner._ingest_repo.update_source_completeness(
                source_id=src_id,
                workspace_id=workspace_id,
                user_id=user_id,
                extraction_completeness="failed",
                extracted_page_count=0,
                unreadable_pages=[],
                extraction_warnings=[err_code],
                extractor_engine="extraction_runner",
            )
            await runner._ingest_repo.update_upload_source_extraction(
                source_id=src_id,
                extraction_status="FAILED",
                error_code=err_code,
                error_message=err_msg[:1000],
            )
            await runner._ingest_repo.transition_source_state(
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
        page_map = runner._build_page_map_from_blocks(ext_res.blocks)
        if not extracted_text.strip():
            completeness = "failed"
            if "EMPTY_CONTENT" not in extraction_warnings:
                extraction_warnings.append("EMPTY_CONTENT")

        await runner._ingest_repo.update_source_completeness(
            source_id=src_id,
            workspace_id=workspace_id,
            user_id=user_id,
            extraction_completeness=completeness,
            extracted_page_count=extracted_page_count,
            unreadable_pages=unreadable_pages,
            extraction_warnings=extraction_warnings,
            extractor_engine=extractor_engine,
        )
        await runner._ingest_repo.update_upload_source_extraction(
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
            await runner._ingest_repo.update_source_completeness(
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

    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="SOURCE_INDEX")

    staged_holder: dict[str, Any] = {}
    suggested_tags: list[str] = []

    async def _find_dup(exact_sha256: str, _normalized_hash: str) -> dict[str, Any] | None:
        return await runner._find_exact_source_duplicate(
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
        async with runner._transaction() as conn:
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
                            await runner._evidence_repo.transition_build_state(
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
                published = await runner._memory_repo.publish_item_version(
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
                        "embedding_model": runner._cfg.EMBEDDING_MODEL,
                        "embedding_dimension": runner._cfg.EMBEDDING_DIMENSION,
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
                src_rev = await runner._evidence_repo.create_source_revision(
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

                await runner._evidence_repo.record_memory_version_sources(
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
                await runner._ingest_repo.update_upload_source_extraction(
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
            if primary_store is not runner._vector_store:
                with contextlib.suppress(Exception):
                    await runner._vector_store.delete_build_vectors(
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
    gens_repo = runner._get_generations_repo()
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

    primary_store = runner._vector_store
    primary_gen_label: str | None = None
    if route_snapshot is not None and getattr(route_snapshot, "collection_name", None):
        primary_store = await runner._resolve_target_vector_store(
            str(route_snapshot.collection_name)
        )
        primary_gen_label = str(getattr(route_snapshot, "generation_label", "") or "") or None

    async def _publish_and_verify(payload: Stage1PersistPayload, ref: Any) -> int:
        res = await runner._stage_and_publish_three_layer_build(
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
            expected_embedding_provider=(
                getattr(route_snapshot, "embedding_provider", None)
                if route_snapshot is not None
                else None
            ),
            expected_embedding_model=(
                getattr(route_snapshot, "embedding_model", None)
                if route_snapshot is not None
                else None
            ),
            expected_embedding_dimension=(
                getattr(route_snapshot, "embedding_dimension", None)
                if route_snapshot is not None
                else None
            ),
            expected_embedding_fingerprint=(
                getattr(route_snapshot, "embedding_fingerprint", None)
                if route_snapshot is not None
                else None
            ),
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
        await runner._ingest_repo.transition_source_state(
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
        await runner._ingest_repo.transition_source_state(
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
        await runner._ingest_repo.transition_source_state(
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
                    dual_store = await runner._resolve_target_vector_store(
                        str(dual_gen["collection_name"])
                    )
                    dual_build = await runner._stage_and_publish_three_layer_build(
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
                        expected_embedding_provider=dual_gen.get("embedding_provider"),
                        expected_embedding_model=dual_gen.get("embedding_model"),
                        expected_embedding_dimension=dual_gen.get("embedding_dimension"),
                        expected_embedding_fingerprint=dual_gen.get("embedding_fingerprint"),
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
        overlap_reasons = await runner._detect_and_record_overlaps(
            ingest_id=ingest_id,
            workspace_id=workspace_id,
            user_id=user_id,
            item_id=ref["item_id"],
            review_revision=int(draft.get("review_revision") or 1),
            approx_fingerprint=stage1_res.approx_fingerprint,
            representative_vector=ref.get("representative_vector"),
            target_store=primary_store,
            now=now,
        )
        for reason in overlap_reasons:
            if reason not in final_reasons:
                final_reasons.append(reason)
        if "NEAR_DUPLICATE" in overlap_reasons:
            final_source_state = "needs_review"

    await runner._ingest_repo.transition_source_state(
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
        await runner._job_repo.enqueue_job(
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
