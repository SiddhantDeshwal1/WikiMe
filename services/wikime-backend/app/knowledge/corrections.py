"""Draft and memory correction revision submission workflows."""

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


async def _verify_draft_supersedes_targets(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    draft: dict[str, Any],
    supersedes_assertion_ids: Sequence[uuid.UUID],
) -> None:
    if not supersedes_assertion_ids:
        return
    try:
        if draft.get("item_id") is not None:
            try:
                await svc._evidence_repo.verify_supersedes_targets(
                    assertion_ids=supersedes_assertion_ids,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    allowed_item_id=draft["item_id"],
                    conn=conn,
                )
            except LookupError:
                if draft.get("source_revision_id") is None:
                    raise
                for target_id in supersedes_assertion_ids:
                    try:
                        await svc._evidence_repo.verify_supersedes_targets(
                            assertion_ids=[target_id],
                            workspace_id=auth.workspace_id,
                            user_id=auth.user_id,
                            allowed_item_id=draft["item_id"],
                            conn=conn,
                        )
                    except LookupError:
                        await svc._evidence_repo.verify_supersedes_targets(
                            assertion_ids=[target_id],
                            workspace_id=auth.workspace_id,
                            user_id=auth.user_id,
                            allowed_source_revision_ids=[draft["source_revision_id"]],
                            conn=conn,
                        )
        elif draft.get("source_revision_id") is not None:
            await svc._evidence_repo.verify_supersedes_targets(
                assertion_ids=supersedes_assertion_ids,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                allowed_source_revision_ids=[draft["source_revision_id"]],
                conn=conn,
            )
        else:
            raise LookupError("Target assertion not found.")
    except LookupError as exc:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="INVALID_SUPERSEDES_TARGET",
            detail=str(exc),
        ) from exc


