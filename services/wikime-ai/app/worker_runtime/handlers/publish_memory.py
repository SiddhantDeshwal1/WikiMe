"""PUBLISH_MEMORY job handler."""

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


async def _handle_publish_memory(
    runner: KnowledgeWorkerRunner,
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

    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="PUBLISH_PREP")

    draft = await runner._ingest_repo.get_draft(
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
        await runner._reconstruct_draft_content(draft)
    )
    content_hash = compute_normalized_content_hash(combined_text)
    exact_source_sha256 = compute_exact_source_sha256(combined_text)

    # Generate embeddings outside PG transaction lock (preserve title + section heading context)
    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="EMBEDDING")
    summary_text = f"{title}\n\n{summary}".strip() if summary else title
    chunk_embed_texts: list[str] = []
    for c in chunks:
        base_text = (c.retrieval_text or c.text).strip()
        if title and title.casefold() not in base_text.splitlines()[0].casefold():
            chunk_embed_texts.append(f"[Document: {title}]\n{base_text}")
        else:
            chunk_embed_texts.append(base_text)
    texts_to_embed = [summary_text, *chunk_embed_texts]
    t_embed_start = time.perf_counter()
    try:
        embeddings = await runner._embed_batched(texts_to_embed)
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

    resolved_replacements = await runner._conflict_repo.get_resolved_actions_for_ingest(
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

    await runner._update_stage(job_id=job["id"], stage_ref=stage_ref, stage="PUBLISHING")
    now = runner._now_fn()
    published_item_id: Any = None
    published_version_id: Any = None
    previous_version_id: Any = None
    t_vec_pub_start = time.perf_counter()

    has_v2_build = (
        runner._evidence_repo is not None
        and runner._pool is not None
        and bool(combined_text.strip())
    )
    async with runner._transaction() as conn:
        if conn is not None:
            await acquire_workspace_lock(conn, workspace_id, user_id)

        publish_extra = {"publish_immediately": False} if has_v2_build else {}
        published = await runner._memory_repo.publish_item_version(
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
                "structure_model": runner._cfg.STRUCTURE_MODEL,
                "embedding_model": runner._cfg.EMBEDDING_MODEL,
                "embedding_dimension": runner._cfg.EMBEDDING_DIMENSION,
                "exact_source_sha256": exact_source_sha256,
            },
            chunks=_chunks_to_db_dicts(chunks, upload_source_id=primary_source_id),
            target_item_id=target_item_id,
            now=now,
            conn=conn,
            **publish_extra,
        )
        published_item_id = published["item"]["id"]
        published_version_id = published["version"]["id"]
        previous_version_id = published.get("previous_version_id")
        inserted_chunks = published.get("chunks") or []
        if conn is not None and draft.get("item_id") is None:
            # Pin item_id on the draft so retries after transient failures never create duplicate items.
            await conn.execute(
                """
                UPDATE ingest_drafts
                SET item_id = $2
                WHERE id = $1 AND workspace_id = $3 AND user_id = $4 AND item_id IS NULL;
                """,
                uuid.UUID(str(ingest_id)),
                uuid.UUID(str(published_item_id)),
                uuid.UUID(str(workspace_id)),
                uuid.UUID(str(user_id)),
            )

        # Build deterministic UUIDv5 Qdrant points (summary + chunk points)
        v1_point_status = "BUILDING" if has_v2_build else "INDEXED"
        summary_point = VectorPoint(
            item_id=published_item_id,
            item_version_id=published_version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            vector_role="summary",
            vector=summary_vector,
            status=v1_point_status,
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
                    status=v1_point_status,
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
        await runner._vector_store.upsert_version_points(points=vector_points)

        for src in draft.get("sources") or []:
            await runner._ingest_repo.update_upload_source_extraction(
                source_id=src["id"],
                extraction_status=src.get("extraction_status", "EXTRACTED"),
                char_count=int(src.get("char_count", 0)),
                item_id=published_item_id,
                item_version_id=published_version_id,
                conn=conn,
            )

    vector_publish_ms = round(max(0.0, (time.perf_counter() - t_vec_pub_start) * 1000.0), 3)

    # Deterministic lossless v2 structural blocks, sections, heading-path chunks, identifiers,
    # and atomic staged activation so lifecycle_status='INDEXED' never commits with NULL build_id.
    if has_v2_build:
        try:
            await runner._publish_deterministic_v2_build(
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
            # Promote staged v1 points only after v2 parity succeeds
            v1_indexed_points = [
                VectorPoint(
                    item_id=pt.item_id,
                    item_version_id=pt.item_version_id,
                    workspace_id=pt.workspace_id,
                    user_id=pt.user_id,
                    vector_role=pt.vector_role,
                    chunk_index=pt.chunk_index,
                    vector=pt.vector,
                    status="INDEXED",
                    point_id=pt.point_id,
                    payload=pt.payload,
                )
                for pt in vector_points
            ]
            if v1_indexed_points:
                await runner._vector_store.upsert_version_points(points=v1_indexed_points)
        except Exception:
            with contextlib.suppress(Exception):
                await runner._memory_repo.fail_staged_item_version(
                    item_id=published_item_id,
                    item_version_id=published_version_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    now=runner._now_fn(),
                )
            raise

    async with runner._transaction() as conn:
        if conn is not None:
            await acquire_workspace_lock(conn, workspace_id, user_id)
        for sup_id in extra_superseded_ids:
            await runner._memory_repo.mark_item_superseded(
                item_id=sup_id,
                workspace_id=workspace_id,
                user_id=user_id,
                now=now,
                conn=conn,
            )
        await runner._ingest_repo.mark_indexed(
            ingest_id=ingest_id,
            item_id=published_item_id,
            item_version_id=published_version_id,
            now=now,
            conn=conn,
        )

        await runner._audit_repo.append_event(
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
            await runner._vector_store.reconcile_item_vectors(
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
            await runner._vector_store.delete_item_vectors(
                workspace_id=workspace_id,
                user_id=user_id,
                item_id=sup_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Superseded item cleanup failed (%s)", exc.__class__.__name__)
            cleanup_failures.append(str(sup_id))

    if cleanup_failures:
        await runner._job_repo.enqueue_job(
            workspace_id=workspace_id,
            user_id=user_id,
            job_type="REBUILD_VECTORS",
            ingest_id=ingest_id,
            payload={"item_ids": list(dict.fromkeys(cleanup_failures))},
            now=runner._now_fn(),
        )

    return "INDEXED"


async def _publish_deterministic_v2_build(
    runner: KnowledgeWorkerRunner,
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
    assert runner._evidence_repo is not None and runner._pool is not None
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
        target_tokens=runner._cfg.CHUNK_TARGET_TOKENS,
        hard_max_tokens=runner._cfg.CHUNK_HARD_MAX_TOKENS,
        overlap_tokens=runner._cfg.CHUNK_OVERLAP_TOKENS,
    )
    chunking_res = v2_chunker.chunk_document(parsed_doc)
    fp = embedding_fingerprint_from_settings(runner._cfg)

    # 1. Create immutable source revision & structural blocks first so manifest references its ID
    src_rev = await runner._evidence_repo.create_source_revision(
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
    await runner._evidence_repo.record_memory_version_sources(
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
        await runner._evidence_repo.insert_blocks(
            source_revision_id=source_revision_id,
            workspace_id=workspace_id,
            user_id=user_id,
            blocks=block_dicts,
            now=now,
        )

    config_payload = json.dumps(
        {
            "chunk_target_tokens": runner._cfg.CHUNK_TARGET_TOKENS,
            "chunk_hard_max_tokens": runner._cfg.CHUNK_HARD_MAX_TOKENS,
            "chunk_overlap_tokens": runner._cfg.CHUNK_OVERLAP_TOKENS,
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
        model_versions={"embedding": runner._cfg.EMBEDDING_MODEL},
        embedding_dimension=runner._cfg.EMBEDDING_DIMENSION,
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
    v2_chunk_vectors = await runner._embed_batched(retrieval_texts) if retrieval_texts else []
    if len(v2_chunk_vectors) != len(artifacts):
        raise RuntimeError(
            f"v2 embedding count mismatch: got {len(v2_chunk_vectors)} for {len(artifacts)} chunks."
        )

    # 4. Stage build, insert chunks/identifiers, upsert Qdrant points, validate parity, and activate
    build_row = await runner._evidence_repo.create_index_build(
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
    await runner._evidence_repo.transition_build_state(
        build_id=build_id,
        workspace_id=workspace_id,
        user_id=user_id,
        to_state="BUILDING",
        now=now,
    )

    # Create canonical knowledge_sections when sections_repo is wired so SourceRetriever
    # (ASSISTANT_PIPELINE_ENABLED=True) can resolve section_id for PUBLISH_MEMORY items too.
    sec_id_by_order: dict[int, Any] = {}
    sec_id_by_heading_path: dict[tuple[str, ...], Any] = {}
    sec_id_by_span: list[tuple[int, int, Any]] = []
    if getattr(runner, "_sections_repo", None) is not None:
        sec_build = build_sections_and_structural_units(
            combined_text,
            document_title=title or first_filename or None,
            file_extension=file_ext,
        )
        retained_secs = [
            {
                **s,
                "section_index": int(s["section_order"]),
                "parent_section_order": s.get("parent_section_index"),
            }
            for s in sorted(sec_build.sections, key=lambda item: int(item["section_order"]))
            if str(s.get("exact_text") or "").strip()
        ]
        if retained_secs:
            retained_order_set = {int(s["section_order"]) for s in retained_secs}
            for s in retained_secs:
                p_idx = s.get("parent_section_index")
                s["parent_section_order"] = (
                    int(p_idx)
                    if p_idx is not None and int(p_idx) in retained_order_set
                    else None
                )
            inserted_secs = await runner._sections_repo.insert_build_sections(
                build_id=build_id,
                item_id=item_id,
                item_version_id=item_version_id,
                source_revision_id=source_revision_id,
                workspace_id=workspace_id,
                user_id=user_id,
                sections=retained_secs,
            )
            for s_row in inserted_secs:
                sec_id_by_order[int(s_row["section_order"])] = s_row["id"]
                hp_key = tuple(str(h) for h in (s_row.get("heading_path") or ()))
                if hp_key and hp_key not in sec_id_by_heading_path:
                    sec_id_by_heading_path[hp_key] = s_row["id"]
                sec_id_by_span.append(
                    (int(s_row["char_start"]), int(s_row["char_end"]), s_row["id"])
                )

    suggested_tags = list(
        extract_deterministic_tags(
            combined_text,
            title=title,
            filename=first_filename or None,
        )
    )

    chunk_payloads: list[dict[str, Any]] = []
    v2_points: list[VectorPoint] = []
    chunk_sec_updates: list[tuple[int, Any]] = []
    for art, vec in zip(artifacts, v2_chunk_vectors):
        pid = make_v2_point_id(build_id, "chunk", source_revision_id, art.chunk_index)
        resolved_sec_id = sec_id_by_heading_path.get(tuple(str(h) for h in art.heading_path))
        if resolved_sec_id is None and art.source_spans and sec_id_by_span:
            sp_s = min(sp.start for sp in art.source_spans)
            sp_e = max(sp.end for sp in art.source_spans)
            for s_start, s_end, sid in sec_id_by_span:
                if s_end > sp_s and s_start < sp_e:
                    resolved_sec_id = sid
                    break
        if resolved_sec_id is None and sec_id_by_order:
            resolved_sec_id = sec_id_by_order.get(min(sec_id_by_order))
        if resolved_sec_id is not None:
            chunk_sec_updates.append((art.chunk_index, resolved_sec_id))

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
        point_payload: dict[str, Any] = {
            "build_id": str(build_id),
            "source_revision_id": str(source_revision_id),
            "section_heading_path": list(art.heading_path),
            "title": title,
            "tags": suggested_tags,
            "embedding_fingerprint": fp.generation_fingerprint,
        }
        if resolved_sec_id is not None:
            point_payload["section_id"] = str(resolved_sec_id)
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
                build_id=build_id,
                source_revision_id=source_revision_id,
                payload=point_payload,
            )
        )

    inserted_v2_chunks = await runner._evidence_repo.insert_build_chunks(
        build_id=build_id,
        workspace_id=workspace_id,
        user_id=user_id,
        chunks=chunk_payloads,
        now=now,
    )
    chunk_id_by_idx = {int(r["chunk_index"]): r["id"] for r in inserted_v2_chunks}
    if runner._pool is not None and chunk_sec_updates:
        async with runner._pool.acquire() as conn:
            await conn.executemany(
                """
                UPDATE knowledge_chunks
                SET section_id = $2
                WHERE id = $1 AND workspace_id = $3 AND user_id = $4;
                """,
                [
                    (
                        chunk_id_by_idx[c_idx],
                        sec_id,
                        uuid.UUID(str(workspace_id)),
                        uuid.UUID(str(user_id)),
                    )
                    for c_idx, sec_id in chunk_sec_updates
                    if c_idx in chunk_id_by_idx
                ],
            )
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
        await runner._evidence_repo.insert_chunk_identifiers(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            identifiers=ident_rows,
            now=now,
        )

    # Verify PG chunk count & span parity before Qdrant upsert & activation
    if len(inserted_v2_chunks) != len(artifacts):
        await runner._evidence_repo.transition_build_state(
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
        await runner._vector_store.upsert_version_points(points=v2_points)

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
