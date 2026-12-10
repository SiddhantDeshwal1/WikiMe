"""Application services for knowledge ingestion, review, conflicts, memories, and search."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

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
    MemoryRepository,
    RevisionConflictError,
    compute_request_hash,
)
from wikime_db.repositories._base import decode_jsonb, encode_jsonb

from app.ai_client import AiClientProtocol, AiServiceError
from app.auth.deps import ApiError, AuthContext
from app.config import Settings, get_settings
from app.knowledge.schemas import (
    ConfirmIngestRequest,
    ConflictResolveRequest,
    ConflictResolveResponse,
    DeadReportDTO,
    IngestConflictDTO,
    IngestDraftDTO,
    IngestFailureDTO,
    IngestSourceDTO,
    IngestSubmitResponse,
    MemoryDetailDTO,
    MemorySummaryDTO,
    PatchIngestRequest,
    SearchResultDTO,
)
from app.knowledge.storage import (
    StagedUploadFile,
    build_pasted_text_source_record,
    delete_staged_files,
    normalize_text_hash,
    resolve_source_path,
)

logger = logging.getLogger(__name__)

_QDRANT_SINGLETON: QdrantVectorStore | None = None


def get_qdrant_store() -> VectorIndex:
    """FastAPI dependency returning the QdrantVectorStore singleton."""
    global _QDRANT_SINGLETON
    if _QDRANT_SINGLETON is None:
        cfg = get_settings()
        _QDRANT_SINGLETON = QdrantVectorStore(
            url=cfg.QDRANT_URL,
            api_key=cfg.QDRANT_API_KEY or None,
            collection_name=cfg.QDRANT_COLLECTION_NAME,
            dimension=cfg.EMBEDDING_DIMENSION,
        )
    return _QDRANT_SINGLETON


async def close_qdrant_store() -> None:
    """Close QdrantVectorStore singleton during shutdown."""
    global _QDRANT_SINGLETON
    if _QDRANT_SINGLETON is not None:
        await _QDRANT_SINGLETON.close()
        _QDRANT_SINGLETON = None


def _source_to_dto(src: dict[str, Any]) -> IngestSourceDTO:
    return IngestSourceDTO(
        source_id=src["id"],
        source_kind=str(src.get("source_kind") or "file"),
        original_filename=src.get("original_filename"),
        declared_mime=src.get("declared_mime"),
        detected_mime=src.get("detected_mime"),
        byte_size=int(src.get("byte_size") or 0),
        page_count=src.get("page_count"),
        char_count=int(src.get("char_count") or 0),
        extraction_status=str(src.get("extraction_status") or "PENDING"),
        extraction_error_code=src.get("extraction_error_code"),
        extraction_error_message=src.get("extraction_error_message"),
    )


def _conflict_to_dto(row: dict[str, Any]) -> IngestConflictDTO:
    comparison = row.get("claim_comparison") or {}
    if not isinstance(comparison, dict):
        comparison = {}
    return IngestConflictDTO(
        conflict_id=row["id"],
        ingest_id=row["ingest_id"],
        existing_item_id=row["existing_item_id"],
        existing_version_id=row.get("existing_version_id"),
        existing_title=row.get("existing_title") or comparison.get("existing_title"),
        existing_summary=row.get("existing_summary") or comparison.get("existing_summary"),
        existing_claims=list(comparison.get("existing_claims") or []),
        incoming_claims=list(comparison.get("incoming_claims") or []),
        claim_pairs=list(comparison.get("claim_pairs") or []),
        claim_comparison=comparison,
        conflict_scope=str(row.get("conflict_scope") or "upload_review"),
        match_kind=str(row["match_kind"]),
        similarity_score=float(row.get("similarity_score") or 0.0),
        requires_resolution=bool(row.get("requires_resolution", True)),
        resolution_status=str(row.get("resolution_status") or "PENDING"),
        resolution_action=row.get("resolution_action"),
        reason=comparison.get("reason"),
        created_at=row.get("created_at"),
        resolved_at=row.get("resolved_at"),
    )


def _build_text_preview(draft: dict[str, Any], extracted_text: str | None = None) -> str | None:
    if extracted_text:
        return extracted_text[:2000]
    raw_input = draft.get("raw_text_input")
    if isinstance(raw_input, str) and raw_input.strip():
        return raw_input[:2000]
    for src in draft.get("sources") or []:
        meta = src.get("extraction_metadata") or {}
        if isinstance(meta, dict) and meta.get("text_preview"):
            return str(meta["text_preview"])[:2000]
    return None


def _draft_to_dto(
    draft: dict[str, Any],
    conflicts: Sequence[dict[str, Any]] = (),
    *,
    extracted_text: str | None = None,
) -> IngestDraftDTO:
    failure: IngestFailureDTO | None = None
    if draft.get("status") == "FAILED" or draft.get("failure_code"):
        failure = IngestFailureDTO(
            stage=draft.get("failure_stage"),
            code=draft.get("failure_code"),
            message=draft.get("failure_message"),
            retryable=bool(draft.get("retryable", False)),
        )

    current_rev = int(draft.get("review_revision") or 1)
    relevant_conflicts = [
        _conflict_to_dto(c)
        for c in conflicts
        if int(c.get("review_revision") or 1) == current_rev
        or c.get("resolution_status") == "RESOLVED"
    ]

    return IngestDraftDTO(
        ingest_id=draft["id"],
        item_id=draft.get("item_id"),
        item_version_id=draft.get("item_version_id"),
        status=str(draft["status"]),
        review_revision=current_rev,
        title=draft.get("proposed_title"),
        summary=draft.get("proposed_summary"),
        topics=list(draft.get("proposed_topics") or []),
        entities=list(draft.get("proposed_entities") or []),
        claims=list(draft.get("proposed_claims") or []),
        sources=[_source_to_dto(s) for s in (draft.get("sources") or [])],
        extracted_text_preview=_build_text_preview(draft, extracted_text),
        warnings=list(draft.get("warnings") or []),
        conflicts=relevant_conflicts,
        failure=failure,
        analyzed_at=draft.get("analyzed_at"),
        created_at=draft["created_at"],
        updated_at=draft["updated_at"],
    )


class ConflictActionStrategy(Protocol):
    """Strategy interface for resolving a conflict record."""

    async def apply(
        self,
        *,
        conn: asyncpg.Connection,
        auth: AuthContext,
        conflict: dict[str, Any],
        draft: dict[str, Any],
        merged_payload: dict[str, Any] | None,
        now: datetime,
    ) -> dict[str, Any]: ...


class _KeepOrReplaceStrategy:
    """Strategy for KEEP_BOTH and REPLACE_EXISTING actions."""

    def __init__(self, action: str, conflict_repo: ConflictRepository) -> None:
        self._action = action
        self._conflict_repo = conflict_repo

    async def apply(
        self,
        *,
        conn: asyncpg.Connection,
        auth: AuthContext,
        conflict: dict[str, Any],
        draft: dict[str, Any],
        merged_payload: dict[str, Any] | None,
        now: datetime,
    ) -> dict[str, Any]:
        await self._conflict_repo.resolve_conflict(
            conflict_id=conflict["id"],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            action=self._action,
            now=now,
            conn=conn,
        )
        return draft


class _DiscardNewStrategy:
    """Strategy for DISCARD_NEW: marks conflict and ingest draft discarded."""

    def __init__(
        self,
        conflict_repo: ConflictRepository,
        ingest_repo: IngestRepository,
        job_repo: JobRepository,
    ) -> None:
        self._conflict_repo = conflict_repo
        self._ingest_repo = ingest_repo
        self._job_repo = job_repo

    async def apply(
        self,
        *,
        conn: asyncpg.Connection,
        auth: AuthContext,
        conflict: dict[str, Any],
        draft: dict[str, Any],
        merged_payload: dict[str, Any] | None,
        now: datetime,
    ) -> dict[str, Any]:
        await self._conflict_repo.resolve_conflict(
            conflict_id=conflict["id"],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            action="DISCARD_NEW",
            now=now,
            conn=conn,
        )
        updated_draft = await self._ingest_repo.discard_draft(
            ingest_id=draft["id"],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            now=now,
            conn=conn,
        )
        await self._job_repo.cancel_jobs_for_ingest(
            ingest_id=draft["id"],
            now=now,
            conn=conn,
        )
        await conn.execute(
            """
            UPDATE upload_sources
            SET deleted_at = $2
            WHERE ingest_id = $1 AND deleted_at IS NULL;
            """,
            draft["id"],
            now,
        )
        updated_draft["sources"] = []
        return updated_draft


class _MergeStrategy:
    """Strategy for MERGE: saves merged AWAITING_REVIEW version and bumps revision."""

    def __init__(
        self,
        conflict_repo: ConflictRepository,
    ) -> None:
        self._conflict_repo = conflict_repo

    async def apply(
        self,
        *,
        conn: asyncpg.Connection,
        auth: AuthContext,
        conflict: dict[str, Any],
        draft: dict[str, Any],
        merged_payload: dict[str, Any] | None,
        now: datetime,
    ) -> dict[str, Any]:
        if merged_payload is None:
            raise ApiError(
                status_code=status.HTTP_502_BAD_GATEWAY,
                code="MERGE_DRAFT_FAILED",
                detail="AI service did not return a merge draft.",
            )

        existing_item_id = conflict["existing_item_id"]
        max_ver = await conn.fetchval(
            "SELECT COALESCE(MAX(version_number), 0) FROM item_versions WHERE item_id = $1;",
            existing_item_id,
        )
        next_ver = int(max_ver or 0) + 1
        merged_title = str(
            merged_payload.get("title") or draft.get("proposed_title") or "Merged Memory"
        )
        merged_summary = str(
            merged_payload.get("summary") or draft.get("proposed_summary") or ""
        )
        merged_topics = list(
            merged_payload.get("topics") or draft.get("proposed_topics") or []
        )
        merged_entities = list(
            merged_payload.get("entities") or draft.get("proposed_entities") or []
        )
        merged_claims = list(
            merged_payload.get("claims") or draft.get("proposed_claims") or []
        )
        merged_text = str(
            merged_payload.get("merged_text")
            or draft.get("raw_text_input")
            or merged_summary
        )
        content_hash = normalize_text_hash(merged_text or merged_summary)

        version_row = await conn.fetchrow(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, topics, entities, claims,
                extracted_text, normalized_content_hash, model_metadata,
                status, created_from_version_id, created_at
            )
            VALUES (
                $1, $2, $3, $4,
                $5, $6, $7::jsonb, $8::jsonb, $9::jsonb,
                $10, $11, $12::jsonb,
                'AWAITING_REVIEW', $13, $14
            )
            RETURNING id;
            """,
            existing_item_id,
            auth.workspace_id,
            auth.user_id,
            next_ver,
            merged_title,
            merged_summary,
            encode_jsonb(merged_topics, default=[]),
            encode_jsonb(merged_entities, default=[]),
            encode_jsonb(merged_claims, default=[]),
            merged_text,
            content_hash,
            encode_jsonb({"merge_source_ingest_id": str(draft["id"])}, default={}),
            conflict.get("existing_version_id"),
            now,
        )
        assert version_row is not None
        merged_version_id = version_row["id"]

        await self._conflict_repo.resolve_conflict(
            conflict_id=conflict["id"],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            action="MERGE",
            merged_draft_version_id=merged_version_id,
            now=now,
            conn=conn,
        )

        updated_row = await conn.fetchrow(
            """
            UPDATE ingest_drafts
            SET item_id = $2,
                item_version_id = $3,
                proposed_title = $4,
                proposed_summary = $5,
                proposed_topics = $6::jsonb,
                proposed_entities = $7::jsonb,
                proposed_claims = $8::jsonb,
                raw_text_input = $9,
                review_revision = review_revision + 1,
                status = 'AWAITING_REVIEW',
                updated_at = $10
            WHERE id = $1
            RETURNING *;
            """,
            draft["id"],
            existing_item_id,
            merged_version_id,
            merged_title,
            merged_summary,
            encode_jsonb(merged_topics, default=[]),
            encode_jsonb(merged_entities, default=[]),
            encode_jsonb(merged_claims, default=[]),
            merged_text,
            now,
        )
        assert updated_row is not None
        updated_draft = dict(updated_row)
        for jf in ("proposed_topics", "proposed_entities", "proposed_claims", "warnings"):
            updated_draft[jf] = decode_jsonb(updated_draft.get(jf), default=[])
        updated_draft["sources"] = draft.get("sources") or []

        await self._conflict_repo.supersede_old_conflicts(
            ingest_id=draft["id"],
            below_revision=int(updated_draft["review_revision"]),
            now=now,
            conn=conn,
        )
        return updated_draft