async def submit_draft_correction(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    body: IngestCorrectionRequest,
    idempotency_key: str | None = None,
    request_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    req_hash = compute_request_hash(body.model_dump(mode="json"))
    now = svc._now()
    idem_scope = f"ingest_correction:{ingest_id}"
    normalized_supersedes = [
        str(aid) for aid in dict.fromkeys(body.supersedes_assertion_ids)
    ]

    replay_result: tuple[int, dict[str, Any]] | None = None
    resp_dict: dict[str, Any] | None = None
    try:
        async with conn.transaction():
            if idempotency_key:
                idem = await svc._idempotency_repo.get_or_reserve(
                    user_id=auth.user_id,
                    workspace_id=auth.workspace_id,
                    scope=idem_scope,
                    idempotency_key=idempotency_key,
                    request_hash=req_hash,
                    now=now,
                    conn=conn,
                )
                if idem.status == "replay" and idem.record is not None:
                    replay_result = (
                        int(idem.record["response_status"] or 202),
                        dict(idem.record["response_body"] or {}),
                    )
                elif idem.status == "conflict":
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="IDEMPOTENCY_KEY_CONFLICT",
                        detail="Idempotency-Key already used with a different correction payload.",
                    )
                elif idem.status == "in_progress":
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="IDEMPOTENCY_IN_PROGRESS",
                        detail="Correction for this Idempotency-Key is already in progress.",
                    )

            if replay_result is None:
                draft, conflicts, extracted_text = await svc._load_draft_with_context(
                    conn,
                    ingest_id=ingest_id,
                    auth=auth,
                )
                if draft["status"] != "AWAITING_REVIEW":
                    latest = await svc._draft_dto_from_context(
                        conn,
                        auth=auth,
                        draft=draft,
                        conflicts=conflicts,
                        extracted_text=extracted_text,
                    )
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="INVALID_DRAFT_STATUS",
                        detail=f"Cannot submit correction for draft in status {draft['status']}.",
                        extra={"latest_draft": latest.model_dump(mode="json")},
                    )
                if int(draft["review_revision"]) != body.review_revision:
                    latest = await svc._draft_dto_from_context(
                        conn,
                        auth=auth,
                        draft=draft,
                        conflicts=conflicts,
                        extracted_text=extracted_text,
                    )
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="REVIEW_REVISION_CONFLICT",
                        detail=(
                            f"Stale review_revision: expected {body.review_revision}, "
                            f"current {draft['review_revision']}."
                        ),
                        extra={"latest_draft": latest.model_dump(mode="json")},
                    )

                await svc._verify_draft_supersedes_targets(
                    conn,
                    auth=auth,
                    draft=draft,
                    supersedes_assertion_ids=body.supersedes_assertion_ids,
                )

                revision_metadata: dict[str, Any] = {
                    "request_id": request_id,
                    "review_revision": body.review_revision,
                }
                if draft.get("item_id") is not None:
                    revision_metadata["item_id"] = str(draft["item_id"])
                if draft.get("item_version_id") is not None:
                    revision_metadata["expected_version_id"] = str(draft["item_version_id"])

                new_rev = await svc._evidence_repo.create_user_correction_revision(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    ingest_id=ingest_id,
                    correction_text=body.text,
                    predecessor_revision_id=draft.get("source_revision_id"),
                    supersedes_assertion_ids=body.supersedes_assertion_ids,
                    metadata=revision_metadata,
                    now=now,
                    conn=conn,
                )
                updated = await svc._ingest_repo.apply_draft_correction(
                    ingest_id=ingest_id,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    expected_revision=body.review_revision,
                    new_source_revision_id=new_rev["id"],
                    now=now,
                    conn=conn,
                )
                job_payload: dict[str, Any] = {
                    "correction_source_revision_id": str(new_rev["id"]),
                    "supersedes_assertion_ids": normalized_supersedes,
                    "is_correction": True,
                }
                if updated.get("item_id") is not None:
                    job_payload["item_id"] = str(updated["item_id"])
                if updated.get("item_version_id") is not None:
                    job_payload["expected_version_id"] = str(updated["item_version_id"])

                job = await svc._job_repo.enqueue_job(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    job_type="PROCESS_UPLOAD",
                    ingest_id=ingest_id,
                    target_revision=int(updated["review_revision"]),
                    payload=job_payload,
                    now=now,
                    conn=conn,
                )
                await svc._audit_repo.append_event(
                    action="ingest.correction_submitted",
                    workspace_id=auth.workspace_id,
                    actor_id=auth.user_id,
                    resource_type="ingest_draft",
                    resource_id=str(ingest_id),
                    payload={
                        "job_id": str(job["id"]),
                        "source_revision_id": str(new_rev["id"]),
                        "predecessor_revision_id": (
                            str(draft["source_revision_id"])
                            if draft.get("source_revision_id") is not None
                            else None
                        ),
                        "review_revision": int(updated["review_revision"]),
                        "supersedes_assertion_ids": normalized_supersedes,
                    },
                    now=now,
                    conn=conn,
                )
                resp_dict = IngestCorrectionResponse(
                    ingest_id=ingest_id,
                    job_id=job["id"],
                    source_revision_id=new_rev["id"],
                    status=str(updated["status"]),
                    review_revision=int(updated["review_revision"]),
                    analysis_status="STALE",
                ).model_dump(mode="json")
                if idempotency_key:
                    await svc._idempotency_repo.store_response(
                        user_id=auth.user_id,
                        workspace_id=auth.workspace_id,
                        scope=idem_scope,
                        idempotency_key=idempotency_key,
                        response_status=status.HTTP_202_ACCEPTED,
                        response_body=resp_dict,
                        conn=conn,
                    )
    except RevisionConflictError as exc:
        latest_dto = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="REVIEW_REVISION_CONFLICT",
            detail=str(exc),
            extra={"latest_draft": latest_dto.model_dump(mode="json")},
        ) from exc
    except InvalidDraftTransitionError as exc:
        latest_dto = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="INVALID_DRAFT_STATUS",
            detail=str(exc),
            extra={"latest_draft": latest_dto.model_dump(mode="json")},
        ) from exc

    if replay_result is not None:
        return replay_result
    await svc._notify_worker(svc._cfg)
    assert resp_dict is not None
    return status.HTTP_202_ACCEPTED, resp_dict


