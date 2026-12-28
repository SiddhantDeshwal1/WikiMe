"""Ingestion submission (single & batch) and idempotency reservation release."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import asyncpg
from fastapi import status
from wikime_db import QdrantVectorStore, VectorIndex, acquire_workspace_lock
from wikime_db.repositories import (
    AuditRepository,
    ConflictRepository,
    ConversationRepository,
    IdempotencyRepository,
    IngestRepository,
    InvalidDraftTransitionError,
    JobRepository,
    KnowledgeEvidenceRepository,
    KnowledgeSectionsRepository,
    KnowledgeTagSyncRepository,
    KnowledgeUnitsRepository,
    MemoryRepository,
    RevisionConflictError,
    compute_request_hash,
)
from wikime_db.repositories._base import decode_jsonb, encode_jsonb
from wikime_db.tags import InvalidTagError, normalize_tags

from app import wake
from app.ai_client import AiClientProtocol, AiServiceError
from app.auth.deps import ApiError, AuthContext
from app.config import Settings, get_settings
from app.knowledge.schemas import (
    AssertionPreviewDTO,
    ConfirmIngestRequest,
    ConflictResolveRequest,
    ConflictResolveResponse,
    DeadReportDTO,
    EvidenceAssertionSummaryDTO,
    EvidenceExcerptDTO,
    EvidenceInspectionResponse,
    IngestAssertionListResponse,
    IngestBatchSubmitResponse,
    IngestConflictDTO,
    IngestCorrectionRequest,
    IngestCorrectionResponse,
    IngestDraftDTO,
    IngestFailureDTO,
    IngestSourceDTO,
    IngestSubmitResponse,
    KnowledgeUnitDTO,
    MemoryCorrectionRequest,
    MemoryCorrectionResponse,
    MemoryDetailDTO,
    MemorySummaryDTO,
    MemoryTagsResponse,
    PatchIngestRequest,
    RejectedFileDTO,
    SearchResultDTO,
    SourceAffectedMemoryDTO,
    SourceDeleteResponse,
    UnitDecisionRequest,
    UnitDecisionResponse,
    UnitListResponse,
    project_ingest_display,
)
from app.knowledge.storage import (
    StagedUploadFile,
    build_pasted_text_source_record,
    delete_staged_files,
    normalize_text_hash,
    resolve_source_path,
    validate_pasted_text_limit,
)

from app.knowledge.mappers import (
    _assertion_to_dto,
    _build_extraction_warnings,
    _build_text_preview,
    _compute_analysis_status,
    _conflict_to_dto,
    _draft_to_dto,
    _parse_optional_uuid,
    _source_to_dto,
    _unit_row_to_dto,
)

if TYPE_CHECKING:
    from app.knowledge.service import IngestService

logger = logging.getLogger(__name__)


async def submit_ingest(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    text: str | None,
    title: str | None,
    staged_files: list[StagedUploadFile],
    idempotency_key: str | None,
    conversation_id: uuid.UUID | None = None,
    chat_origin: bool = False,
) -> tuple[int, dict[str, Any]]:
    cleaned_text = (text or "").strip() or None
    cleaned_title = (title or "").strip() or None
    staged_keys = [f.storage_key for f in staged_files]

    try:
        validate_pasted_text_limit(text, max_chars=svc._cfg.MAX_SOURCE_CHARS)
    except Exception:
        await asyncio.to_thread(
            delete_staged_files,
            svc._cfg.UPLOAD_STORAGE_ROOT,
            staged_keys,
        )
        raise

    if cleaned_text is None and not staged_files:
        await asyncio.to_thread(
            delete_staged_files,
            svc._cfg.UPLOAD_STORAGE_ROOT,
            staged_keys,
        )
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="EMPTY_INGEST",
            detail="Provide non-empty text or at least one supported file.",
        )

    sources_payload: list[dict[str, Any]] = []
    if cleaned_text is not None:
        sources_payload.append(build_pasted_text_source_record(cleaned_text))
    for staged in staged_files:
        ext_meta: dict[str, Any] = {}
        if staged.source_extension is not None:
            ext_meta["source_extension"] = staged.source_extension
        if staged.language is not None:
            ext_meta["language"] = staged.language
        sources_payload.append(
            {
                "source_kind": "file",
                "original_filename": staged.original_filename,
                "declared_mime": staged.declared_mime,
                "detected_mime": staged.detected_mime,
                "byte_size": staged.byte_size,
                "sha256_hash": staged.sha256_hash,
                "storage_key": staged.storage_key,
                "extraction_status": "PENDING",
                "extraction_metadata": ext_meta,
            }
        )

    req_hash = compute_request_hash(
        {
            "text": cleaned_text or "",
            "title": cleaned_title or "",
            "conversation_id": str(conversation_id) if conversation_id else "",
            "chat_origin": bool(chat_origin),
            "files": [
                {
                    "name": f.original_filename,
                    "sha256": f.sha256_hash,
                    "size": f.byte_size,
                }
                for f in staged_files
            ],
        }
    )

    now = svc._now()
    replay_result: tuple[int, dict[str, Any]] | None = None
    response_obj: dict[str, Any] | None = None
    conv_repo = ConversationRepository()
    try:
        async with conn.transaction():
            if idempotency_key:
                idem = await svc._idempotency_repo.get_or_reserve(
                    user_id=auth.user_id,
                    workspace_id=auth.workspace_id,
                    scope="ingest_submit",
                    idempotency_key=idempotency_key,
                    request_hash=req_hash,
                    now=now,
                    conn=conn,
                )
                if idem.status == "replay" and idem.record is not None:
                    delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                    replay_result = (
                        int(idem.record["response_status"] or 202),
                        dict(idem.record["response_body"] or {}),
                    )
                elif idem.status == "conflict":
                    delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="IDEMPOTENCY_KEY_CONFLICT",
                        detail="Idempotency-Key already used with a different payload.",
                    )
                elif idem.status == "in_progress":
                    delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="IDEMPOTENCY_IN_PROGRESS",
                        detail="A matching ingest request is already in progress.",
                    )

            if replay_result is None:
                resolved_conv_id: uuid.UUID | None = conversation_id
                if resolved_conv_id is not None:
                    existing_conv = await conv_repo.get_conversation(
                        conversation_id=resolved_conv_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        conn=conn,
                    )
                    if existing_conv is None:
                        raise ApiError(
                            status_code=status.HTTP_404_NOT_FOUND,
                            code="CONVERSATION_NOT_FOUND",
                            detail="Conversation not found.",
                        )
                elif chat_origin:
                    first_filename = (
                        staged_files[0].original_filename if staged_files else None
                    )
                    conv_title = (
                        cleaned_title
                        or first_filename
                        or (cleaned_text[:80] if cleaned_text else None)
                        or "Uploaded files"
                    )
                    created_conv = await conv_repo.create_conversation(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        title=conv_title,
                        now=now,
                        conn=conn,
                    )
                    resolved_conv_id = created_conv["id"]

                draft = await svc._ingest_repo.create_draft(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    raw_text_input=cleaned_text,
                    sources=sources_payload,
                    conversation_id=resolved_conv_id,
                    now=now,
                    conn=conn,
                )
                if cleaned_title is not None:
                    await conn.execute(
                        "UPDATE ingest_drafts SET proposed_title = $2 WHERE id = $1;",
                        draft["id"],
                        cleaned_title,
                    )

                if resolved_conv_id is not None:
                    await conv_repo.append_message(
                        conversation_id=resolved_conv_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        role="assistant",
                        content="",
                        status="completed",
                        retrieval_metadata={
                            "interaction_kind": "upload",
                            "ingest_id": str(draft["id"]),
                        },
                        now=now,
                        conn=conn,
                    )

                job = await svc._job_repo.enqueue_job(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    job_type="PROCESS_UPLOAD",
                    ingest_id=draft["id"],
                    target_revision=1,
                    payload={
                        "title": cleaned_title,
                        "source_count": len(sources_payload),
                    },
                    now=now,
                    conn=conn,
                )
                await svc._audit_repo.append_event(
                    action="ingest.created",
                    workspace_id=auth.workspace_id,
                    actor_id=auth.user_id,
                    resource_type="ingest_draft",
                    resource_id=str(draft["id"]),
                    payload={
                        "job_id": str(job["id"]),
                        "source_count": len(sources_payload),
                        "conversation_id": (
                            str(resolved_conv_id) if resolved_conv_id else None
                        ),
                    },
                    now=now,
                    conn=conn,
                )

                display_stage, display_message, can_review, can_retry = (
                    project_ingest_display("QUEUED")
                )
                response_obj = IngestSubmitResponse(
                    ingest_id=draft["id"],
                    job_id=job["id"],
                    status="QUEUED",
                    review_revision=1,
                    display_stage=display_stage,
                    display_message=display_message,
                    can_review=can_review,
                    can_retry=can_retry,
                    conversation_id=resolved_conv_id,
                    chat_id=resolved_conv_id.hex if resolved_conv_id else None,
                ).model_dump(mode="json")

                if idempotency_key:
                    await svc._idempotency_repo.store_response(
                        user_id=auth.user_id,
                        workspace_id=auth.workspace_id,
                        scope="ingest_submit",
                        idempotency_key=idempotency_key,
                        response_status=status.HTTP_202_ACCEPTED,
                        response_body=response_obj,
                        conn=conn,
                    )
    except Exception:
        delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
        raise

    if replay_result is not None:
        return replay_result
    await svc._notify_worker(svc._cfg)
    assert response_obj is not None
    return status.HTTP_202_ACCEPTED, response_obj


async def submit_ingest_batch(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    text: str | None,
    title: str | None,
    staged_files: list[StagedUploadFile],
    rejected_files: Sequence[Mapping[str, Any]] = (),
    idempotency_key: str | None,
    conversation_id: uuid.UUID | None = None,
    chat_origin: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Create one batch with an independent draft, source row, and INGEST_SOURCE_INDEX job per source."""
    cleaned_text = (text or "").strip() or None
    cleaned_title = (title or "").strip() or None
    staged_keys = [f.storage_key for f in staged_files]
    normalized_rejected = [
        RejectedFileDTO(
            filename=str(rf.get("filename") or ""),
            code=str(rf.get("code") or "REJECTED"),
            message=str(rf.get("message") or "File was rejected."),
        )
        for rf in rejected_files
    ]
    rejected_dicts = [rf.model_dump(mode="json") for rf in normalized_rejected]

    try:
        validate_pasted_text_limit(text, max_chars=svc._cfg.MAX_SOURCE_CHARS)
    except Exception:
        await asyncio.to_thread(
            delete_staged_files,
            svc._cfg.UPLOAD_STORAGE_ROOT,
            staged_keys,
        )
        raise

    if cleaned_text is None and not staged_files:
        await asyncio.to_thread(
            delete_staged_files,
            svc._cfg.UPLOAD_STORAGE_ROOT,
            staged_keys,
        )
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="EMPTY_INGEST",
            detail="Provide non-empty text or at least one supported file.",
        )

    batch_sources: list[dict[str, Any]] = []
    if cleaned_text is not None:
        pasted_rec = build_pasted_text_source_record(cleaned_text)
        pasted_rec["raw_text_input"] = cleaned_text
        batch_sources.append(pasted_rec)
    for staged in staged_files:
        ext_meta: dict[str, Any] = {}
        if staged.source_extension is not None:
            ext_meta["source_extension"] = staged.source_extension
        if staged.language is not None:
            ext_meta["language"] = staged.language
        batch_sources.append(
            {
                "source_kind": "file",
                "raw_text_input": None,
                "original_filename": staged.original_filename,
                "declared_mime": staged.declared_mime,
                "detected_mime": staged.detected_mime,
                "byte_size": staged.byte_size,
                "sha256_hash": staged.sha256_hash,
                "storage_key": staged.storage_key,
                "extraction_status": "PENDING",
                "extraction_metadata": ext_meta,
            }
        )

    req_hash = compute_request_hash(
        {
            "mode": "batch",
            "text": cleaned_text or "",
            "title": cleaned_title or "",
            "conversation_id": str(conversation_id) if conversation_id else "",
            "chat_origin": bool(chat_origin),
            "files": [
                {
                    "name": f.original_filename,
                    "sha256": f.sha256_hash,
                    "size": f.byte_size,
                }
                for f in staged_files
            ],
            "rejected_files": rejected_dicts,
        }
    )

    now = svc._now()
    replay_result: tuple[int, dict[str, Any]] | None = None
    response_obj: dict[str, Any] | None = None
    conv_repo = ConversationRepository()
    try:
        async with conn.transaction():
            if idempotency_key:
                idem = await svc._idempotency_repo.get_or_reserve(
                    user_id=auth.user_id,
                    workspace_id=auth.workspace_id,
                    scope="ingest_submit",
                    idempotency_key=idempotency_key,
                    request_hash=req_hash,
                    now=now,
                    conn=conn,
                )
                if idem.status == "replay" and idem.record is not None:
                    delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                    replay_result = (
                        int(idem.record["response_status"] or 202),
                        dict(idem.record["response_body"] or {}),
                    )
                elif idem.status == "conflict":
                    delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="IDEMPOTENCY_KEY_CONFLICT",
                        detail="Idempotency-Key already used with a different payload.",
                    )
                elif idem.status == "in_progress":
                    delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="IDEMPOTENCY_IN_PROGRESS",
                        detail="A matching ingest request is already in progress.",
                    )

            if replay_result is None:
                resolved_conv_id: uuid.UUID | None = conversation_id
                if resolved_conv_id is not None:
                    existing_conv = await conv_repo.get_conversation(
                        conversation_id=resolved_conv_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        conn=conn,
                    )
                    if existing_conv is None:
                        raise ApiError(
                            status_code=status.HTTP_404_NOT_FOUND,
                            code="CONVERSATION_NOT_FOUND",
                            detail="Conversation not found.",
                        )
                elif chat_origin:
                    first_filename = (
                        staged_files[0].original_filename if staged_files else None
                    )
                    conv_title = (
                        cleaned_title
                        or first_filename
                        or (cleaned_text[:80] if cleaned_text else None)
                        or "Uploaded files"
                    )
                    created_conv = await conv_repo.create_conversation(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        title=conv_title,
                        now=now,
                        conn=conn,
                    )
                    resolved_conv_id = created_conv["id"]

                batch_result = await svc._ingest_repo.create_batch_with_separate_sources(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    sources=batch_sources,
                    conversation_id=resolved_conv_id,
                    rejected_files=rejected_dicts,
                    now=now,
                    conn=conn,
                )
                batch_id: uuid.UUID = batch_result["batch_id"]
                drafts: list[dict[str, Any]] = batch_result["drafts"]

                display_stage, display_message, can_review, can_retry = (
                    project_ingest_display("QUEUED")
                )
                items: list[IngestSubmitResponse] = []
                for idx, draft in enumerate(drafts):
                    src_list = draft.get("sources") or []
                    src_kind = str(
                        src_list[0].get("source_kind")
                        if src_list
                        else ("pasted_text" if draft.get("raw_text_input") else "file")
                    )
                    draft_title: str | None = None
                    if cleaned_title is not None and (
                        (cleaned_text is not None and idx == 0) or len(drafts) == 1
                    ):
                        draft_title = cleaned_title
                        await conn.execute(
                            "UPDATE ingest_drafts SET proposed_title = $2 WHERE id = $1;",
                            draft["id"],
                            draft_title,
                        )

                    if resolved_conv_id is not None:
                        await conv_repo.append_message(
                            conversation_id=resolved_conv_id,
                            workspace_id=auth.workspace_id,
                            user_id=auth.user_id,
                            role="assistant",
                            content="",
                            status="completed",
                            retrieval_metadata={
                                "interaction_kind": "upload",
                                "ingest_id": str(draft["id"]),
                                "batch_id": str(batch_id),
                            },
                            now=now,
                            conn=conn,
                        )

                    job = await svc._job_repo.enqueue_job(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        job_type="INGEST_SOURCE_INDEX",
                        ingest_id=draft["id"],
                        target_revision=1,
                        payload={
                            "batch_id": str(batch_id),
                            "title": draft_title,
                            "source_count": 1,
                            "source_kind": src_kind,
                        },
                        now=now,
                        conn=conn,
                    )
                    await svc._audit_repo.append_event(
                        action="ingest.created",
                        workspace_id=auth.workspace_id,
                        actor_id=auth.user_id,
                        resource_type="ingest_draft",
                        resource_id=str(draft["id"]),
                        payload={
                            "batch_id": str(batch_id),
                            "job_id": str(job["id"]),
                            "job_type": "INGEST_SOURCE_INDEX",
                            "source_count": 1,
                            "source_kind": src_kind,
                            "conversation_id": (
                                str(resolved_conv_id) if resolved_conv_id else None
                            ),
                        },
                        now=now,
                        conn=conn,
                    )
                    items.append(
                        IngestSubmitResponse(
                            ingest_id=draft["id"],
                            job_id=job["id"],
                            status="QUEUED",
                            review_revision=1,
                            display_stage=display_stage,
                            display_message=display_message,
                            can_review=can_review,
                            can_retry=can_retry,
                            conversation_id=resolved_conv_id,
                            chat_id=resolved_conv_id.hex if resolved_conv_id else None,
                            source_kind=src_kind,
                            source_filename=(
                                str(src_list[0]["original_filename"])
                                if src_list and src_list[0].get("original_filename")
                                else None
                            ),
                            source_byte_size=(
                                int(src_list[0]["byte_size"])
                                if src_list and src_list[0].get("byte_size") is not None
                                else None
                            ),
                        )
                    )

                response_obj = IngestBatchSubmitResponse(
                    batch_id=batch_id,
                    items=items,
                    rejected_files=normalized_rejected,
                ).model_dump(mode="json")

                if idempotency_key:
                    await svc._idempotency_repo.store_response(
                        user_id=auth.user_id,
                        workspace_id=auth.workspace_id,
                        scope="ingest_submit",
                        idempotency_key=idempotency_key,
                        response_status=status.HTTP_202_ACCEPTED,
                        response_body=response_obj,
                        conn=conn,
                    )
    except Exception:
        delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
        raise

    if replay_result is not None:
        return replay_result
    await svc._notify_worker(svc._cfg)
    assert response_obj is not None
    return status.HTTP_202_ACCEPTED, response_obj


async def _release_idempotency_reservation(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    scope: str,
    idempotency_key: str,
) -> None:
    """Delete an uncommitted idempotency reservation so failed requests can be retried."""
    try:
        await conn.execute(
            """
            DELETE FROM api_idempotency_keys
            WHERE user_id = $1
              AND workspace_id = $2
              AND scope = $3
              AND idempotency_key = $4
              AND response_status IS NULL;
            """,
            auth.user_id,
            auth.workspace_id,
            scope,
            idempotency_key,
        )
    except Exception:
        logger.warning(
            "Failed to release idempotency reservation scope=%s",
            scope,
            exc_info=True,
        )
