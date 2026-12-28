"""Conflict listing, merge payload preparation, assertion-scope checks, and resolution."""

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


async def _prepare_merge_payload(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    conflict: dict[str, Any],
    draft: dict[str, Any],
    extracted_text: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    existing = await svc._memory_repo.get_memory_detail(
        item_id=conflict["existing_item_id"],
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    existing_version = (existing or {}).get("version") or {}
    existing_version_id = (
        conflict.get("existing_version_id")
        or (existing or {}).get("current_version_id")
    )

    existing_source_revision_ids: list[str] = []
    if existing_version_id is not None:
        mvs_rows = await conn.fetch(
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
            ORDER BY (mvs.source_role = 'primary') DESC, mvs.created_at ASC, mvs.id ASC;
            """,
            existing_version_id,
            auth.workspace_id,
            auth.user_id,
        )
        existing_source_revision_ids = [
            str(r["source_revision_id"]) for r in mvs_rows
        ]

    incoming_source_revision_ids: list[str] = (
        [str(draft["source_revision_id"])]
        if draft.get("source_revision_id") is not None
        else []
    )

    applied_decision_ids: list[str] = []
    seen_decisions: set[str] = set()
    resolved_conflict_rows = await conn.fetch(
        """
        SELECT id
        FROM conflicts
        WHERE ingest_id = $1
          AND workspace_id = $2
          AND user_id = $3
          AND review_revision = $4
          AND resolution_status = 'RESOLVED'
        ORDER BY resolved_at ASC NULLS LAST, id ASC;
        """,
        draft["id"],
        auth.workspace_id,
        auth.user_id,
        int(draft["review_revision"]),
    )
    for row in resolved_conflict_rows:
        did = str(row["id"])
        if did not in seen_decisions:
            seen_decisions.add(did)
            applied_decision_ids.append(did)

    unresolved_disagreement = False
    other_pending_conflicts = await conn.fetchval(
        """
        SELECT COUNT(*)
        FROM conflicts
        WHERE ingest_id = $1
          AND workspace_id = $2
          AND user_id = $3
          AND review_revision = $4
          AND resolution_status = 'PENDING'
          AND requires_resolution = TRUE
          AND id <> $5;
        """,
        draft["id"],
        auth.workspace_id,
        auth.user_id,
        int(draft["review_revision"]),
        conflict["id"],
    )
    if int(other_pending_conflicts or 0) > 0:
        unresolved_disagreement = True

    if draft.get("source_revision_id") is not None:
        rel_rows = await conn.fetch(
            """
            SELECT ar.id, ar.resolution_status, ar.requires_resolution
            FROM assertion_relationships ar
            JOIN knowledge_assertions ka
              ON ka.id = ar.incoming_assertion_id
            WHERE ka.source_revision_id = $1
              AND ar.workspace_id = $2
              AND ar.user_id = $3
            ORDER BY ar.created_at ASC, ar.id ASC;
            """,
            draft["source_revision_id"],
            auth.workspace_id,
            auth.user_id,
        )
        for rel_row in rel_rows:
            if rel_row["resolution_status"] == "RESOLVED":
                rid = str(rel_row["id"])
                if rid not in seen_decisions:
                    seen_decisions.add(rid)
                    applied_decision_ids.append(rid)
            elif (
                rel_row["resolution_status"] == "PENDING"
                and bool(rel_row["requires_resolution"])
            ):
                unresolved_disagreement = True

    claim_comparison = conflict.get("claim_comparison")
    if (
        isinstance(claim_comparison, dict)
        and claim_comparison.get("relationship_type")
        in {"CONTRADICTORY", "TEMPORAL_CHANGE", "UNCERTAIN"}
        and str(claim_comparison.get("relationship_id") or "") not in seen_decisions
    ):
        unresolved_disagreement = True

    ai_result = await svc._ai_client.generate_merge_draft(
        workspace_id=str(auth.workspace_id),
        user_id=str(auth.user_id),
        ingest_id=str(draft["id"]),
        existing_item_id=str(conflict["existing_item_id"]),
        existing_version_id=(
            str(conflict["existing_version_id"])
            if conflict.get("existing_version_id")
            else None
        ),
        existing_title=str((existing or {}).get("title") or ""),
        existing_summary=str((existing or {}).get("summary") or ""),
        existing_text=str(existing_version.get("extracted_text") or ""),
        existing_claims=list(existing_version.get("claims") or []),
        new_title=str(draft.get("proposed_title") or ""),
        new_summary=str(draft.get("proposed_summary") or ""),
        new_text=str(extracted_text or draft.get("raw_text_input") or ""),
        new_claims=list(draft.get("proposed_claims") or []),
        request_id=request_id,
    )
    merge_result = dict(ai_result)
    merge_result["merge_sources"] = {
        "existing_source_revision_ids": existing_source_revision_ids,
        "incoming_source_revision_ids": incoming_source_revision_ids,
        "applied_decision_ids": applied_decision_ids,
        "unresolved_disagreement": unresolved_disagreement,
    }
    return merge_result


async def _check_expected_memory_version(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    item_id: uuid.UUID,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    expected_version_id: uuid.UUID | None,
    for_update: bool = False,
) -> uuid.UUID | None:
    lock_clause = "FOR UPDATE" if for_update else ""
    row = await conn.fetchrow(
        f"""
        SELECT current_version_id
        FROM items
        WHERE id = $1
          AND workspace_id = $2
          AND user_id = $3
          AND deleted_at IS NULL
        {lock_clause};
        """,
        item_id,
        workspace_id,
        user_id,
    )
    current_version_id = row["current_version_id"] if row is not None else None
    if expected_version_id is not None and (
        row is None or current_version_id != expected_version_id
    ):
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="MEMORY_VERSION_CONFLICT",
            detail=(
                f"Memory version conflict: expected {expected_version_id}, "
                f"current {current_version_id}."
            ),
            extra={
                "expected_version_id": str(expected_version_id),
                "current_version_id": (
                    str(current_version_id) if current_version_id is not None else None
                ),
            },
        )
    return current_version_id


async def _validate_assertion_scope_params(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    conflict: dict[str, Any],
    draft: dict[str, Any],
    body: ConflictResolveRequest,
) -> dict[str, Any]:
    claim_comparison = conflict.get("claim_comparison")
    if not isinstance(claim_comparison, dict):
        claim_comparison = {}

    target_assertion_id = body.target_assertion_id or _parse_optional_uuid(
        claim_comparison.get("existing_assertion_id")
    )
    incoming_assertion_id = body.incoming_assertion_id or _parse_optional_uuid(
        claim_comparison.get("incoming_assertion_id")
    )
    relationship_id = body.relationship_id or _parse_optional_uuid(
        claim_comparison.get("relationship_id")
    )

    if body.relationship_id is not None:
        rel_row = await conn.fetchrow(
            """
            SELECT id, incoming_assertion_id, existing_assertion_id
            FROM assertion_relationships
            WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
            """,
            body.relationship_id,
            auth.workspace_id,
            auth.user_id,
        )
        if rel_row is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="RELATIONSHIP_NOT_FOUND",
                detail="Assertion relationship not found.",
            )
        if (
            body.target_assertion_id is not None
            and rel_row["existing_assertion_id"] != body.target_assertion_id
        ) or (
            body.incoming_assertion_id is not None
            and rel_row["incoming_assertion_id"] != body.incoming_assertion_id
        ):
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_ASSERTION_TARGET",
                detail="Assertion IDs do not match the specified relationship_id.",
            )

    allowed_incoming_revs = (
        [draft["source_revision_id"]]
        if draft.get("source_revision_id") is not None
        else None
    )

    if body.action == "REPLACE_EXISTING":
        if target_assertion_id is None:
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="TARGET_ASSERTION_REQUIRED",
                detail="target_assertion_id is required for assertion-scoped REPLACE_EXISTING.",
            )
        try:
            await svc._evidence_repo.verify_supersedes_targets(
                assertion_ids=[target_assertion_id],
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                allowed_item_id=conflict["existing_item_id"],
                conn=conn,
            )
            if body.incoming_assertion_id is not None:
                await svc._evidence_repo.verify_supersedes_targets(
                    assertion_ids=[body.incoming_assertion_id],
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    allowed_source_revision_ids=allowed_incoming_revs,
                    conn=conn,
                )
        except LookupError as exc:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="INVALID_SUPERSEDES_TARGET",
                detail=str(exc),
            ) from exc

        if incoming_assertion_id is not None and incoming_assertion_id == target_assertion_id:
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_ASSERTION_TARGET",
                detail="incoming_assertion_id and target_assertion_id must differ.",
            )
    else:
        try:
            if body.target_assertion_id is not None:
                await svc._evidence_repo.verify_supersedes_targets(
                    assertion_ids=[body.target_assertion_id],
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    allowed_item_id=conflict["existing_item_id"],
                    conn=conn,
                )
            if body.incoming_assertion_id is not None:
                await svc._evidence_repo.verify_supersedes_targets(
                    assertion_ids=[body.incoming_assertion_id],
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    allowed_source_revision_ids=allowed_incoming_revs,
                    conn=conn,
                )
        except LookupError as exc:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="INVALID_SUPERSEDES_TARGET",
                detail=str(exc),
            ) from exc

    verified_incoming_assertion_id: uuid.UUID | None = None
    if incoming_assertion_id is not None:
        found_incoming = await svc._evidence_repo.get_assertions_by_ids(
            assertion_ids=[incoming_assertion_id],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            conn=conn,
        )
        if found_incoming:
            verified_incoming_assertion_id = incoming_assertion_id

    return {
        "target_assertion_id": target_assertion_id,
        "incoming_assertion_id": verified_incoming_assertion_id,
        "relationship_id": relationship_id,
        "explanation": str(claim_comparison.get("explanation") or ""),
    }


async def _update_assertion_relationship_decision(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    relationship_id: uuid.UUID | None,
    incoming_assertion_id: uuid.UUID | None,
    target_assertion_id: uuid.UUID | None,
    resolution_status: str,
    resolution_action: str,
    actor_id: uuid.UUID,
    now: datetime,
    decision_revision: int,
) -> uuid.UUID | None:
    if relationship_id is not None:
        await conn.execute(
            """
            UPDATE assertion_relationships
            SET resolution_status = $4,
                resolution_action = $5,
                decision_actor_id = $6,
                decision_at = $7,
                decision_revision = COALESCE(decision_revision, $8),
                updated_at = $7
            WHERE id = $1
              AND workspace_id = $2
              AND user_id = $3
              AND resolution_status = 'PENDING';
            """,
            relationship_id,
            workspace_id,
            user_id,
            resolution_status,
            resolution_action,
            actor_id,
            now,
            decision_revision,
        )
        return relationship_id

    if incoming_assertion_id is not None and target_assertion_id is not None:
        updated_id = await conn.fetchval(
            """
            UPDATE assertion_relationships
            SET resolution_status = $5,
                resolution_action = $6,
                decision_actor_id = $7,
                decision_at = $8,
                decision_revision = COALESCE(decision_revision, $9),
                updated_at = $8
            WHERE id = (
                SELECT id
                FROM assertion_relationships
                WHERE workspace_id = $1
                  AND user_id = $2
                  AND incoming_assertion_id = $3
                  AND existing_assertion_id = $4
                  AND resolution_status = 'PENDING'
                ORDER BY created_at DESC, id DESC
                LIMIT 1
            )
            RETURNING id;
            """,
            workspace_id,
            user_id,
            incoming_assertion_id,
            target_assertion_id,
            resolution_status,
            resolution_action,
            actor_id,
            now,
            decision_revision,
        )
        return updated_id

    return None


async def resolve_conflict(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    conflict_id: uuid.UUID,
    body: ConflictResolveRequest,
    idempotency_key: str | None = None,
    request_id: str | None = None,
) -> ConflictResolveResponse:
    req_hash = compute_request_hash(body.model_dump(mode="json"))
    now = svc._now()
    idem_scope = f"conflict_resolve:{conflict_id}"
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
            return ConflictResolveResponse.model_validate(idem.record["response_body"])
        if idem.status == "conflict":
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="IDEMPOTENCY_KEY_CONFLICT",
                detail="Idempotency-Key already used with a different resolution payload.",
            )
        if idem.status == "in_progress":
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="IDEMPOTENCY_IN_PROGRESS",
                detail="Conflict resolution for this Idempotency-Key is already in progress.",
            )
        reserved_new_key = True

    try:
        return await svc._resolve_conflict_inner(
            conn,
            auth=auth,
            conflict_id=conflict_id,
            body=body,
            idempotency_key=idempotency_key,
            request_id=request_id,
            now=now,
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


async def _resolve_conflict_inner(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    conflict_id: uuid.UUID,
    body: ConflictResolveRequest,
    idempotency_key: str | None,
    request_id: str | None,
    now: datetime,
) -> ConflictResolveResponse:

    conflict = await svc._conflict_repo.get_conflict(
        conflict_id=conflict_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if conflict is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="CONFLICT_NOT_FOUND",
            detail="Conflict record not found.",
        )

    draft, all_conflicts, extracted_text = await svc._load_draft_with_context(
        conn,
        ingest_id=conflict["ingest_id"],
        auth=auth,
    )

    if (
        body.review_revision is not None
        and int(draft["review_revision"]) != body.review_revision
    ):
        latest_dto = await svc._draft_dto_from_context(
            conn,
            auth=auth,
            draft=draft,
            conflicts=all_conflicts,
            extracted_text=extracted_text,
        )
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="REVIEW_REVISION_CONFLICT",
            detail="Stale review_revision for conflict resolution.",
            extra={"latest_draft": latest_dto.model_dump(mode="json")},
        )

    if conflict["resolution_status"] == "RESOLVED" and conflict["resolution_action"] == body.action:
        draft_dto = await svc._draft_dto_from_context(
            conn,
            auth=auth,
            draft=draft,
            conflicts=all_conflicts,
            extracted_text=extracted_text,
        )
        claim_comp = conflict.get("claim_comparison")
        if not isinstance(claim_comp, dict):
            claim_comp = {}
        repeat_rel_id = (
            body.relationship_id or _parse_optional_uuid(claim_comp.get("relationship_id"))
            if body.target_scope == "assertion"
            else None
        )
        repeat_superseded = (
            body.target_assertion_id or _parse_optional_uuid(claim_comp.get("existing_assertion_id"))
            if body.target_scope == "assertion" and body.action == "REPLACE_EXISTING"
            else None
        )
        repeat_preserved: list[uuid.UUID] = []
        if (
            body.target_scope == "assertion"
            and body.action in {"REPLACE_EXISTING", "KEEP_BOTH"}
            and conflict.get("existing_version_id") is not None
        ):
            mva_rows = await svc._evidence_repo.list_memory_version_assertions(
                item_version_id=conflict["existing_version_id"],
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                conn=conn,
            )
            repeat_preserved = [
                r["assertion_id"] for r in mva_rows if r["inclusion_status"] == "INCLUDED"
            ]

        res_obj = ConflictResolveResponse(
            conflict_id=conflict["id"],
            status="RESOLVED",
            ingest_id=draft["id"],
            draft=draft_dto,
            target_scope=body.target_scope,
            relationship_id=repeat_rel_id,
            superseded_assertion_id=repeat_superseded,
            preserved_assertion_ids=repeat_preserved,
        )
        if idempotency_key:
            await svc._idempotency_repo.store_response(
                user_id=auth.user_id,
                workspace_id=auth.workspace_id,
                scope=f"conflict_resolve:{conflict_id}",
                idempotency_key=idempotency_key,
                response_status=status.HTTP_200_OK,
                response_body=res_obj.model_dump(mode="json"),
                conn=conn,
            )
        return res_obj

    if conflict["resolution_status"] != "PENDING":
        latest_dto = await svc._draft_dto_from_context(
            conn,
            auth=auth,
            draft=draft,
            conflicts=all_conflicts,
            extracted_text=extracted_text,
        )
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code="CONFLICT_NOT_PENDING",
            detail=f"Conflict is already in status {conflict['resolution_status']}.",
            extra={"latest_draft": latest_dto.model_dump(mode="json")},
        )

    if body.expected_version_id is not None:
        await svc._check_expected_memory_version(
            conn,
            item_id=conflict["existing_item_id"],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            expected_version_id=body.expected_version_id,
            for_update=False,
        )

    assertion_ctx: dict[str, Any] = {}
    if body.target_scope == "assertion":
        assertion_ctx = await svc._validate_assertion_scope_params(
            conn,
            auth=auth,
            conflict=conflict,
            draft=draft,
            body=body,
        )

    merged_payload: dict[str, Any] | None = None
    if body.action == "MERGE":
        merged_payload = await svc._prepare_merge_payload(
            conn,
            auth=auth,
            conflict=conflict,
            draft=draft,
            extracted_text=extracted_text,
            request_id=request_id,
        )

    storage_keys_to_delete: list[str] = []
    if body.action == "DISCARD_NEW":
        storage_keys_to_delete = [
            str(s["storage_key"])
            for s in (draft.get("sources") or [])
            if s.get("storage_key")
        ]

    strategy = svc._strategy_factory.get(body.action)
    resolved_relationship_id: uuid.UUID | None = None
    superseded_assertion_id: uuid.UUID | None = None
    preserved_assertion_ids: list[uuid.UUID] = []

    async with conn.transaction():
        current_item_ver_id = await svc._check_expected_memory_version(
            conn,
            item_id=conflict["existing_item_id"],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            expected_version_id=body.expected_version_id,
            for_update=body.expected_version_id is not None,
        )
        existing_version_id = conflict.get("existing_version_id") or current_item_ver_id

        if body.target_scope == "assertion":
            target_aid = assertion_ctx.get("target_assertion_id")
            incoming_aid = assertion_ctx.get("incoming_assertion_id")
            rel_id = assertion_ctx.get("relationship_id")
            rev_num = int(draft["review_revision"])

            if body.action == "REPLACE_EXISTING":
                assert target_aid is not None
                effective_rel_id = await svc._update_assertion_relationship_decision(
                    conn,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    relationship_id=rel_id,
                    incoming_assertion_id=incoming_aid,
                    target_assertion_id=target_aid,
                    resolution_status="RESOLVED",
                    resolution_action="REPLACE_EXISTING",
                    actor_id=auth.user_id,
                    now=now,
                    decision_revision=rev_num,
                )
                if existing_version_id is not None and incoming_aid is not None:
                    replace_res = await svc._evidence_repo.replace_single_assertion(
                        previous_item_version_id=existing_version_id,
                        new_item_version_id=existing_version_id,
                        replaced_assertion_id=target_aid,
                        replacement_assertion_id=incoming_aid,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        relationship_id=effective_rel_id,
                        explanation=assertion_ctx.get("explanation", ""),
                        decision_actor_id=auth.user_id,
                        decision_at=now,
                        decision_revision=rev_num,
                        now=now,
                        conn=conn,
                    )
                    resolved_relationship_id = replace_res["relationship"]["id"]
                elif existing_version_id is not None:
                    await svc._evidence_repo.record_memory_version_assertions(
                        item_version_id=existing_version_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        assertions=[
                            {
                                "assertion_id": target_aid,
                                "inclusion_status": "SUPERSEDED",
                                "superseded_by_assertion_id": None,
                                "relationship_id": effective_rel_id,
                                "decision_actor_id": auth.user_id,
                                "decision_at": now,
                                "decision_revision": rev_num,
                            }
                        ],
                        now=now,
                        conn=conn,
                    )
                    resolved_relationship_id = effective_rel_id
                else:
                    resolved_relationship_id = effective_rel_id

                await svc._conflict_repo.resolve_conflict(
                    conflict_id=conflict["id"],
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    action="REPLACE_EXISTING",
                    now=now,
                    conn=conn,
                )
                superseded_assertion_id = target_aid
                if existing_version_id is not None:
                    mva_rows = await svc._evidence_repo.list_memory_version_assertions(
                        item_version_id=existing_version_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        conn=conn,
                    )
                    preserved_assertion_ids = [
                        r["assertion_id"]
                        for r in mva_rows
                        if r["inclusion_status"] == "INCLUDED"
                    ]

            elif body.action == "KEEP_BOTH":
                resolved_relationship_id = await svc._update_assertion_relationship_decision(
                    conn,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    relationship_id=rel_id,
                    incoming_assertion_id=incoming_aid,
                    target_assertion_id=target_aid,
                    resolution_status="RESOLVED",
                    resolution_action="KEEP_BOTH",
                    actor_id=auth.user_id,
                    now=now,
                    decision_revision=rev_num,
                )
                await strategy.apply(
                    conn=conn,
                    auth=auth,
                    conflict=conflict,
                    draft=draft,
                    merged_payload=merged_payload,
                    now=now,
                )
                if existing_version_id is not None:
                    mva_rows = await svc._evidence_repo.list_memory_version_assertions(
                        item_version_id=existing_version_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        conn=conn,
                    )
                    preserved_assertion_ids = [
                        r["assertion_id"]
                        for r in mva_rows
                        if r["inclusion_status"] == "INCLUDED"
                    ]

            elif body.action == "DISCARD_NEW":
                resolved_relationship_id = await svc._update_assertion_relationship_decision(
                    conn,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    relationship_id=rel_id,
                    incoming_assertion_id=incoming_aid,
                    target_assertion_id=target_aid,
                    resolution_status="DISCARDED",
                    resolution_action="DISCARD_NEW",
                    actor_id=auth.user_id,
                    now=now,
                    decision_revision=rev_num,
                )
                await strategy.apply(
                    conn=conn,
                    auth=auth,
                    conflict=conflict,
                    draft=draft,
                    merged_payload=merged_payload,
                    now=now,
                )

            else:
                await strategy.apply(
                    conn=conn,
                    auth=auth,
                    conflict=conflict,
                    draft=draft,
                    merged_payload=merged_payload,
                    now=now,
                )
        else:
            await strategy.apply(
                conn=conn,
                auth=auth,
                conflict=conflict,
                draft=draft,
                merged_payload=merged_payload,
                now=now,
            )

        audit_payload: dict[str, Any] = {
            "ingest_id": str(draft["id"]),
            "action": body.action,
            "target_scope": body.target_scope,
        }
        if resolved_relationship_id is not None:
            audit_payload["relationship_id"] = str(resolved_relationship_id)
        if superseded_assertion_id is not None:
            audit_payload["superseded_assertion_id"] = str(superseded_assertion_id)

        await svc._audit_repo.append_event(
            action=f"conflict.resolved.{body.action.lower()}",
            workspace_id=auth.workspace_id,
            actor_id=auth.user_id,
            resource_type="conflict",
            resource_id=str(conflict_id),
            payload=audit_payload,
            now=now,
            conn=conn,
        )
        latest_dto = await svc._build_draft_dto(
            conn,
            ingest_id=draft["id"],
            auth=auth,
        )
        res_obj = ConflictResolveResponse(
            conflict_id=conflict_id,
            status="RESOLVED",
            ingest_id=draft["id"],
            draft=latest_dto,
            target_scope=body.target_scope,
            relationship_id=resolved_relationship_id,
            superseded_assertion_id=superseded_assertion_id,
            preserved_assertion_ids=preserved_assertion_ids,
        )
        if idempotency_key:
            await svc._idempotency_repo.store_response(
                user_id=auth.user_id,
                workspace_id=auth.workspace_id,
                scope=f"conflict_resolve:{conflict_id}",
                idempotency_key=idempotency_key,
                response_status=status.HTTP_200_OK,
                response_body=res_obj.model_dump(mode="json"),
                conn=conn,
            )

    if storage_keys_to_delete:
        delete_staged_files(svc._cfg.UPLOAD_STORAGE_ROOT, storage_keys_to_delete)

    return res_obj


async def list_conflicts(
    svc: IngestService,
    conn: asyncpg.Connection,
    *,
    auth: AuthContext,
    ingest_id: uuid.UUID | None = None,
    resolution_status: str | None = "PENDING",
) -> list[IngestConflictDTO]:
    rows = await svc._conflict_repo.list_conflicts(
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        ingest_id=ingest_id,
        status=resolution_status,
        conn=conn,
    )
    return [_conflict_to_dto(r) for r in rows]