async def submit_memory_correction(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    item_id: uuid.UUID,
    body: MemoryCorrectionRequest,
    idempotency_key: str | None = None,
    request_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    req_hash = compute_request_hash(body.model_dump(mode="json"))
    now = svc._now()
    idem_scope = f"memory_correction:{item_id}"
    normalized_supersedes = [
        str(aid) for aid in dict.fromkeys(body.supersedes_assertion_ids)
    ]

    replay_result: tuple[int, dict[str, Any]] | None = None
    resp_dict: dict[str, Any] | None = None
    async with conn.transaction():
        if idempotency_key:
            idem = await svc._idempotency_repo.get_or_reserve(
                user_id=auth.user_id,
                workspace_id=auth.workspace_id,
                scope=idem_scope,
                idempotency_key=idempotency_key,
                request_hash=req_hash,
                now=now,
                conn=conn,
            )
            if idem.status == "replay" and idem.record is not None:
                replay_result = (
                    int(idem.record["response_status"] or 202),
                    dict(idem.record["response_body"] or {}),
                )
            elif idem.status == "conflict":
                raise ApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    detail="Idempotency-Key already used with a different memory correction payload.",
                )
            elif idem.status == "in_progress":
                raise ApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="IDEMPOTENCY_IN_PROGRESS",
                    detail="Memory correction for this Idempotency-Key is already in progress.",
                )

        if replay_result is None:
            memory = await svc._memory_repo.get_memory_detail(
                item_id=item_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                conn=conn,
            )
            if memory is None or memory.get("lifecycle_status") != "INDEXED":
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="MEMORY_NOT_FOUND",
                    detail="Memory item not found.",
                )

            current_version_id = memory.get("current_version_id") or (
                (memory.get("version") or {}).get("id")
            )
            if current_version_id != body.expected_version_id:
                raise ApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="MEMORY_VERSION_CONFLICT",
                    detail=(
                        f"Memory version conflict: expected {body.expected_version_id}, "
                        f"current {current_version_id}."
                    ),
                    extra={
                        "expected_version_id": str(body.expected_version_id),
                        "current_version_id": (
                            str(current_version_id) if current_version_id is not None else None
                        ),
                    },
                )

            if body.supersedes_assertion_ids:
                try:
                    await svc._evidence_repo.verify_supersedes_targets(
                        assertion_ids=body.supersedes_assertion_ids,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        allowed_item_id=item_id,
                        conn=conn,
                    )
                except LookupError as exc:
                    raise ApiError(
                        status_code=status.HTTP_404_NOT_FOUND,
                        code="INVALID_SUPERSEDES_TARGET",
                        detail=str(exc),
                    ) from exc

            pred_rev_id = await conn.fetchval(
                """
                SELECT mvs.source_revision_id
                FROM memory_version_sources mvs
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = mvs.source_revision_id
                 AND ksr.workspace_id = mvs.workspace_id
                 AND ksr.user_id = mvs.user_id
                WHERE mvs.item_version_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3
                  AND ksr.deleted_at IS NULL
                ORDER BY (mvs.source_role = 'primary') DESC, mvs.created_at DESC
                LIMIT 1;
                """,
                current_version_id,
                auth.workspace_id,
                auth.user_id,
            )

            rev = await svc._evidence_repo.create_user_correction_revision(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                ingest_id=None,
                correction_text=body.text,
                predecessor_revision_id=pred_rev_id,
                supersedes_assertion_ids=body.supersedes_assertion_ids,
                metadata={
                    "expected_version_id": str(body.expected_version_id),
                    "item_id": str(item_id),
                    "request_id": request_id,
                },
                now=now,
                conn=conn,
            )

            draft_title = (
                body.title.strip()
                if body.title is not None and body.title.strip()
                else memory.get("title")
            )
            draft = await svc._ingest_repo.create_correction_draft(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                item_id=item_id,
                item_version_id=body.expected_version_id,
                source_revision_id=rev["id"],
                raw_text_input=body.text,
                title=draft_title,
                now=now,
                conn=conn,
            )

            job = await svc._job_repo.enqueue_job(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                job_type="PROCESS_UPLOAD",
                ingest_id=draft["id"],
                target_revision=int(draft["review_revision"]),
                payload={
                    "expected_version_id": str(body.expected_version_id),
                    "item_id": str(item_id),
                    "correction_source_revision_id": str(rev["id"]),
                    "supersedes_assertion_ids": normalized_supersedes,
                    "is_correction": True,
                },
                now=now,
                conn=conn,
            )
            await svc._audit_repo.append_event(
                action="memory.correction_opened",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="memory_item",
                resource_id=str(item_id),
                payload={
                    "ingest_id": str(draft["id"]),
                    "job_id": str(job["id"]),
                    "expected_version_id": str(body.expected_version_id),
                    "source_revision_id": str(rev["id"]),
                    "supersedes_assertion_ids": normalized_supersedes,
                },
                now=now,
                conn=conn,
            )

            resp_dict = MemoryCorrectionResponse(
                ingest_id=draft["id"],
                job_id=job["id"],
                item_id=item_id,
                expected_version_id=body.expected_version_id,
                source_revision_id=rev["id"],
                status=str(draft["status"]),
                review_revision=int(draft["review_revision"]),
                analysis_status="STALE",
            ).model_dump(mode="json")

            if idempotency_key:
                await svc._idempotency_repo.store_response(
                    user_id=auth.user_id,
                    workspace_id=auth.workspace_id,
                    scope=idem_scope,
                    idempotency_key=idempotency_key,
                    response_status=status.HTTP_202_ACCEPTED,
                    response_body=resp_dict,
                    conn=conn,
                )

    if replay_result is not None:
        return replay_result
    await svc._notify_worker(svc._cfg)
    assert resp_dict is not None
    return status.HTTP_202_ACCEPTED, resp_dict
