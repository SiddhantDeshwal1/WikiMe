"""Draft confirmation and advisory-lock serialized publication handoff."""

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


async def confirm_draft(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    body: ConfirmIngestRequest,
    idempotency_key: str | None = None,
    request_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    started_mono = time.perf_counter()
    req_hash = compute_request_hash(body.model_dump(mode="json"))
    now = svc._now()
    idem_scope = f"ingest_confirm:{ingest_id}"
    reserved_new_key = False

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
            return (
                int(idem.record["response_status"] or 202),
                dict(idem.record["response_body"] or {}),
            )
        if idem.status == "conflict":
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="IDEMPOTENCY_KEY_CONFLICT",
                detail="Idempotency-Key already used with a different confirmation payload.",
            )
        if idem.status == "in_progress":
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="IDEMPOTENCY_IN_PROGRESS",
                detail="Confirmation for this Idempotency-Key is already in progress.",
            )
        reserved_new_key = True

    try:
        result = await svc._confirm_draft_inner(
            conn,
            auth=auth,
            ingest_id=ingest_id,
            body=body,
            idempotency_key=idempotency_key,
            idem_scope=idem_scope,
            request_id=request_id,
            now=now,
            started_mono=started_mono,
        )
    except BaseException:
        if reserved_new_key and idempotency_key:
            await svc._release_idempotency_reservation(
                conn,
                auth=auth,
                scope=idem_scope,
                idempotency_key=idempotency_key,
            )
        raise

    if reserved_new_key and idempotency_key and result[0] >= 400:
        await svc._release_idempotency_reservation(
            conn,
            auth=auth,
            scope=idem_scope,
            idempotency_key=idempotency_key,
        )
    return result