class ConflictStrategyFactory:
    """Factory selecting the ConflictActionStrategy for a resolution action."""

    def __init__(
        self,
        conflict_repo: ConflictRepository,
        ingest_repo: IngestRepository,
        job_repo: JobRepository,
    ) -> None:
        self._strategies: dict[str, ConflictActionStrategy] = {
            "KEEP_BOTH": _KeepOrReplaceStrategy("KEEP_BOTH", conflict_repo),
            "REPLACE_EXISTING": _KeepOrReplaceStrategy("REPLACE_EXISTING", conflict_repo),
            "DISCARD_NEW": _DiscardNewStrategy(conflict_repo, ingest_repo, job_repo),
            "MERGE": _MergeStrategy(conflict_repo),
        }

    def get(self, action: str) -> ConflictActionStrategy:
        strategy = self._strategies.get(action)
        if strategy is None:
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_CONFLICT_ACTION",
                detail=f"Unsupported conflict resolution action '{action}'.",
            )
        return strategy


class IngestService:
    """Business logic for upload staging, draft review, confirmation, and conflicts."""

    def __init__(
        self,
        *,
        cfg: Settings,
        ai_client: AiClientProtocol,
        now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._cfg = cfg
        self._ai_client = ai_client
        self._now = now_fn
        self._ingest_repo = IngestRepository()
        self._conflict_repo = ConflictRepository()
        self._job_repo = JobRepository()
        self._memory_repo = MemoryRepository()
        self._idempotency_repo = IdempotencyRepository()
        self._audit_repo = AuditRepository()
        self._strategy_factory = ConflictStrategyFactory(
            self._conflict_repo,
            self._ingest_repo,
            self._job_repo,
        )

    async def _load_draft_with_context(
        self,
        conn: asyncpg.Connection,
        *,
        ingest_id: uuid.UUID,
        auth: AuthContext,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
        draft = await self._ingest_repo.get_draft(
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
        conflicts = await self._conflict_repo.list_conflicts(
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
        return draft, conflicts, extracted_text

    async def _build_draft_dto(
        self,
        conn: asyncpg.Connection,
        *,
        ingest_id: uuid.UUID,
        auth: AuthContext,
    ) -> IngestDraftDTO:
        draft, conflicts, extracted_text = await self._load_draft_with_context(
            conn,
            ingest_id=ingest_id,
            auth=auth,
        )
        return _draft_to_dto(draft, conflicts, extracted_text=extracted_text)

    async def submit_ingest(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        text: str | None,
        title: str | None,
        staged_files: list[StagedUploadFile],
        idempotency_key: str | None,
    ) -> tuple[int, dict[str, Any]]:
        cleaned_text = (text or "").strip() or None
        cleaned_title = (title or "").strip() or None
        staged_keys = [f.storage_key for f in staged_files]

        if cleaned_text is None and not staged_files:
            delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="EMPTY_INGEST",
                detail="Provide non-empty text or at least one supported file.",
            )

        sources_payload: list[dict[str, Any]] = []
        if cleaned_text is not None:
            sources_payload.append(build_pasted_text_source_record(cleaned_text))
        for staged in staged_files:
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
                    "extraction_metadata": {},
                }
            )

        req_hash = compute_request_hash(
            {
                "text": cleaned_text or "",
                "title": cleaned_title or "",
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

        now = self._now()
        try:
            async with conn.transaction():
                if idempotency_key:
                    idem = await self._idempotency_repo.get_or_reserve(
                        user_id=auth.user_id,
                        workspace_id=auth.workspace_id,
                        scope="ingest_submit",
                        idempotency_key=idempotency_key,
                        request_hash=req_hash,
                        now=now,
                        conn=conn,
                    )
                    if idem.status == "replay" and idem.record is not None:
                        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                        return (
                            int(idem.record["response_status"] or 202),
                            dict(idem.record["response_body"] or {}),
                        )
                    if idem.status == "conflict":
                        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="IDEMPOTENCY_KEY_CONFLICT",
                            detail="Idempotency-Key already used with a different payload.",
                        )
                    if idem.status == "in_progress":
                        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="IDEMPOTENCY_IN_PROGRESS",
                            detail="A matching ingest request is already in progress.",
                        )

                draft = await self._ingest_repo.create_draft(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    raw_text_input=cleaned_text,
                    sources=sources_payload,
                    now=now,
                    conn=conn,
                )
                if cleaned_title is not None:
                    await conn.execute(
                        "UPDATE ingest_drafts SET proposed_title = $2 WHERE id = $1;",
                        draft["id"],
                        cleaned_title,
                    )

                job = await self._job_repo.enqueue_job(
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
                await self._audit_repo.append_event(
                    action="ingest.created",
                    workspace_id=auth.workspace_id,
                    actor_id=auth.user_id,
                    resource_type="ingest_draft",
                    resource_id=str(draft["id"]),
                    payload={
                        "job_id": str(job["id"]),
                        "source_count": len(sources_payload),
                    },
                    now=now,
                    conn=conn,
                )

                response_obj = IngestSubmitResponse(
                    ingest_id=draft["id"],
                    job_id=job["id"],
                    status="QUEUED",
                    review_revision=1,
                ).model_dump(mode="json")

                if idempotency_key:
                    await self._idempotency_repo.store_response(
                        user_id=auth.user_id,
                        workspace_id=auth.workspace_id,
                        scope="ingest_submit",
                        idempotency_key=idempotency_key,
                        response_status=status.HTTP_202_ACCEPTED,
                        response_body=response_obj,
                        conn=conn,
                    )

                return status.HTTP_202_ACCEPTED, response_obj
        except Exception:
            delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
            raise

    async def list_drafts(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        status_filter: str = "active",
        limit: int = 50,
        offset: int = 0,
    ) -> list[IngestDraftDTO]:
        if status_filter not in {"active", "failed", "all"}:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_STATUS_FILTER",
                detail="status must be one of: active, failed, all.",
            )
        drafts = await self._ingest_repo.list_drafts(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
            conn=conn,
        )
        if not drafts:
            return []

        all_conflicts = await self._conflict_repo.list_conflicts(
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
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
    ) -> IngestDraftDTO:
        return await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)

    async def patch_draft(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
        body: PatchIngestRequest,
        request_id: str | None = None,
    ) -> IngestDraftDTO:
        draft, conflicts, extracted_text = await self._load_draft_with_context(
            conn,
            ingest_id=ingest_id,
            auth=auth,
        )
        if draft["status"] != "AWAITING_REVIEW":
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="INVALID_DRAFT_STATUS",
                detail=f"Cannot edit draft in status {draft['status']}.",
                extra={"latest_draft": _draft_to_dto(draft, conflicts, extracted_text=extracted_text).model_dump(mode="json")},
            )
        if int(draft["review_revision"]) != body.review_revision:
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail=(
                    f"Stale review_revision: expected {body.review_revision}, "
                    f"current {draft['review_revision']}."
                ),
                extra={"latest_draft": _draft_to_dto(draft, conflicts, extracted_text=extracted_text).model_dump(mode="json")},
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
                recheck_res = await self._ai_client.recheck_ingest(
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

        now = self._now()
        try:
            async with conn.transaction():
                updated = await self._ingest_repo.update_draft_review(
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
                new_rev = int(updated["review_revision"])
                if summary_edited:
                    for c in recheck_conflicts:
                        existing_item_id = c.get("existing_item_id")
                        if not existing_item_id:
                            continue
                        await self._conflict_repo.create_conflict(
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
            latest_dto = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail=str(exc),
                extra={"latest_draft": latest_dto.model_dump(mode="json")},
            ) from exc
        except InvalidDraftTransitionError as exc:
            latest_dto = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="INVALID_DRAFT_STATUS",
                detail=str(exc),
                extra={"latest_draft": latest_dto.model_dump(mode="json")},
            ) from exc

        return await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)

    async def discard_draft(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        now = self._now()
        storage_keys: list[str] = []

        try:
            async with conn.transaction():
                draft = await self._ingest_repo.get_draft(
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

                await self._ingest_repo.discard_draft(
                    ingest_id=ingest_id,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    expected_revision=expected_revision,
                    now=now,
                    conn=conn,
                )
                await self._job_repo.cancel_jobs_for_ingest(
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
                await self._audit_repo.append_event(
                    action="ingest.discarded",
                    workspace_id=auth.workspace_id,
                    actor_id=auth.user_id,
                    resource_type="ingest_draft",
                    resource_id=str(ingest_id),
                    now=now,
                    conn=conn,
                )
        except RevisionConflictError as exc:
            latest_dto = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail=str(exc),
                extra={"latest_draft": latest_dto.model_dump(mode="json")},
            ) from exc
        except InvalidDraftTransitionError as exc:
            latest_dto = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="INVALID_DRAFT_STATUS",
                detail=str(exc),
                extra={"latest_draft": latest_dto.model_dump(mode="json")},
            ) from exc

        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, storage_keys)
        return {"ingest_id": str(ingest_id), "status": "DISCARDED"}

    async def retry_draft(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
    ) -> IngestDraftDTO:
        now = self._now()
        try:
            async with conn.transaction():
                draft = await self._ingest_repo.retry_draft(
                    ingest_id=ingest_id,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    now=now,
                    conn=conn,
                )
                await self._job_repo.enqueue_job(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    job_type="PROCESS_UPLOAD",
                    ingest_id=ingest_id,
                    target_revision=int(draft["review_revision"]),
                    payload={"retry": True},
                    now=now,
                    conn=conn,
                )
                await self._audit_repo.append_event(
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
            latest_dto = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="INVALID_DRAFT_STATUS",
                detail=str(exc),
                extra={"latest_draft": latest_dto.model_dump(mode="json")},
            ) from exc

        return await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)

    async def _prepare_merge_payload(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        conflict: dict[str, Any],
        draft: dict[str, Any],
        extracted_text: str | None,
        request_id: str | None,
    ) -> dict[str, Any]:
        existing = await self._memory_repo.get_memory_detail(
            item_id=conflict["existing_item_id"],
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            conn=conn,
        )
        existing_version = (existing or {}).get("version") or {}
        return await self._ai_client.generate_merge_draft(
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

    async def resolve_conflict(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        conflict_id: uuid.UUID,
        body: ConflictResolveRequest,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> ConflictResolveResponse:
        req_hash = compute_request_hash(body.model_dump(mode="json"))
        now = self._now()

        if idempotency_key:
            idem = await self._idempotency_repo.get_or_reserve(
                user_id=auth.user_id,
                workspace_id=auth.workspace_id,
                scope=f"conflict_resolve:{conflict_id}",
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

        conflict = await self._conflict_repo.get_conflict(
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

        draft, all_conflicts, extracted_text = await self._load_draft_with_context(
            conn,
            ingest_id=conflict["ingest_id"],
            auth=auth,
        )

        if (
            body.review_revision is not None
            and int(draft["review_revision"]) != body.review_revision
        ):
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail="Stale review_revision for conflict resolution.",
                extra={
                    "latest_draft": _draft_to_dto(
                        draft, all_conflicts, extracted_text=extracted_text
                    ).model_dump(mode="json")
                },
            )

        if conflict["resolution_status"] == "RESOLVED" and conflict["resolution_action"] == body.action:
            draft_dto = _draft_to_dto(draft, all_conflicts, extracted_text=extracted_text)
            res_obj = ConflictResolveResponse(
                conflict_id=conflict["id"],
                status="RESOLVED",
                ingest_id=draft["id"],
                draft=draft_dto,
            )
            if idempotency_key:
                await self._idempotency_repo.store_response(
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
            latest_dto = _draft_to_dto(draft, all_conflicts, extracted_text=extracted_text)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="CONFLICT_NOT_PENDING",
                detail=f"Conflict is already in status {conflict['resolution_status']}.",
                extra={"latest_draft": latest_dto.model_dump(mode="json")},
            )

        merged_payload: dict[str, Any] | None = None
        if body.action == "MERGE":
            merged_payload = await self._prepare_merge_payload(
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

        strategy = self._strategy_factory.get(body.action)
        async with conn.transaction():
            await strategy.apply(
                conn=conn,
                auth=auth,
                conflict=conflict,
                draft=draft,
                merged_payload=merged_payload,
                now=now,
            )
            await self._audit_repo.append_event(
                action=f"conflict.resolved.{body.action.lower()}",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="conflict",
                resource_id=str(conflict_id),
                payload={"ingest_id": str(draft["id"]), "action": body.action},
                now=now,
                conn=conn,
            )
            latest_dto = await self._build_draft_dto(
                conn,
                ingest_id=draft["id"],
                auth=auth,
            )
            res_obj = ConflictResolveResponse(
                conflict_id=conflict_id,
                status="RESOLVED",
                ingest_id=draft["id"],
                draft=latest_dto,
            )
            if idempotency_key:
                await self._idempotency_repo.store_response(
                    user_id=auth.user_id,
                    workspace_id=auth.workspace_id,
                    scope=f"conflict_resolve:{conflict_id}",
                    idempotency_key=idempotency_key,
                    response_status=status.HTTP_200_OK,
                    response_body=res_obj.model_dump(mode="json"),
                    conn=conn,
                )

        if storage_keys_to_delete:
            delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, storage_keys_to_delete)

        return res_obj

    async def confirm_draft(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
        body: ConfirmIngestRequest,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        req_hash = compute_request_hash(body.model_dump(mode="json"))
        now = self._now()
        idem_scope = f"ingest_confirm:{ingest_id}"

        if idempotency_key:
            idem = await self._idempotency_repo.get_or_reserve(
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

        draft, all_conflicts, extracted_text = await self._load_draft_with_context(
            conn,
            ingest_id=ingest_id,
            auth=auth,
        )
        if draft["status"] != "AWAITING_REVIEW":
            latest = _draft_to_dto(draft, all_conflicts, extracted_text=extracted_text)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="INVALID_DRAFT_STATUS",
                detail=f"Draft is in status {draft['status']} and cannot be confirmed.",
                extra={"latest_draft": latest.model_dump(mode="json")},
            )
        if int(draft["review_revision"]) != body.review_revision:
            latest = _draft_to_dto(draft, all_conflicts, extracted_text=extracted_text)
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="REVIEW_REVISION_CONFLICT",
                detail=(
                    f"Stale review_revision: expected {body.review_revision}, "
                    f"current {draft['review_revision']}."
                ),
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
                latest = _draft_to_dto(draft, all_conflicts, extracted_text=extracted_text)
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
            resolved_res = await self.resolve_conflict(
                conn,
                auth=auth,
                conflict_id=discard_item.conflict_id,
                body=ConflictResolveRequest(
                    action="DISCARD_NEW",
                    review_revision=body.review_revision,
                ),
                request_id=request_id,
            )
            assert resolved_res.draft is not None
            payload = resolved_res.draft.model_dump(mode="json")
            if idempotency_key:
                await self._idempotency_repo.store_response(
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
            resolved_res = await self.resolve_conflict(
                conn,
                auth=auth,
                conflict_id=merge_item.conflict_id,
                body=ConflictResolveRequest(
                    action="MERGE",
                    review_revision=body.review_revision,
                ),
                request_id=request_id,
            )
            assert resolved_res.draft is not None
            payload = resolved_res.draft.model_dump(mode="json")
            if idempotency_key:
                await self._idempotency_repo.store_response(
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
                await self._conflict_repo.resolve_conflict(
                    conflict_id=item.conflict_id,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    action=item.action,
                    now=now,
                    conn=conn,
                )

        unresolved = await self._conflict_repo.count_unresolved_mandatory(
            ingest_id=ingest_id,
            review_revision=body.review_revision,
            conn=conn,
        )
        if unresolved > 0:
            latest = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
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
                latest = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
                raise ApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="REVIEW_REVISION_CONFLICT",
                    detail="Draft changed concurrently during confirmation.",
                    extra={"latest_draft": latest.model_dump(mode="json")},
                )

            analyzed_at = locked_draft["analyzed_at"] or locked_draft["created_at"]
            recent_items = await self._memory_repo.get_items_indexed_since(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                since=analyzed_at,
                conn=conn,
            )
            exact_hash_matches = await self._memory_repo.find_exact_hash_matches(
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
                ai_recheck = await self._ai_client.recheck_ingest(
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
                    await self._conflict_repo.create_conflict(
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
                latest_dto = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
                return (
                    status.HTTP_409_CONFLICT,
                    {
                        "code": "PUBLISH_CONFLICT_DETECTED",
                        "detail": "New conflicting knowledge was indexed before confirmation.",
                        "latest_draft": latest_dto.model_dump(mode="json"),
                    },
                )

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

            replace_targets = await self._conflict_repo.get_resolved_actions_for_ingest(
                ingest_id=ingest_id,
                review_revision=body.review_revision,
                actions=["REPLACE_EXISTING"],
                conn=conn,
            )
            replace_item_ids = [str(r["existing_item_id"]) for r in replace_targets]

            await self._job_repo.enqueue_job(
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
            await self._audit_repo.append_event(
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

            latest_dto = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
            resp_payload = latest_dto.model_dump(mode="json")
            if idempotency_key:
                await self._idempotency_repo.store_response(
                    user_id=auth.user_id,
                    workspace_id=auth.workspace_id,
                    scope=idem_scope,
                    idempotency_key=idempotency_key,
                    response_status=status.HTTP_202_ACCEPTED,
                    response_body=resp_payload,
                    conn=conn,
                )
            return status.HTTP_202_ACCEPTED, resp_payload

    async def list_conflicts(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID | None = None,
        resolution_status: str | None = "PENDING",
    ) -> list[IngestConflictDTO]:
        rows = await self._conflict_repo.list_conflicts(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            ingest_id=ingest_id,
            status=resolution_status,
            conn=conn,
        )
        return [_conflict_to_dto(r) for r in rows]


class MemorySearchService:
    """Service handling memories CRUD, authenticated source downloads, search, and dead reports."""

    def __init__(
        self,
        *,
        cfg: Settings,
        ai_client: AiClientProtocol,
        qdrant_store: VectorIndex,
        now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._cfg = cfg
        self._ai_client = ai_client
        self._qdrant_store = qdrant_store
        self._now = now_fn
        self._memory_repo = MemoryRepository()
        self._conv_repo = ConversationRepository()
        self._ingest_repo = IngestRepository()
        self._audit_repo = AuditRepository()

    async def list_memories(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[MemorySummaryDTO], int]:
        rows, total = await self._memory_repo.list_memories(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            query=query,
            limit=max(1, min(100, limit)),
            offset=max(0, offset),
            conn=conn,
        )
        if not rows:
            return [], total

        item_ids = [r["id"] for r in rows]
        chunk_counts = {
            r["item_id"]: int(r["cnt"])
            for r in await conn.fetch(
                """
                SELECT i.id AS item_id, COUNT(mc.id) AS cnt
                FROM items i
                LEFT JOIN memory_chunks mc ON mc.item_version_id = i.current_version_id
                WHERE i.id = ANY($1::uuid[])
                GROUP BY i.id;
                """,
                item_ids,
            )
        }
        source_counts = {
            r["item_id"]: int(r["cnt"])
            for r in await conn.fetch(
                """
                SELECT item_id, COUNT(*) AS cnt
                FROM upload_sources
                WHERE item_id = ANY($1::uuid[]) AND deleted_at IS NULL
                GROUP BY item_id;
                """,
                item_ids,
            )
        }

        summaries = [
            MemorySummaryDTO(
                item_id=r["id"],
                title=str(r.get("title") or "Untitled Memory"),
                summary=r.get("summary"),
                source_kind=str(r.get("source_kind") or "file"),
                lifecycle_status=str(r.get("lifecycle_status") or "INDEXED"),
                topics=list(r.get("topics") or []),
                entities=list(r.get("entities") or []),
                version_number=int(r.get("version_number") or 1),
                chunks_count=chunk_counts.get(r["id"], 0),
                source_count=source_counts.get(r["id"], 0),
                created_at=r["created_at"],
                updated_at=r["updated_at"],
                indexed_at=r.get("indexed_at"),
            )
            for r in rows
        ]
        return summaries, total

    async def get_memory(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
    ) -> MemoryDetailDTO:
        detail = await self._memory_repo.get_memory_detail(
            item_id=item_id,
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            conn=conn,
        )
        if detail is None or detail.get("lifecycle_status") in {"DELETED", "DISCARDED"}:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="MEMORY_NOT_FOUND",
                detail="Memory item not found.",
            )
        ver = detail.get("version") or {}
        sources = [_source_to_dto(s) for s in (detail.get("sources") or [])]
        return MemoryDetailDTO(
            item_id=detail["id"],
            title=str(detail.get("title") or "Untitled Memory"),
            summary=detail.get("summary"),
            source_kind=str(detail.get("source_kind") or "file"),
            lifecycle_status=str(detail.get("lifecycle_status") or "INDEXED"),
            topics=list(ver.get("topics") or []),
            entities=list(ver.get("entities") or []),
            version_number=int(ver.get("version_number") or 1),
            chunks_count=int(detail.get("chunks_count") or 0),
            source_count=len(sources),
            canonical_url=detail.get("canonical_url"),
            created_at=detail["created_at"],
            updated_at=detail["updated_at"],
            indexed_at=ver.get("indexed_at"),
            current_version_id=detail.get("current_version_id"),
            claims=list(ver.get("claims") or []),
            extracted_text=ver.get("extracted_text"),
            sources=sources,
        )

    async def delete_memory(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
    ) -> dict[str, Any]:
        now = self._now()
        storage_keys: list[str] = []

        async with conn.transaction():
            detail = await self._memory_repo.get_memory_detail(
                item_id=item_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                conn=conn,
            )
            if detail is None:
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="MEMORY_NOT_FOUND",
                    detail="Memory item not found.",
                )
            storage_keys = [
                str(s["storage_key"])
                for s in (detail.get("sources") or [])
                if s.get("storage_key")
            ]

            deleted = await self._memory_repo.soft_delete_memory(
                item_id=item_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                now=now,
                conn=conn,
            )
            if deleted is None:
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="MEMORY_NOT_FOUND",
                    detail="Memory item not found.",
                )

            await conn.execute(
                """
                UPDATE upload_sources
                SET deleted_at = $2
                WHERE item_id = $1 AND deleted_at IS NULL;
                """,
                item_id,
                now,
            )
            await self._audit_repo.append_event(
                action="memory.deleted",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="item",
                resource_id=str(item_id),
                payload={"title": detail.get("title")},
                now=now,
                conn=conn,
            )

        await self._qdrant_store.delete_item_vectors(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            item_id=item_id,
        )
        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, storage_keys)
        return {"item_id": str(item_id), "status": "DELETED"}

    async def get_download_source(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> tuple[Path, str, str]:
        row = await conn.fetchrow(
            """
            SELECT us.original_filename, us.detected_mime, us.storage_key
            FROM upload_sources us
            JOIN items i ON i.id = us.item_id
            WHERE us.id = $1
              AND us.item_id = $2
              AND us.workspace_id = $3
              AND us.user_id = $4
              AND us.deleted_at IS NULL
              AND i.deleted_at IS NULL
            LIMIT 1;
            """,
            source_id,
            item_id,
            auth.workspace_id,
            auth.user_id,
        )
        if row is None or not row["storage_key"]:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SOURCE_NOT_FOUND",
                detail="Source file not found.",
            )

        file_path = resolve_source_path(self._cfg.UPLOAD_STORAGE_ROOT, row["storage_key"])
        if not file_path.is_file():
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SOURCE_FILE_MISSING",
                detail="Source file is unavailable on disk.",
            )

        filename = str(row["original_filename"] or file_path.name)
        media_type = str(row["detected_mime"] or "application/octet-stream")
        return file_path, filename, media_type

    async def search(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        query: str,
        category: str = "all",
        limit: int = 20,
        request_id: str | None = None,
    ) -> list[SearchResultDTO]:
        if category not in {"all", "memories", "chats"}:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_SEARCH_CATEGORY",
                detail="category must be one of: all, memories, chats.",
            )
        cleaned = (query or "").strip()
        if not cleaned:
            return []

        clamped_limit = max(1, min(50, int(limit)))
        memory_hits_by_item: dict[uuid.UUID, SearchResultDTO] = {}
        results: list[SearchResultDTO] = []

        if category in {"all", "memories"}:
            fts_rows = await self._memory_repo.search_chunks_fts(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query_text=cleaned,
                limit=clamped_limit,
                conn=conn,
            )
            for r in fts_rows:
                iid = r["item_id"]
                score = float(r.get("fts_score") or 0.0)
                existing = memory_hits_by_item.get(iid)
                if existing is None or score > (existing.score or 0.0):
                    memory_hits_by_item[iid] = SearchResultDTO(
                        id=f"memory:{iid}",
                        category="memories",
                        title=str(r.get("item_title") or "Untitled Memory"),
                        snippet=str(r.get("chunk_text") or r.get("item_summary") or "")[:300],
                        score=score,
                        item_id=iid,
                    )

            # Supplement with ILIKE title/summary matches if FTS returned fewer hits
            title_rows, _ = await self._memory_repo.list_memories(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query=cleaned,
                limit=clamped_limit,
                offset=0,
                conn=conn,
            )
            for r in title_rows:
                iid = r["id"]
                if iid not in memory_hits_by_item:
                    memory_hits_by_item[iid] = SearchResultDTO(
                        id=f"memory:{iid}",
                        category="memories",
                        title=str(r.get("title") or "Untitled Memory"),
                        snippet=str(r.get("summary") or "")[:300],
                        score=0.5,
                        item_id=iid,
                        updated_at=r.get("updated_at"),
                    )

            # Optional semantic merge verified strictly against PG
            try:
                sem_hits = await self._ai_client.semantic_search(
                    workspace_id=str(auth.workspace_id),
                    user_id=str(auth.user_id),
                    query=cleaned,
                    limit=clamped_limit,
                    request_id=request_id,
                )
                version_ids = [
                    h["item_version_id"]
                    for h in sem_hits
                    if h.get("item_version_id")
                ]
                if version_ids:
                    verified_chunks = await self._memory_repo.verify_indexed_chunks(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        item_version_ids=version_ids,
                        conn=conn,
                    )
                    verified_by_ver = {
                        str(c["item_version_id"]): c for c in verified_chunks
                    }
                    for hit in sem_hits:
                        vid = str(hit.get("item_version_id") or "")
                        verified = verified_by_ver.get(vid)
                        if verified is None:
                            continue
                        iid = verified["item_id"]
                        sem_score = float(hit.get("score") or 0.0)
                        prev = memory_hits_by_item.get(iid)
                        if prev is None or sem_score > (prev.score or 0.0):
                            memory_hits_by_item[iid] = SearchResultDTO(
                                id=f"memory:{iid}",
                                category="memories",
                                title=str(verified.get("item_title") or "Untitled Memory"),
                                snippet=str(
                                    hit.get("snippet")
                                    or verified.get("chunk_text")
                                    or verified.get("item_summary")
                                    or ""
                                )[:300],
                                score=sem_score,
                                item_id=iid,
                            )
            except AiServiceError:
                pass

            results.extend(memory_hits_by_item.values())

        if category in {"all", "chats"}:
            chat_rows = await self._conv_repo.search_conversations(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query_text=cleaned,
                limit=clamped_limit,
                conn=conn,
            )
            for c in chat_rows:
                cid = c["conversation_id"]
                results.append(
                    SearchResultDTO(
                        id=f"chat:{cid}",
                        category="chats",
                        title=str(c.get("title") or "Chat"),
                        snippet=str(c.get("matched_content") or "")[:300],
                        score=0.4,
                        conversation_id=cid,
                        updated_at=c.get("last_message_at"),
                    )
                )

        results.sort(key=lambda r: float(r.score or 0.0), reverse=True)
        return results[:clamped_limit]

    async def list_dead_reports(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
    ) -> list[DeadReportDTO]:
        failed_drafts = await self._ingest_repo.list_drafts(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            status_filter="failed",
            limit=50,
            offset=0,
            conn=conn,
        )
        reports: list[DeadReportDTO] = []
        for d in failed_drafts:
            sources = d.get("sources") or []
            source_label = "pasted_text"
            if sources and sources[0].get("original_filename"):
                source_label = str(sources[0]["original_filename"])
            reports.append(
                DeadReportDTO(
                    id=d["id"],
                    ingest_id=d["id"],
                    user_id=auth.user_id,
                    source_url=source_label,
                    error_code=str(d.get("failure_code") or "INGEST_FAILED"),
                    error_message=str(
                        d.get("failure_message") or "Ingestion failed during processing."
                    ),
                    retry_count=0,
                    failed_at=d["updated_at"],
                    status=str(d["status"]),
                )
            )
        return reports
