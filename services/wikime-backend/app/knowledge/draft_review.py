"""Draft context loading, listing, editing, assertions, units, discard, and retry."""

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
    _UNVERIFIED_ASSERTION_STATUSES,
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


async def _load_draft_with_context(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    ingest_id: uuid.UUID,
    auth: AuthContext,
) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    draft = await svc._ingest_repo.get_draft(
        ingest_id=ingest_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if draft is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="INGEST_NOT_FOUND",
            detail="Ingest draft not found.",
        )
    conflicts = await svc._conflict_repo.list_conflicts(
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        ingest_id=ingest_id,
        status=None,
        conn=conn,
    )
    extracted_text: str | None = None
    if draft.get("item_version_id") is not None:
        extracted_text = await conn.fetchval(
            "SELECT extracted_text FROM item_versions WHERE id = $1;",
            draft["item_version_id"],
        )
    if draft.get("source_revision_id") is not None:
        rev_deleted_at = await conn.fetchval(
            """
            SELECT deleted_at
            FROM knowledge_source_revisions
            WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
            """,
            draft["source_revision_id"],
            auth.workspace_id,
            auth.user_id,
        )
        if rev_deleted_at is not None:
            extracted_text = None
            draft = dict(draft)
            draft["raw_text_input"] = None
            sanitized_sources = []
            for src in draft.get("sources") or []:
                src_copy = dict(src)
                meta = dict(src_copy.get("extraction_metadata") or {})
                meta.pop("text_preview", None)
                src_copy["extraction_metadata"] = meta
                sanitized_sources.append(src_copy)
            draft["sources"] = sanitized_sources
    return draft, conflicts, extracted_text


async def _load_draft_assertion_summary(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    draft: dict[str, Any],
    auth: AuthContext,
) -> tuple[list[AssertionPreviewDTO], int, list[dict[str, Any]]]:
    source_revision_id = draft.get("source_revision_id")
    if source_revision_id is None:
        return [], 0, []
    rows, total_count = await svc._evidence_repo.list_assertions_for_source_revision(
        source_revision_id=source_revision_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        limit=10,
        offset=0,
        conn=conn,
    )
    previews = [_assertion_to_dto(row) for row in rows]
    if total_count > len(previews):
        unverified_rows, _ = await svc._evidence_repo.list_assertions_for_source_revision(
            source_revision_id=source_revision_id,
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            limit=100,
            offset=0,
            verification_statuses=_UNVERIFIED_ASSERTION_STATUSES,
            conn=conn,
        )
        extraction_warnings = _build_extraction_warnings(
            [_assertion_to_dto(row) for row in unverified_rows]
        )
    else:
        extraction_warnings = _build_extraction_warnings(previews)
    return previews, total_count, extraction_warnings


async def _draft_dto_from_context(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    draft: dict[str, Any],
    conflicts: Sequence[dict[str, Any]],
    extracted_text: str | None,
) -> IngestDraftDTO:
    previews, total_count, extraction_warnings = await svc._load_draft_assertion_summary(
        conn,
        draft=draft,
        auth=auth,
    )
    return _draft_to_dto(
        draft,
        conflicts,
        extracted_text=extracted_text,
        assertion_previews=previews,
        total_assertions_count=total_count,
        extraction_warnings=extraction_warnings,
    )


async def _build_draft_dto(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    ingest_id: uuid.UUID,
    auth: AuthContext,
) -> IngestDraftDTO:
    draft, conflicts, extracted_text = await svc._load_draft_with_context(
        conn,
        ingest_id=ingest_id,
        auth=auth,
    )
    return await svc._draft_dto_from_context(
        conn,
        auth=auth,
        draft=draft,
        conflicts=conflicts,
        extracted_text=extracted_text,
    )