async def _confirm_draft_inner(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID,
    body: ConfirmIngestRequest,
    idempotency_key: str | None,
    idem_scope: str,
    request_id: str | None,
    now: datetime,
    started_mono: float,
) -> tuple[int, dict[str, Any]]:

    draft, all_conflicts, extracted_text = await svc._load_draft_with_context(
        conn,
        ingest_id=ingest_id,
        auth=auth,
    )
    if draft["status"] != "AWAITING_REVIEW":
        latest = await svc._draft_dto_from_context(
            conn,
            auth=auth,
            draft=draft,
            conflicts=all_conflicts,
            extracted_text=extracted_text,
        )
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="INVALID_DRAFT_STATUS",
            detail=f"Draft is in status {draft['status']} and cannot be confirmed.",
            extra={"latest_draft": latest.model_dump(mode="json")},
        )
    if int(draft["review_revision"]) != body.review_revision:
        latest = await svc._draft_dto_from_context(
            conn,
            auth=auth,
            draft=draft,
            conflicts=all_conflicts,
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
    if (
        draft.get("source_revision_id") is not None
        and draft.get("analyzed_source_revision_id") != draft.get("source_revision_id")
    ):
        latest = await svc._draft_dto_from_context(
            conn,
            auth=auth,
            draft=draft,
            conflicts=all_conflicts,
            extracted_text=extracted_text,
        )
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="ANALYSIS_STALE",
            detail="Draft requires fresh analysis on its current source revision before confirmation.",
            extra={"latest_draft": latest.model_dump(mode="json")},
        )

    # Validate inline conflict resolutions if provided
    conflicts_by_id = {c["id"]: c for c in all_conflicts}
    for item in body.resolutions:
        conflict_rec = conflicts_by_id.get(item.conflict_id)
        if conflict_rec is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="CONFLICT_NOT_FOUND",
                detail=f"Conflict {item.conflict_id} not found for this draft.",
            )
        if int(conflict_rec["review_revision"]) != body.review_revision:
            latest = await svc._draft_dto_from_context(
                conn,
                auth=auth,
                draft=draft,
                conflicts=all_conflicts,
                extracted_text=extracted_text,
            )
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail="Conflict belongs to a previous review revision.",
                extra={"latest_draft": latest.model_dump(mode="json")},
            )

    # Handle DISCARD_NEW inline resolution
    discard_item = next(
        (r for r in body.resolutions if r.action == "DISCARD_NEW"),
        None,
    )
    if discard_item is not None:
        resolved_res = await svc.resolve_conflict(
            conn,
            auth=auth,
            conflict_id=discard_item.conflict_id,
            body=ConflictResolveRequest(
                action="DISCARD_NEW",
                review_revision=body.review_revision,
                target_scope=discard_item.target_scope,
                target_assertion_id=discard_item.target_assertion_id,
                incoming_assertion_id=discard_item.incoming_assertion_id,
                relationship_id=discard_item.relationship_id,
                expected_version_id=(
                    discard_item.expected_version_id
                    if discard_item.expected_version_id is not None
                    else body.expected_version_id
                ),
            ),
            request_id=request_id,
        )
        assert resolved_res.draft is not None
        payload = resolved_res.draft.model_dump(mode="json")
        if idempotency_key:
            await svc._idempotency_repo.store_response(
                user_id=auth.user_id,
                workspace_id=auth.workspace_id,
                scope=idem_scope,
                idempotency_key=idempotency_key,
                response_status=status.HTTP_200_OK,
                response_body=payload,
                conn=conn,
            )
        return status.HTTP_200_OK, payload

    # Handle MERGE inline resolution (returns 200 AWAITING_REVIEW for final user review)
    merge_item = next(
        (r for r in body.resolutions if r.action == "MERGE"),
        None,
    )
    if merge_item is not None:
        resolved_res = await svc.resolve_conflict(
            conn,
            auth=auth,
            conflict_id=merge_item.conflict_id,
            body=ConflictResolveRequest(
                action="MERGE",
                review_revision=body.review_revision,
                target_scope=merge_item.target_scope,
                target_assertion_id=merge_item.target_assertion_id,
                incoming_assertion_id=merge_item.incoming_assertion_id,
                relationship_id=merge_item.relationship_id,
                expected_version_id=(
                    merge_item.expected_version_id
                    if merge_item.expected_version_id is not None
                    else body.expected_version_id
                ),
            ),
            request_id=request_id,
        )
        assert resolved_res.draft is not None
        payload = resolved_res.draft.model_dump(mode="json")
        if idempotency_key:
            await svc._idempotency_repo.store_response(
                user_id=auth.user_id,
                workspace_id=auth.workspace_id,
                scope=idem_scope,
                idempotency_key=idempotency_key,
                response_status=status.HTTP_200_OK,
                response_body=payload,
                conn=conn,
            )
        return status.HTTP_200_OK, payload

    # Apply KEEP_BOTH / REPLACE_EXISTING inline resolutions before mandatory check
    for item in body.resolutions:
        conflict_rec = conflicts_by_id[item.conflict_id]
        if conflict_rec["resolution_status"] == "PENDING":
            if item.target_scope == "assertion" or item.expected_version_id is not None:
                await svc.resolve_conflict(
                    conn,
                    auth=auth,
                    conflict_id=item.conflict_id,
                    body=ConflictResolveRequest(
                        action=item.action,
                        review_revision=body.review_revision,
                        target_scope=item.target_scope,
                        target_assertion_id=item.target_assertion_id,
                        incoming_assertion_id=item.incoming_assertion_id,
                        relationship_id=item.relationship_id,
                        expected_version_id=(
                            item.expected_version_id
                            if item.expected_version_id is not None
                            else body.expected_version_id
                        ),
                    ),
                    request_id=request_id,
                )
            else:
                await svc._conflict_repo.resolve_conflict(
                    conflict_id=item.conflict_id,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    action=item.action,
                    now=now,
                    conn=conn,
                )

    unresolved = await svc._conflict_repo.count_unresolved_mandatory(
        ingest_id=ingest_id,
        review_revision=body.review_revision,
        conn=conn,
    )
    if unresolved > 0:
        latest = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="UNRESOLVED_CONFLICTS",
            detail=f"{unresolved} mandatory conflict(s) must be resolved before confirming.",
            extra={"latest_draft": latest.model_dump(mode="json")},
        )

    effective_title = (
        body.title.strip()
        if body.title is not None and body.title.strip()
        else (draft.get("proposed_title") or "Untitled Memory")
    )
    effective_summary = (
        body.summary.strip()
        if body.summary is not None and body.summary.strip()
        else (draft.get("proposed_summary") or "")
    )
    effective_text = extracted_text or draft.get("raw_text_input") or effective_summary
    content_hash = normalize_text_hash(effective_text or effective_summary)

    resolved_existing_ids = {
        str(c["existing_item_id"])
        for c in all_conflicts
        if int(c["review_revision"]) == body.review_revision
        and c["resolution_status"] == "RESOLVED"
    }
    for item in body.resolutions:
        resolved_existing_ids.add(str(conflicts_by_id[item.conflict_id]["existing_item_id"]))
    if draft.get("item_id"):
        resolved_existing_ids.add(str(draft["item_id"]))

    # Pre-publish serialized check under workspace/user advisory lock
    confirm_result: tuple[int, dict[str, Any]] | None = None
    async with conn.transaction():
        await acquire_workspace_lock(conn, auth.workspace_id, auth.user_id)

        locked_draft = await conn.fetchrow(
            """
            SELECT * FROM ingest_drafts
            WHERE id = $1 AND workspace_id = $2 AND user_id = $3
            FOR UPDATE;
            """,
            ingest_id,
            auth.workspace_id,
            auth.user_id,
        )
        if locked_draft is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="INGEST_NOT_FOUND",
                detail="Ingest draft not found.",
            )
        if locked_draft["status"] != "AWAITING_REVIEW" or int(locked_draft["review_revision"]) != body.review_revision:
            latest = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail="Draft changed concurrently during confirmation.",
                extra={"latest_draft": latest.model_dump(mode="json")},
            )
        if (
            locked_draft["source_revision_id"] is not None
            and locked_draft["analyzed_source_revision_id"] != locked_draft["source_revision_id"]
        ):
            latest = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="ANALYSIS_STALE",
                detail="Draft requires fresh analysis on its current source revision before confirmation.",
                extra={"latest_draft": latest.model_dump(mode="json")},
            )
        if locked_draft["item_id"] is not None:
            item_row = await conn.fetchrow(
                """
                SELECT current_version_id, deleted_at
                FROM items
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                locked_draft["item_id"],
                auth.workspace_id,
                auth.user_id,
            )
            if item_row is None or item_row["deleted_at"] is not None:
                raise ApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="MEMORY_DELETED",
                    detail="Target memory item has been deleted.",
                )
            expected_ver: uuid.UUID | str | None = body.expected_version_id
            rev_row = None
            if locked_draft["source_revision_id"] is not None:
                rev_row = await conn.fetchrow(
                    """
                    SELECT source_kind, metadata
                    FROM knowledge_source_revisions
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                    """,
                    locked_draft["source_revision_id"],
                    auth.workspace_id,
                    auth.user_id,
                )
            if expected_ver is None and rev_row is not None:
                rev_meta = decode_jsonb(rev_row["metadata"], default={})
                if isinstance(rev_meta, dict) and rev_meta.get("expected_version_id"):
                    expected_ver = rev_meta["expected_version_id"]
                elif (
                    rev_row["source_kind"] == "correction"
                    and locked_draft["item_version_id"] is not None
                ):
                    expected_ver = locked_draft["item_version_id"]
            if (
                expected_ver is not None
                and str(item_row["current_version_id"]) != str(expected_ver)
            ):
                raise ApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="MEMORY_VERSION_CONFLICT",
                    detail=(
                        f"Memory version conflict: expected {expected_ver}, "
                        f"current {item_row['current_version_id']}."
                    ),
                    extra={
                        "expected_version_id": str(expected_ver),
                        "current_version_id": str(item_row["current_version_id"]),
                    },
                )

        analyzed_at = locked_draft["analyzed_at"] or locked_draft["created_at"]
        recent_items = await svc._memory_repo.get_items_indexed_since(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            since=analyzed_at,
            conn=conn,
        )
        exact_hash_matches = await svc._memory_repo.find_exact_hash_matches(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            normalized_content_hash=content_hash,
            exclude_item_id=locked_draft["item_id"],
            conn=conn,
        )

        discovered_conflicts: list[dict[str, Any]] = []
        seen_item_ids: set[str] = set()

        for match in exact_hash_matches:
            mid = str(match["id"])
            if mid in resolved_existing_ids or mid in seen_item_ids:
                continue
            seen_item_ids.add(mid)
            discovered_conflicts.append(
                {
                    "existing_item_id": match["id"],
                    "existing_version_id": match.get("current_version_id"),
                    "match_kind": "EXACT_HASH_DUPLICATE",
                    "similarity_score": 1.0,
                    "requires_resolution": True,
                    "claim_comparison": {
                        "reason": "Identical normalized content was indexed before confirmation.",
                        "existing_title": match.get("title"),
                        "existing_summary": match.get("summary"),
                        "existing_claims": match.get("claims") or [],
                        "incoming_claims": draft.get("proposed_claims") or [],
                    },
                }
            )

        try:
            ai_recheck = await svc._ai_client.recheck_ingest(
                workspace_id=str(auth.workspace_id),
                user_id=str(auth.user_id),
                ingest_id=str(ingest_id),
                title=effective_title,
                summary=effective_summary,
                claims=list(draft.get("proposed_claims") or []),
                normalized_content_hash=content_hash,
                analyzed_at=analyzed_at,
                exclude_item_ids=sorted(resolved_existing_ids),
                recent_items=[
                    {
                        "item_id": str(r["id"]),
                        "item_version_id": (
                            str(r["current_version_id"])
                            if r.get("current_version_id")
                            else None
                        ),
                        "title": r.get("title") or "",
                        "summary": r.get("summary") or "",
                        "normalized_content_hash": r.get("normalized_content_hash"),
                        "claims": r.get("claims") or [],
                    }
                    for r in recent_items
                ],
                request_id=request_id,
            )
            for candidate in ai_recheck.get("conflicts") or []:
                if not isinstance(candidate, dict):
                    continue
                cid_str = str(candidate.get("existing_item_id") or "")
                if not cid_str or cid_str in resolved_existing_ids or cid_str in seen_item_ids:
                    continue
                if not bool(candidate.get("requires_resolution", True)):
                    continue
                seen_item_ids.add(cid_str)
                discovered_conflicts.append(candidate)
        except AiServiceError as exc:
            raise ApiError(
                status_code=exc.status_code,
                code=exc.code,
                detail=exc.detail,
            ) from exc

        if discovered_conflicts:
            next_rev = int(locked_draft["review_revision"]) + 1
            await conn.execute(
                """
                UPDATE ingest_drafts
                SET review_revision = $2,
                    proposed_title = $3,
                    proposed_summary = $4,
                    updated_at = $5
                WHERE id = $1;
                """,
                ingest_id,
                next_rev,
                effective_title,
                effective_summary,
                now,
            )
            for dc in discovered_conflicts:
                await svc._conflict_repo.create_conflict(
                    ingest_id=ingest_id,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    existing_item_id=dc["existing_item_id"],
                    existing_version_id=dc.get("existing_version_id"),
                    review_revision=next_rev,
                    conflict_scope="publish_recheck",
                    match_kind=str(dc.get("match_kind") or "HIGH_SIMILARITY"),
                    similarity_score=float(dc.get("similarity_score") or 0.92),
                    requires_resolution=True,
                    claim_comparison=dc.get("claim_comparison") or {},
                    now=now,
                    conn=conn,
                )
            latest_dto = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            confirm_result = (
                status.HTTP_409_CONFLICT,
                {
                    "code": "PUBLISH_CONFLICT_DETECTED",
                    "detail": "New conflicting knowledge was indexed before confirmation.",
                    "latest_draft": latest_dto.model_dump(mode="json"),
                },
            )

        if confirm_result is None:
            # Snapshot approved version in INDEXING status
            source_kind = "file" if any(
                s.get("source_kind") == "file" for s in (draft.get("sources") or [])
            ) else "pasted_text"

            item_id = locked_draft["item_id"]
            if item_id is None:
                item_id = await conn.fetchval(
                    """
                    INSERT INTO items (
                        user_id, org_id, workspace_id, title, status, summary,
                        source_kind, lifecycle_status, normalized_content_hash,
                        created_at, updated_at
                    )
                    VALUES (
                        $1, $2, $3, $4, 'indexing', $5,
                        $6, 'INDEXING', $7,
                        $8, $8
                    )
                    RETURNING id;
                    """,
                    auth.user_id,
                    auth.org_id,
                    auth.workspace_id,
                    effective_title,
                    effective_summary,
                    source_kind,
                    content_hash,
                    now,
                )
            else:
                await conn.execute(
                    """
                    UPDATE items
                    SET lifecycle_status = CASE
                            WHEN lifecycle_status = 'INDEXED' THEN lifecycle_status
                            ELSE 'INDEXING'
                        END,
                        updated_at = $2
                    WHERE id = $1;
                    """,
                    item_id,
                    now,
                )

            max_ver = await conn.fetchval(
                "SELECT COALESCE(MAX(version_number), 0) FROM item_versions WHERE item_id = $1;",
                item_id,
            )
            next_ver = int(max_ver or 0) + 1
            approved_version_id = await conn.fetchval(
                """
                INSERT INTO item_versions (
                    item_id, workspace_id, user_id, version_number,
                    title, summary, topics, entities, claims,
                    extracted_text, normalized_content_hash, model_metadata,
                    status, created_from_version_id, created_at, approved_at
                )
                VALUES (
                    $1, $2, $3, $4,
                    $5, $6, $7::jsonb, $8::jsonb, $9::jsonb,
                    $10, $11, $12::jsonb,
                    'INDEXING', $13, $14, $14
                )
                RETURNING id;
                """,
                item_id,
                auth.workspace_id,
                auth.user_id,
                next_ver,
                effective_title,
                effective_summary,
                encode_jsonb(list(draft.get("proposed_topics") or []), default=[]),
                encode_jsonb(list(draft.get("proposed_entities") or []), default=[]),
                encode_jsonb(list(draft.get("proposed_claims") or []), default=[]),
                effective_text,
                content_hash,
                encode_jsonb({"confirmed_revision": body.review_revision}, default={}),
                locked_draft["item_version_id"],
                now,
            )

            await conn.execute(
                """
                UPDATE upload_sources
                SET item_id = $2,
                    item_version_id = $3
                WHERE ingest_id = $1 AND deleted_at IS NULL;
                """,
                ingest_id,
                item_id,
                approved_version_id,
            )

            await conn.execute(
                """
                UPDATE ingest_drafts
                SET status = 'INDEXING',
                    item_id = $2,
                    item_version_id = $3,
                    proposed_title = $4,
                    proposed_summary = $5,
                    updated_at = $6
                WHERE id = $1;
                """,
                ingest_id,
                item_id,
                approved_version_id,
                effective_title,
                effective_summary,
                now,
            )

            replace_targets = await svc._conflict_repo.get_resolved_actions_for_ingest(
                ingest_id=ingest_id,
                review_revision=body.review_revision,
                actions=["REPLACE_EXISTING"],
                conn=conn,
            )
            replace_item_ids = [str(r["existing_item_id"]) for r in replace_targets]

            await svc._job_repo.enqueue_job(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                job_type="PUBLISH_MEMORY",
                ingest_id=ingest_id,
                target_revision=body.review_revision,
                payload={
                    "item_id": str(item_id),
                    "item_version_id": str(approved_version_id),
                    "replace_item_ids": replace_item_ids,
                },
                now=now,
                conn=conn,
            )
            await svc._audit_repo.append_event(
                action="ingest.confirmed",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="ingest_draft",
                resource_id=str(ingest_id),
                payload={
                    "item_id": str(item_id),
                    "item_version_id": str(approved_version_id),
                    "replace_item_ids": replace_item_ids,
                },
                now=now,
                conn=conn,
            )

            latest_dto = await svc._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            resp_payload = latest_dto.model_dump(mode="json")
            if idempotency_key:
                await svc._idempotency_repo.store_response(
                    user_id=auth.user_id,
                    workspace_id=auth.workspace_id,
                    scope=idem_scope,
                    idempotency_key=idempotency_key,
                    response_status=status.HTTP_202_ACCEPTED,
                    response_body=resp_payload,
                    conn=conn,
                )
            confirm_result = (status.HTTP_202_ACCEPTED, resp_payload)

    assert confirm_result is not None
    if confirm_result[0] == status.HTTP_202_ACCEPTED:
        await svc._notify_worker(svc._cfg)
    confirm_accept_ms = round((time.perf_counter() - started_mono) * 1000.0, 2)
    logger.info(
        "Ingest confirm processed ingest_id=%s status=%d confirm_accept_ms=%.2f",
        ingest_id,
        confirm_result[0],
        confirm_accept_ms,
    )
    return confirm_result