async def list_drafts(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    status_filter: str = "active",
    conversation_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[IngestDraftDTO]:
    if status_filter not in {"active", "failed", "all"}:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_STATUS_FILTER",
            detail="status must be one of: active, failed, all.",
        )
    drafts = await svc._ingest_repo.list_drafts(
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        status_filter=status_filter,
        conversation_id=conversation_id,
        limit=limit,
        offset=offset,
        conn=conn,
    )
    if not drafts:
        return []

    all_conflicts = await svc._conflict_repo.list_conflicts(
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        status=None,
        conn=conn,
    )
    by_ingest: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for conflict in all_conflicts:
        by_ingest.setdefault(conflict["ingest_id"], []).append(conflict)

    return [
        _draft_to_dto(d, by_ingest.get(d["id"], []))
        for d in drafts
    ]


async def get_draft(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
) -> IngestDraftDTO:
    return await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)


async def list_draft_assertions(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
) -> IngestAssertionListResponse:
    draft = await svc._ingest_repo.get_draft(
        ingest_id=ingest_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if draft is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="INGEST_NOT_FOUND",
            detail="Ingest draft not found.",
        )
    source_revision_id = draft.get("source_revision_id")
    if source_revision_id is None:
        return IngestAssertionListResponse(
            ingest_id=ingest_id,
            source_revision_id=None,
            items=[],
            total=0,
            limit=limit,
            offset=offset,
        )
    rows, total = await svc._evidence_repo.list_assertions_for_source_revision(
        source_revision_id=source_revision_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        limit=limit,
        offset=offset,
        conn=conn,
    )
    return IngestAssertionListResponse(
        ingest_id=ingest_id,
        source_revision_id=source_revision_id,
        items=[_assertion_to_dto(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


async def patch_draft(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    body: PatchIngestRequest,
    request_id: str | None = None,
) -> IngestDraftDTO:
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
            detail=f"Cannot edit draft in status {draft['status']}.",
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

    is_v2_draft = (
        svc._cfg.is_accuracy_v2_enabled_for_workspace(auth.workspace_id)
        or draft.get("source_revision_id") is not None
    )
    if is_v2_draft and body.claims is not None:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="FACTUAL_CLAIMS_READ_ONLY",
            detail=(
                "Factual assertions on v2 drafts cannot be mutated via arbitrary "
                f"claims[]. Submit explicit corrections to POST /api/v1/ingest/{ingest_id}/corrections."
            ),
        )

    recheck_conflicts: list[dict[str, Any]] = []
    summary_edited = (
        body.summary is not None
        and body.summary.strip() != (draft.get("proposed_summary") or "").strip()
    )
    if summary_edited and body.summary and body.summary.strip():
        new_title = body.title if body.title is not None else (draft.get("proposed_title") or "")
        new_claims = body.claims if body.claims is not None else list(draft.get("proposed_claims") or [])
        try:
            recheck_res = await svc._ai_client.recheck_ingest(
                workspace_id=str(auth.workspace_id),
                user_id=str(auth.user_id),
                ingest_id=str(ingest_id),
                title=new_title,
                summary=body.summary,
                claims=new_claims,
                normalized_content_hash=normalize_text_hash(body.summary),
                analyzed_at=None,
                exclude_item_ids=[str(draft["item_id"])] if draft.get("item_id") else (),
                request_id=request_id,
            )
            recheck_conflicts = [
                c for c in (recheck_res.get("conflicts") or []) if isinstance(c, dict)
            ]
        except AiServiceError as exc:
            logger.warning("AI recheck on PATCH failed for %s: %s", ingest_id, exc.detail)

    now = svc._now()
    try:
        async with conn.transaction():
            updated = await svc._ingest_repo.update_draft_review(
                ingest_id=ingest_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                expected_revision=body.review_revision,
                title=body.title,
                summary=body.summary,
                topics=body.topics,
                entities=body.entities,
                claims=body.claims,
                now=now,
                conn=conn,
            )
            if body.tags is not None:
                try:
                    normalized_tags = normalize_tags(body.tags)
                except InvalidTagError as exc:
                    raise ApiError(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        code="INVALID_TAGS",
                        detail=str(exc),
                    ) from exc
                await conn.execute(
                    "UPDATE ingest_drafts SET suggested_tags = $2::text[] WHERE id = $1;",
                    ingest_id,
                    normalized_tags,
                )
            new_rev = int(updated["review_revision"])
            if summary_edited:
                if draft.get("source_revision_id") is not None:
                    await conn.execute(
                        """
                        UPDATE assertion_relationships ar
                        SET resolution_status = 'SUPERSEDED_BY_EDIT',
                            updated_at = $3
                        FROM knowledge_assertions ka
                        WHERE ka.id = ar.incoming_assertion_id
                          AND ka.source_revision_id = $1
                          AND ar.workspace_id = $4
                          AND ar.user_id = $5
                          AND ar.resolution_status = 'PENDING'
                          AND (ar.decision_revision IS NULL OR ar.decision_revision < $2);
                        """,
                        draft["source_revision_id"],
                        new_rev,
                        now,
                        auth.workspace_id,
                        auth.user_id,
                    )
                for c in recheck_conflicts:
                    existing_item_id = c.get("existing_item_id")
                    if not existing_item_id:
                        continue
                    await svc._conflict_repo.create_conflict(
                        ingest_id=ingest_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        existing_item_id=existing_item_id,
                        existing_version_id=c.get("existing_version_id"),
                        review_revision=new_rev,
                        conflict_scope="upload_review",
                        match_kind=str(c.get("match_kind") or "HIGH_SIMILARITY"),
                        similarity_score=float(c.get("similarity_score") or 0.90),
                        requires_resolution=bool(c.get("requires_resolution", True)),
                        claim_comparison=c.get("claim_comparison") or {},
                        now=now,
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

    return await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)


async def discard_draft(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    now = svc._now()
    storage_keys: list[str] = []

    try:
        async with conn.transaction():
            draft = await svc._ingest_repo.get_draft(
                ingest_id=ingest_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                conn=conn,
            )
            if draft is None:
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="INGEST_NOT_FOUND",
                    detail="Ingest draft not found.",
                )
            storage_keys = [
                str(s["storage_key"])
                for s in (draft.get("sources") or [])
                if s.get("storage_key")
            ]

            await svc._ingest_repo.discard_draft(
                ingest_id=ingest_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                expected_revision=expected_revision,
                now=now,
                conn=conn,
            )
            await svc._job_repo.cancel_jobs_for_ingest(
                ingest_id=ingest_id,
                now=now,
                conn=conn,
            )
            await conn.execute(
                """
                UPDATE upload_sources
                SET deleted_at = $2
                WHERE ingest_id = $1 AND deleted_at IS NULL;
                """,
                ingest_id,
                now,
            )
            await svc._audit_repo.append_event(
                action="ingest.discarded",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="ingest_draft",
                resource_id=str(ingest_id),
                now=now,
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

    delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, storage_keys)
    return {"ingest_id": str(ingest_id), "status": "DISCARDED"}


async def retry_draft(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
) -> IngestDraftDTO:
    now = svc._now()
    try:
        async with conn.transaction():
            draft = await svc._ingest_repo.retry_draft(
                ingest_id=ingest_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                now=now,
                conn=conn,
            )
            await svc._job_repo.enqueue_job(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                job_type="PROCESS_UPLOAD",
                ingest_id=ingest_id,
                target_revision=int(draft["review_revision"]),
                payload={"retry": True},
                now=now,
                conn=conn,
            )
            await svc._audit_repo.append_event(
                action="ingest.retried",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="ingest_draft",
                resource_id=str(ingest_id),
                now=now,
                conn=conn,
            )
    except LookupError as exc:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="INGEST_NOT_FOUND",
            detail="Ingest draft not found.",
        ) from exc
    except InvalidDraftTransitionError as exc:
        latest_dto = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="INVALID_DRAFT_STATUS",
            detail=str(exc),
            extra={"latest_draft": latest_dto.model_dump(mode="json")},
        ) from exc

    await svc._notify_worker(svc._cfg)
    return await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)


async def list_draft_units(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    publication_state: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> UnitListResponse:
    draft = await svc._ingest_repo.get_draft(
        ingest_id=ingest_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if draft is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="INGEST_NOT_FOUND",
            detail="Ingest draft not found.",
        )

    rows, total = await svc._units_repo.list_units_for_draft(
        auth.workspace_id,
        auth.user_id,
        ingest_id,
        publication_state=publication_state,
        limit=limit,
        offset=offset,
        conn=conn,
    )
    return UnitListResponse(
        ingest_id=ingest_id,
        items=[svc._unit_row_to_dto(r) for r in rows],
        total=total,
    )


async def decide_draft_unit(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    unit_id: uuid.UUID,
    body: UnitDecisionRequest,
) -> UnitDecisionResponse:
    if body.action == "edit_correction" and not (body.corrected_text or "").strip():
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="INVALID_CORRECTION_TEXT",
            detail="corrected_text is required for edit_correction.",
        )
    now = svc._now()
    async with conn.transaction():
        draft = await svc._ingest_repo.get_draft(
            ingest_id=ingest_id,
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            conn=conn,
        )
        if draft is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="INGEST_NOT_FOUND",
                detail="Ingest draft not found.",
            )
        if (
            body.review_revision is not None
            and int(draft["review_revision"]) != body.review_revision
        ):
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail="Stale review_revision for unit decision.",
            )
        source_revision_id = draft.get("source_revision_id")
        item_id = draft.get("item_id")
        if source_revision_id is None and item_id is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="UNIT_NOT_FOUND",
                detail="Knowledge unit not found for this draft.",
            )
        if source_revision_id is not None:
            belongs = await conn.fetchval(
                """
                SELECT 1 FROM knowledge_units
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                  AND source_revision_id = $4;
                """,
                unit_id,
                auth.workspace_id,
                auth.user_id,
                source_revision_id,
            )
        else:
            belongs = await conn.fetchval(
                """
                SELECT 1 FROM knowledge_units
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                  AND item_id = $4;
                """,
                unit_id,
                auth.workspace_id,
                auth.user_id,
                item_id,
            )
        if belongs is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="UNIT_NOT_FOUND",
                detail="Knowledge unit not found for this draft.",
            )

        updated_row = await svc._units_repo.decide_unit_review(
            unit_id,
            auth.workspace_id,
            auth.user_id,
            body.action,
            correction_text=(
                (body.corrected_text or "").strip()
                if body.action == "edit_correction"
                else None
            ),
            subject_scope=(
                "general_reference"
                if body.action == "mark_not_personal"
                else None
            ),
            now=now,
            conn=conn,
        )

        if updated_row is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="UNIT_NOT_FOUND",
                detail="Knowledge unit not found for this draft.",
            )

        superseded_by_id: uuid.UUID | None = (
            updated_row["id"] if body.action == "edit_correction" else None
        )
        await svc._audit_repo.append_event(
            action=f"ingest.unit.{body.action}",
            workspace_id=auth.workspace_id,
            actor_id=auth.user_id,
            resource_type="knowledge_unit",
            resource_id=str(unit_id),
            payload={
                "ingest_id": str(ingest_id),
                "action": body.action,
                "superseded_by_unit_id": (
                    str(superseded_by_id) if superseded_by_id is not None else None
                ),
            },
            now=now,
            conn=conn,
        )
        unit_dto = svc._unit_row_to_dto(updated_row)
        return UnitDecisionResponse(
            unit_id=unit_id,
            ingest_id=ingest_id,
            action=body.action,
            publication_state=unit_dto.publication_state,
            subject_scope=unit_dto.subject_scope,
            superseded_by_unit_id=superseded_by_id,
            unit=unit_dto,
        )
