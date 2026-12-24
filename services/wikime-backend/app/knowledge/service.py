"""Application services for knowledge ingestion, review, conflicts, memories, and search."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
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

logger = logging.getLogger(__name__)

_QDRANT_SINGLETON: QdrantVectorStore | None = None


async def _notify_knowledge_worker(cfg: Settings) -> None:
    """Publish a best-effort post-commit wake signal for knowledge_jobs workers."""
    await wake.publish_wake_signal(
        cfg.REDIS_URL,
        wake.WAKE_CHANNEL_KNOWLEDGE,
        enabled=cfg.REDIS_ENABLED and cfg.REDIS_WAKE_ENABLED,
    )


def get_qdrant_store() -> VectorIndex:
    """FastAPI dependency returning the QdrantVectorStore singleton."""
    global _QDRANT_SINGLETON
    if _QDRANT_SINGLETON is None:
        cfg = get_settings()
        _QDRANT_SINGLETON = QdrantVectorStore(
            url=cfg.QDRANT_URL.strip() or "http://qdrant:6333",
            api_key=cfg.QDRANT_API_KEY.strip() or None,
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


_UNVERIFIED_ASSERTION_STATUSES: tuple[str, ...] = (
    "PENDING",
    "PARTIALLY_SUPPORTED",
    "CONTRADICTED",
    "NOT_SUPPORTED",
)


def _compute_analysis_status(draft: dict[str, Any]) -> str:
    status_val = str(draft.get("status") or "")
    if status_val == "FAILED":
        return "FAILED"
    src_rev_id = draft.get("source_revision_id")
    analyzed_src_rev_id = draft.get("analyzed_source_revision_id")
    if (
        src_rev_id is not None
        and analyzed_src_rev_id is not None
        and analyzed_src_rev_id != src_rev_id
    ):
        return "STALE"
    if status_val in {"QUEUED", "EXTRACTING", "ANALYZING"}:
        return "PENDING"
    if src_rev_id is not None:
        if (
            analyzed_src_rev_id == src_rev_id
            and status_val in {"AWAITING_REVIEW", "INDEXING", "INDEXED"}
        ):
            return "CURRENT"
        return "STALE"
    if (
        status_val in {"AWAITING_REVIEW", "INDEXING", "INDEXED"}
        and draft.get("analyzed_at") is not None
    ):
        return "CURRENT"
    return "NOT_ANALYZED"


def _assertion_to_dto(assertion: dict[str, Any]) -> AssertionPreviewDTO:
    verification_status = str(assertion.get("verification_status") or "PENDING")
    is_retrieval_aid = (
        bool(assertion["is_retrieval_aid"])
        if "is_retrieval_aid" in assertion
        else verification_status == "SUPPORTED"
    )
    excerpts = [
        EvidenceExcerptDTO(
            span_id=ev["span_id"],
            block_id=ev["block_id"],
            block_type=ev.get("block_type"),
            start=int(ev["char_start"] if "char_start" in ev else ev["start"]),
            end=int(ev["char_end"] if "char_end" in ev else ev["end"]),
            quotation=str(ev["quotation"]),
            heading_path=list(ev.get("heading_path") or []),
        )
        for ev in (assertion.get("evidence_excerpts") or [])
    ]
    return AssertionPreviewDTO(
        assertion_id=assertion["id"],
        source_revision_id=assertion["source_revision_id"],
        text=str(assertion["assertion_text"]),
        kind=str(assertion["assertion_kind"]),
        polarity=str(assertion.get("polarity") or "affirmative"),
        verification_status=verification_status,
        is_retrieval_aid=is_retrieval_aid,
        conditions=list(assertion.get("conditions") or []),
        quantities_and_units=list(assertion.get("quantities_and_units") or []),
        attribution=assertion.get("attribution"),
        explicit_time=assertion.get("explicit_time"),
        verification_issues=list(assertion.get("verification_issues") or []),
        evidence_excerpts=excerpts,
    )


def _build_extraction_warnings(
    assertions: Sequence[AssertionPreviewDTO],
) -> list[dict[str, Any]]:
    return [
        {
            "type": "UNVERIFIED_ASSERTION",
            "assertion_id": str(item.assertion_id),
            "verification_status": item.verification_status,
            "text": item.text,
            "issues": list(item.verification_issues),
        }
        for item in assertions
        if item.verification_status != "SUPPORTED"
    ]


def _draft_to_dto(
    draft: dict[str, Any],
    conflicts: Sequence[dict[str, Any]] = (),
    *,
    extracted_text: str | None = None,
    assertion_previews: Sequence[AssertionPreviewDTO] = (),
    total_assertions_count: int = 0,
    extraction_warnings: Sequence[dict[str, Any]] = (),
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

    draft_status = str(draft["status"])
    raw_source_state = draft.get("source_state")
    effective_source_state = (
        str(raw_source_state)
        if raw_source_state in {"source_searchable", "organizing", "needs_review", "failed"}
        else None
    )
    display_stage, display_message, can_review, can_retry = project_ingest_display(
        draft_status,
        failure_message=draft.get("failure_message"),
        retryable=bool(draft.get("retryable", False)),
        source_state=effective_source_state,
        enrichment_status=draft.get("enrichment_status"),
    )
    conv_uuid = _parse_optional_uuid(draft.get("conversation_id"))

    return IngestDraftDTO(
        ingest_id=draft["id"],
        item_id=draft.get("item_id"),
        item_version_id=draft.get("item_version_id"),
        status=draft_status,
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
        source_revision_id=draft.get("source_revision_id"),
        analyzed_source_revision_id=draft.get("analyzed_source_revision_id"),
        analysis_revision=draft.get("analyzed_knowledge_revision"),
        analysis_status=_compute_analysis_status(draft),
        assertion_previews=list(assertion_previews),
        total_assertions_count=int(total_assertions_count),
        extraction_warnings=list(extraction_warnings),
        expires_at=draft.get("expires_at"),
        display_stage=display_stage,
        display_message=display_message,
        can_review=can_review,
        can_retry=can_retry,
        conversation_id=conv_uuid,
        chat_id=conv_uuid.hex if conv_uuid else None,
    )


def _parse_optional_uuid(value: Any) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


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
        evidence_repo: KnowledgeEvidenceRepository | None = None,
    ) -> None:
        self._conflict_repo = conflict_repo
        self._evidence_repo = evidence_repo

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

        merge_sources_raw = merged_payload.get("merge_sources")
        merge_sources = dict(merge_sources_raw) if isinstance(merge_sources_raw, dict) else {}
        existing_source_revision_ids = [
            str(x) for x in (merge_sources.get("existing_source_revision_ids") or [])
        ]
        incoming_source_revision_ids = [
            str(x) for x in (merge_sources.get("incoming_source_revision_ids") or [])
        ]
        applied_decision_ids = [
            str(x) for x in (merge_sources.get("applied_decision_ids") or [])
        ]
        unresolved_disagreement = bool(merge_sources.get("unresolved_disagreement", False))

        version_metadata = {
            "merge_source_ingest_id": str(draft["id"]),
            "merge_sources": {
                "existing_source_revision_ids": existing_source_revision_ids,
                "incoming_source_revision_ids": incoming_source_revision_ids,
                "applied_decision_ids": applied_decision_ids,
                "unresolved_disagreement": unresolved_disagreement,
            },
        }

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
            encode_jsonb(version_metadata, default={}),
            conflict.get("existing_version_id"),
            now,
        )
        assert version_row is not None
        merged_version_id = version_row["id"]

        old_source_revision_id = draft.get("source_revision_id")
        new_source_revision_id: uuid.UUID | None = None
        base_version_id = conflict.get("existing_version_id")
        if base_version_id is None:
            base_version_id = await conn.fetchval(
                """
                SELECT current_version_id
                FROM items
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3 AND deleted_at IS NULL;
                """,
                existing_item_id,
                auth.workspace_id,
                auth.user_id,
            )
        if self._evidence_repo is not None:
            if old_source_revision_id is not None:
                correction_text = (
                    merged_text or merged_summary or merged_title or "Merged Memory"
                ).strip() or "Merged Memory"
                merged_rev = await self._evidence_repo.create_user_correction_revision(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    ingest_id=draft["id"],
                    correction_text=correction_text,
                    predecessor_revision_id=old_source_revision_id,
                    metadata={
                        "merge_conflict_id": str(conflict["id"]),
                        "existing_item_id": str(existing_item_id),
                        "existing_version_id": (
                            str(base_version_id) if base_version_id is not None else None
                        ),
                        "expected_version_id": (
                            str(base_version_id) if base_version_id is not None else None
                        ),
                        "existing_source_revision_ids": existing_source_revision_ids,
                        "incoming_source_revision_ids": incoming_source_revision_ids,
                        "applied_decision_ids": applied_decision_ids,
                        "unresolved_disagreement": unresolved_disagreement,
                        "review_revision": int(draft["review_revision"]) + 1,
                    },
                    now=now,
                    conn=conn,
                )
                new_source_revision_id = merged_rev["id"]

            candidate_sources: list[dict[str, Any]] = []
            seen_rev_strs: set[str] = set()
            for rev_str in existing_source_revision_ids:
                if rev_str and rev_str not in seen_rev_strs:
                    seen_rev_strs.add(rev_str)
                    candidate_sources.append(
                        {"source_revision_id": rev_str, "source_role": "merged"}
                    )
            for rev_str in incoming_source_revision_ids:
                if rev_str and rev_str not in seen_rev_strs:
                    seen_rev_strs.add(rev_str)
                    candidate_sources.append(
                        {"source_revision_id": rev_str, "source_role": "merged"}
                    )
            if new_source_revision_id is not None:
                new_rev_str = str(new_source_revision_id)
                if new_rev_str not in seen_rev_strs:
                    seen_rev_strs.add(new_rev_str)
                    candidate_sources.append(
                        {"source_revision_id": new_source_revision_id, "source_role": "correction"}
                    )

            if candidate_sources:
                parsed_uuids = [
                    u
                    for u in (_parse_optional_uuid(s["source_revision_id"]) for s in candidate_sources)
                    if u is not None
                ]
                valid_rows = await conn.fetch(
                    """
                    SELECT id
                    FROM knowledge_source_revisions
                    WHERE id = ANY($1::uuid[])
                      AND workspace_id = $2
                      AND user_id = $3
                      AND deleted_at IS NULL;
                    """,
                    parsed_uuids,
                    auth.workspace_id,
                    auth.user_id,
                )
                valid_ids = {r["id"] for r in valid_rows}
                valid_sources = [
                    s
                    for s in candidate_sources
                    if _parse_optional_uuid(s["source_revision_id"]) in valid_ids
                ]
                if valid_sources:
                    await self._evidence_repo.record_memory_version_sources(
                        item_version_id=merged_version_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        sources=valid_sources,
                        now=now,
                        conn=conn,
                    )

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
                source_revision_id = COALESCE($11, source_revision_id),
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
            new_source_revision_id,
        )
        assert updated_row is not None
        updated_draft = dict(updated_row)
        for jf in ("proposed_topics", "proposed_entities", "proposed_claims", "warnings"):
            updated_draft[jf] = decode_jsonb(updated_draft.get(jf), default=[])
        updated_draft["sources"] = draft.get("sources") or []

        new_rev = int(updated_draft["review_revision"])
        await self._conflict_repo.supersede_old_conflicts(
            ingest_id=draft["id"],
            below_revision=new_rev,
            now=now,
            conn=conn,
        )
        if old_source_revision_id is not None:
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
                old_source_revision_id,
                new_rev,
                now,
                auth.workspace_id,
                auth.user_id,
            )
        return updated_draft


class ConflictStrategyFactory:
    """Factory selecting the ConflictActionStrategy for a resolution action."""

    def __init__(
        self,
        conflict_repo: ConflictRepository,
        ingest_repo: IngestRepository,
        job_repo: JobRepository,
        evidence_repo: KnowledgeEvidenceRepository | None = None,
    ) -> None:
        self._strategies: dict[str, ConflictActionStrategy] = {
            "KEEP_BOTH": _KeepOrReplaceStrategy("KEEP_BOTH", conflict_repo),
            "REPLACE_EXISTING": _KeepOrReplaceStrategy("REPLACE_EXISTING", conflict_repo),
            "DISCARD_NEW": _DiscardNewStrategy(conflict_repo, ingest_repo, job_repo),
            "MERGE": _MergeStrategy(conflict_repo, evidence_repo),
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
        self._evidence_repo = KnowledgeEvidenceRepository()
        self._units_repo = KnowledgeUnitsRepository()
        self._idempotency_repo = IdempotencyRepository()
        self._audit_repo = AuditRepository()
        self._strategy_factory = ConflictStrategyFactory(
            self._conflict_repo,
            self._ingest_repo,
            self._job_repo,
            self._evidence_repo,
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
        self,
        conn: asyncpg.Connection,
        *,
        draft: dict[str, Any],
        auth: AuthContext,
    ) -> tuple[list[AssertionPreviewDTO], int, list[dict[str, Any]]]:
        source_revision_id = draft.get("source_revision_id")
        if source_revision_id is None:
            return [], 0, []
        rows, total_count = await self._evidence_repo.list_assertions_for_source_revision(
            source_revision_id=source_revision_id,
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            limit=10,
            offset=0,
            conn=conn,
        )
        previews = [_assertion_to_dto(row) for row in rows]
        if total_count > len(previews):
            unverified_rows, _ = await self._evidence_repo.list_assertions_for_source_revision(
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
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        draft: dict[str, Any],
        conflicts: Sequence[dict[str, Any]],
        extracted_text: str | None,
    ) -> IngestDraftDTO:
        previews, total_count, extraction_warnings = await self._load_draft_assertion_summary(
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
        return await self._draft_dto_from_context(
            conn,
            auth=auth,
            draft=draft,
            conflicts=conflicts,
            extracted_text=extracted_text,
        )

    async def submit_ingest(
        self,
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
            validate_pasted_text_limit(text, max_chars=self._cfg.MAX_SOURCE_CHARS)
        except Exception:
            await asyncio.to_thread(
                delete_staged_files,
                self._cfg.UPLOAD_STORAGE_ROOT,
                staged_keys,
            )
            raise

        if cleaned_text is None and not staged_files:
            await asyncio.to_thread(
                delete_staged_files,
                self._cfg.UPLOAD_STORAGE_ROOT,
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

        now = self._now()
        replay_result: tuple[int, dict[str, Any]] | None = None
        response_obj: dict[str, Any] | None = None
        conv_repo = ConversationRepository()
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
                        replay_result = (
                            int(idem.record["response_status"] or 202),
                            dict(idem.record["response_body"] or {}),
                        )
                    elif idem.status == "conflict":
                        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="IDEMPOTENCY_KEY_CONFLICT",
                            detail="Idempotency-Key already used with a different payload.",
                        )
                    elif idem.status == "in_progress":
                        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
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

                    draft = await self._ingest_repo.create_draft(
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
                        await self._idempotency_repo.store_response(
                            user_id=auth.user_id,
                            workspace_id=auth.workspace_id,
                            scope="ingest_submit",
                            idempotency_key=idempotency_key,
                            response_status=status.HTTP_202_ACCEPTED,
                            response_body=response_obj,
                            conn=conn,
                        )
        except Exception:
            delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
            raise

        if replay_result is not None:
            return replay_result
        await _notify_knowledge_worker(self._cfg)
        assert response_obj is not None
        return status.HTTP_202_ACCEPTED, response_obj

    async def submit_ingest_batch(
        self,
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
            validate_pasted_text_limit(text, max_chars=self._cfg.MAX_SOURCE_CHARS)
        except Exception:
            await asyncio.to_thread(
                delete_staged_files,
                self._cfg.UPLOAD_STORAGE_ROOT,
                staged_keys,
            )
            raise

        if cleaned_text is None and not staged_files:
            await asyncio.to_thread(
                delete_staged_files,
                self._cfg.UPLOAD_STORAGE_ROOT,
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

        now = self._now()
        replay_result: tuple[int, dict[str, Any]] | None = None
        response_obj: dict[str, Any] | None = None
        conv_repo = ConversationRepository()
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
                        replay_result = (
                            int(idem.record["response_status"] or 202),
                            dict(idem.record["response_body"] or {}),
                        )
                    elif idem.status == "conflict":
                        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="IDEMPOTENCY_KEY_CONFLICT",
                            detail="Idempotency-Key already used with a different payload.",
                        )
                    elif idem.status == "in_progress":
                        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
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

                    batch_result = await self._ingest_repo.create_batch_with_separate_sources(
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

                        job = await self._job_repo.enqueue_job(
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
                        await self._audit_repo.append_event(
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
                            )
                        )

                    response_obj = IngestBatchSubmitResponse(
                        batch_id=batch_id,
                        items=items,
                        rejected_files=normalized_rejected,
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
        except Exception:
            delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, staged_keys)
            raise

        if replay_result is not None:
            return replay_result
        await _notify_knowledge_worker(self._cfg)
        assert response_obj is not None
        return status.HTTP_202_ACCEPTED, response_obj

    async def list_drafts(
        self,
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
        drafts = await self._ingest_repo.list_drafts(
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

    async def list_draft_assertions(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
        limit: int = 20,
        offset: int = 0,
    ) -> IngestAssertionListResponse:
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
        rows, total = await self._evidence_repo.list_assertions_for_source_revision(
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

    async def _verify_draft_supersedes_targets(
        self,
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
                    await self._evidence_repo.verify_supersedes_targets(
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
                            await self._evidence_repo.verify_supersedes_targets(
                                assertion_ids=[target_id],
                                workspace_id=auth.workspace_id,
                                user_id=auth.user_id,
                                allowed_item_id=draft["item_id"],
                                conn=conn,
                            )
                        except LookupError:
                            await self._evidence_repo.verify_supersedes_targets(
                                assertion_ids=[target_id],
                                workspace_id=auth.workspace_id,
                                user_id=auth.user_id,
                                allowed_source_revision_ids=[draft["source_revision_id"]],
                                conn=conn,
                            )
            elif draft.get("source_revision_id") is not None:
                await self._evidence_repo.verify_supersedes_targets(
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
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
        body: IngestCorrectionRequest,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        req_hash = compute_request_hash(body.model_dump(mode="json"))
        now = self._now()
        idem_scope = f"ingest_correction:{ingest_id}"
        normalized_supersedes = [
            str(aid) for aid in dict.fromkeys(body.supersedes_assertion_ids)
        ]

        replay_result: tuple[int, dict[str, Any]] | None = None
        resp_dict: dict[str, Any] | None = None
        try:
            async with conn.transaction():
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
                    draft, conflicts, extracted_text = await self._load_draft_with_context(
                        conn,
                        ingest_id=ingest_id,
                        auth=auth,
                    )
                    if draft["status"] != "AWAITING_REVIEW":
                        latest = await self._draft_dto_from_context(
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
                        latest = await self._draft_dto_from_context(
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

                    await self._verify_draft_supersedes_targets(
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

                    new_rev = await self._evidence_repo.create_user_correction_revision(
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
                    updated = await self._ingest_repo.apply_draft_correction(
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

                    job = await self._job_repo.enqueue_job(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        job_type="PROCESS_UPLOAD",
                        ingest_id=ingest_id,
                        target_revision=int(updated["review_revision"]),
                        payload=job_payload,
                        now=now,
                        conn=conn,
                    )
                    await self._audit_repo.append_event(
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
                        await self._idempotency_repo.store_response(
                            user_id=auth.user_id,
                            workspace_id=auth.workspace_id,
                            scope=idem_scope,
                            idempotency_key=idempotency_key,
                            response_status=status.HTTP_202_ACCEPTED,
                            response_body=resp_dict,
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

        if replay_result is not None:
            return replay_result
        await _notify_knowledge_worker(self._cfg)
        assert resp_dict is not None
        return status.HTTP_202_ACCEPTED, resp_dict

    async def submit_memory_correction(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
        body: MemoryCorrectionRequest,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        req_hash = compute_request_hash(body.model_dump(mode="json"))
        now = self._now()
        idem_scope = f"memory_correction:{item_id}"
        normalized_supersedes = [
            str(aid) for aid in dict.fromkeys(body.supersedes_assertion_ids)
        ]

        replay_result: tuple[int, dict[str, Any]] | None = None
        resp_dict: dict[str, Any] | None = None
        async with conn.transaction():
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
                memory = await self._memory_repo.get_memory_detail(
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
                        await self._evidence_repo.verify_supersedes_targets(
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

                rev = await self._evidence_repo.create_user_correction_revision(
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
                draft = await self._ingest_repo.create_correction_draft(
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

                job = await self._job_repo.enqueue_job(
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
                await self._audit_repo.append_event(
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
                    await self._idempotency_repo.store_response(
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
        await _notify_knowledge_worker(self._cfg)
        assert resp_dict is not None
        return status.HTTP_202_ACCEPTED, resp_dict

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
            latest = await self._draft_dto_from_context(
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
            latest = await self._draft_dto_from_context(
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
            self._cfg.is_accuracy_v2_enabled_for_workspace(auth.workspace_id)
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

        await _notify_knowledge_worker(self._cfg)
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

        ai_result = await self._ai_client.generate_merge_draft(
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
        self,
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
        self,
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
                await self._evidence_repo.verify_supersedes_targets(
                    assertion_ids=[target_assertion_id],
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    allowed_item_id=conflict["existing_item_id"],
                    conn=conn,
                )
                if body.incoming_assertion_id is not None:
                    await self._evidence_repo.verify_supersedes_targets(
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
                    await self._evidence_repo.verify_supersedes_targets(
                        assertion_ids=[body.target_assertion_id],
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        allowed_item_id=conflict["existing_item_id"],
                        conn=conn,
                    )
                if body.incoming_assertion_id is not None:
                    await self._evidence_repo.verify_supersedes_targets(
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
            found_incoming = await self._evidence_repo.get_assertions_by_ids(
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
        self,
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

    async def _release_idempotency_reservation(
        self,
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

    @staticmethod
    def _unit_row_to_dto(row: Mapping[str, Any] | asyncpg.Record) -> KnowledgeUnitDTO:
        data = dict(row)
        return KnowledgeUnitDTO(
            id=data["id"],
            build_id=data.get("build_id"),
            item_id=data.get("item_id"),
            item_version_id=data.get("item_version_id"),
            source_revision_id=data.get("source_revision_id"),
            section_id=data.get("section_id"),
            extraction_origin=str(data.get("extraction_origin") or "bounded_ai"),
            unit_type=str(data["unit_type"]),
            subject=str(data.get("subject") or ""),
            subject_scope=str(data.get("subject_scope") or "unknown"),
            attributed_speaker=data.get("attributed_speaker"),
            epistemic_status=str(data.get("epistemic_status") or "unknown"),
            stated_source_date=data.get("stated_source_date"),
            event_at=data.get("event_at"),
            due_at=data.get("due_at"),
            valid_from=data.get("valid_from"),
            valid_to=data.get("valid_to"),
            date_precision=str(data.get("date_precision") or "none"),
            raw_time_expression=data.get("raw_time_expression"),
            exact_text=str(data["exact_text"]),
            related_entities=list(decode_jsonb(data.get("related_entities"), default=[])),
            source_spans=list(decode_jsonb(data.get("source_spans"), default=[])),
            confidence=float(data["confidence"]) if data.get("confidence") is not None else None,
            publication_state=str(data.get("publication_state") or "AUTO_PUBLISHED"),
            review_reason=data.get("review_reason"),
            superseded_by_unit_id=data.get("superseded_by_unit_id"),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )

    async def list_draft_units(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        ingest_id: uuid.UUID,
        publication_state: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> UnitListResponse:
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
        source_revision_id = draft.get("source_revision_id")
        item_id = draft.get("item_id")
        if source_revision_id is None and item_id is None:
            return UnitListResponse(ingest_id=ingest_id, items=[], total=0)

        normalized_state = publication_state.strip().upper() if publication_state else None
        if normalized_state == "NEEDS_REVIEW":
            fetch_limit = min(max(offset + limit + 1, 500), 5000)
            pending_rows = await self._units_repo.list_review_pending_units(
                auth.workspace_id,
                auth.user_id,
                item_id=None if source_revision_id is not None else item_id,
                ingest_id=ingest_id if source_revision_id is not None else None,
                limit=fetch_limit,
                conn=conn,
            )
            if source_revision_id is not None:
                pending_rows = [
                    r for r in pending_rows if r.get("source_revision_id") == source_revision_id
                ]
            pending_rows.sort(
                key=lambda r: (r.get("created_at") or datetime.min.replace(tzinfo=UTC), str(r["id"]))
            )
            total = len(pending_rows)
            page = pending_rows[offset : offset + limit]
            return UnitListResponse(
                ingest_id=ingest_id,
                items=[self._unit_row_to_dto(r) for r in page],
                total=total,
            )

        conditions = ["workspace_id = $1", "user_id = $2"]
        params: list[Any] = [auth.workspace_id, auth.user_id]
        if source_revision_id is not None:
            params.append(source_revision_id)
            conditions.append(f"source_revision_id = ${len(params)}")
        else:
            params.append(item_id)
            conditions.append(f"item_id = ${len(params)}")
        if normalized_state:
            params.append(normalized_state)
            conditions.append(f"publication_state = ${len(params)}")
        where_clause = " AND ".join(conditions)
        total = int(
            await conn.fetchval(
                f"SELECT COUNT(*) FROM knowledge_units WHERE {where_clause};",
                *params,
            )
            or 0
        )
        params.extend([limit, offset])
        rows = await conn.fetch(
            f"""
            SELECT *
            FROM knowledge_units
            WHERE {where_clause}
            ORDER BY created_at ASC, id ASC
            LIMIT ${len(params) - 1} OFFSET ${len(params)};
            """,
            *params,
        )
        return UnitListResponse(
            ingest_id=ingest_id,
            items=[self._unit_row_to_dto(r) for r in rows],
            total=total,
        )

    async def decide_draft_unit(
        self,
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
        now = self._now()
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

            if body.action == "mark_not_personal":
                updated_row = await self._units_repo.decide_unit_review(
                    unit_id,
                    auth.workspace_id,
                    auth.user_id,
                    "confirm",
                    subject_scope="general_reference",
                    now=now,
                    conn=conn,
                )
            else:
                updated_row = await self._units_repo.decide_unit_review(
                    unit_id,
                    auth.workspace_id,
                    auth.user_id,
                    body.action,
                    correction_text=(
                        (body.corrected_text or "").strip()
                        if body.action == "edit_correction"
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
            await self._audit_repo.append_event(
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
            unit_dto = self._unit_row_to_dto(updated_row)
            return UnitDecisionResponse(
                unit_id=unit_id,
                ingest_id=ingest_id,
                action=body.action,
                publication_state=unit_dto.publication_state,
                subject_scope=unit_dto.subject_scope,
                superseded_by_unit_id=superseded_by_id,
                unit=unit_dto,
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
        idem_scope = f"conflict_resolve:{conflict_id}"
        reserved_new_key = False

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
            return await self._resolve_conflict_inner(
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
                await self._release_idempotency_reservation(
                    conn,
                    auth=auth,
                    scope=idem_scope,
                    idempotency_key=idempotency_key,
                )
            raise

    async def _resolve_conflict_inner(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        conflict_id: uuid.UUID,
        body: ConflictResolveRequest,
        idempotency_key: str | None,
        request_id: str | None,
        now: datetime,
    ) -> ConflictResolveResponse:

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
            latest_dto = await self._draft_dto_from_context(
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
            draft_dto = await self._draft_dto_from_context(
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
                mva_rows = await self._evidence_repo.list_memory_version_assertions(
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
            latest_dto = await self._draft_dto_from_context(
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
            await self._check_expected_memory_version(
                conn,
                item_id=conflict["existing_item_id"],
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                expected_version_id=body.expected_version_id,
                for_update=False,
            )

        assertion_ctx: dict[str, Any] = {}
        if body.target_scope == "assertion":
            assertion_ctx = await self._validate_assertion_scope_params(
                conn,
                auth=auth,
                conflict=conflict,
                draft=draft,
                body=body,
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
        resolved_relationship_id: uuid.UUID | None = None
        superseded_assertion_id: uuid.UUID | None = None
        preserved_assertion_ids: list[uuid.UUID] = []

        async with conn.transaction():
            current_item_ver_id = await self._check_expected_memory_version(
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
                    effective_rel_id = await self._update_assertion_relationship_decision(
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
                        replace_res = await self._evidence_repo.replace_single_assertion(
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
                        await self._evidence_repo.record_memory_version_assertions(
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

                    await self._conflict_repo.resolve_conflict(
                        conflict_id=conflict["id"],
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        action="REPLACE_EXISTING",
                        now=now,
                        conn=conn,
                    )
                    superseded_assertion_id = target_aid
                    if existing_version_id is not None:
                        mva_rows = await self._evidence_repo.list_memory_version_assertions(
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
                    resolved_relationship_id = await self._update_assertion_relationship_decision(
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
                        mva_rows = await self._evidence_repo.list_memory_version_assertions(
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
                    resolved_relationship_id = await self._update_assertion_relationship_decision(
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

            await self._audit_repo.append_event(
                action=f"conflict.resolved.{body.action.lower()}",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="conflict",
                resource_id=str(conflict_id),
                payload=audit_payload,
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
                target_scope=body.target_scope,
                relationship_id=resolved_relationship_id,
                superseded_assertion_id=superseded_assertion_id,
                preserved_assertion_ids=preserved_assertion_ids,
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
        started_mono = time.perf_counter()
        req_hash = compute_request_hash(body.model_dump(mode="json"))
        now = self._now()
        idem_scope = f"ingest_confirm:{ingest_id}"
        reserved_new_key = False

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
            reserved_new_key = True

        try:
            result = await self._confirm_draft_inner(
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
                await self._release_idempotency_reservation(
                    conn,
                    auth=auth,
                    scope=idem_scope,
                    idempotency_key=idempotency_key,
                )
            raise

        if reserved_new_key and idempotency_key and result[0] >= 400:
            await self._release_idempotency_reservation(
                conn,
                auth=auth,
                scope=idem_scope,
                idempotency_key=idempotency_key,
            )
        return result

    async def _confirm_draft_inner(
        self,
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

        draft, all_conflicts, extracted_text = await self._load_draft_with_context(
            conn,
            ingest_id=ingest_id,
            auth=auth,
        )
        if draft["status"] != "AWAITING_REVIEW":
            latest = await self._draft_dto_from_context(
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
            latest = await self._draft_dto_from_context(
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
            latest = await self._draft_dto_from_context(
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
                latest = await self._draft_dto_from_context(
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
            resolved_res = await self.resolve_conflict(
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
                if item.target_scope == "assertion" or item.expected_version_id is not None:
                    await self.resolve_conflict(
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
                latest = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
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
                latest = await self._build_draft_dto(conn, ingest_id=ingest_id, auth=auth)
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
                confirm_result = (status.HTTP_202_ACCEPTED, resp_payload)

        assert confirm_result is not None
        if confirm_result[0] == status.HTTP_202_ACCEPTED:
            await _notify_knowledge_worker(self._cfg)
        confirm_accept_ms = round((time.perf_counter() - started_mono) * 1000.0, 2)
        logger.info(
            "Ingest confirm processed ingest_id=%s status=%d confirm_accept_ms=%.2f",
            ingest_id,
            confirm_result[0],
            confirm_accept_ms,
        )
        return confirm_result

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
        self._sections_repo = KnowledgeSectionsRepository()
        self._conv_repo = ConversationRepository()
        self._ingest_repo = IngestRepository()
        self._audit_repo = AuditRepository()
        self._evidence_repo = KnowledgeEvidenceRepository()
        self._tag_sync_repo = KnowledgeTagSyncRepository()
        self._job_repo = JobRepository()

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
        current_version_id = detail.get("current_version_id")
        if current_version_id is not None:
            source_stats = await conn.fetchrow(
                """
                SELECT
                    COUNT(*)::int AS total_sources,
                    COUNT(*) FILTER (WHERE ksr.deleted_at IS NULL)::int AS active_sources
                FROM memory_version_sources mvs
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = mvs.source_revision_id
                 AND ksr.workspace_id = mvs.workspace_id
                 AND ksr.user_id = mvs.user_id
                WHERE mvs.item_version_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3;
                """,
                current_version_id,
                auth.workspace_id,
                auth.user_id,
            )
            if (
                source_stats is not None
                and int(source_stats["total_sources"] or 0) > 0
                and int(source_stats["active_sources"] or 0) == 0
            ):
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

            await self._evidence_repo.revoke_memory_and_prune_unreferenced_sources(
                item_id=item_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                deleted_at=now,
                conn=conn,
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

        try:
            await self._qdrant_store.delete_item_vectors(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                item_id=item_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Vector purge failed during delete_memory for item %s; enqueuing REBUILD_VECTORS: %s",
                item_id,
                exc,
            )
            await self._job_repo.enqueue_job(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                job_type="REBUILD_VECTORS",
                max_attempts=3,
                payload={"item_ids": [str(item_id)], "reason": "MEMORY_DELETED"},
                now=self._now(),
                conn=conn,
            )
            await _notify_knowledge_worker(self._cfg)
        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, storage_keys)
        return {"item_id": str(item_id), "status": "DELETED"}

    async def update_memory_tags(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
        tags: Sequence[str],
    ) -> MemoryTagsResponse:
        """Replace canonical item tags and bump tag_revision + vector sync job inside conn."""
        try:
            result = await self._tag_sync_repo.set_item_tags(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                item_id=item_id,
                tags=tags,
                conn=conn,
            )
        except InvalidTagError as exc:
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_TAGS",
                detail=str(exc),
            ) from exc
        except LookupError as exc:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="MEMORY_NOT_FOUND",
                detail="Memory item not found.",
            ) from exc

        if result.get("changed"):
            await _notify_knowledge_worker(self._cfg)

        return MemoryTagsResponse(
            item_id=result["item_id"],
            tags=list(result["tags"]),
            tag_revision=int(result["tag_revision"]),
        )

    async def delete_source_revision(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        source_revision_id: uuid.UUID,
        confirm: bool = False,
    ) -> SourceDeleteResponse:
        """Delete a source revision everywhere with explicit confirmation over referencing memories."""
        refs = await self._evidence_repo.list_source_revision_references(
            source_revision_id=source_revision_id,
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            conn=conn,
        )
        if refs is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SOURCE_NOT_FOUND",
                detail="Source revision not found.",
            )

        affected = [
            SourceAffectedMemoryDTO(
                item_id=m["item_id"],
                title=str(m.get("title") or "Untitled Memory"),
                item_version_id=m["item_version_id"],
                source_role=str(m.get("source_role") or "primary"),
                is_current_version=bool(m.get("is_current_version", False)),
            )
            for m in (refs.get("memories") or [])
        ]

        if not confirm:
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="SOURCE_DELETE_CONFIRMATION_REQUIRED",
                detail="Confirm explicit deletion of this source revision across referencing memories.",
                extra={
                    "source_revision_id": str(source_revision_id),
                    "affected_memories": [a.model_dump(mode="json") for a in affected],
                },
            )

        now = self._now()
        async with conn.transaction():
            res = await self._evidence_repo.delete_source_revision_everywhere(
                source_revision_id=source_revision_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                deleted_at=now,
                conn=conn,
            )
            if res is None:
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="SOURCE_NOT_FOUND",
                    detail="Source revision not found.",
                )

            affected_item_ids = list(res.get("affected_item_ids") or [])
            invalidated_build_ids = list(res.get("invalidated_build_ids") or [])

            await conn.execute(
                """
                UPDATE upload_sources us
                SET deleted_at = $4
                FROM knowledge_source_revisions ksr
                WHERE ksr.id = $1
                  AND ksr.workspace_id = $2
                  AND ksr.user_id = $3
                  AND us.ingest_id = ksr.ingest_id
                  AND us.workspace_id = $2
                  AND us.user_id = $3
                  AND us.deleted_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1
                      FROM knowledge_source_revisions other_ksr
                      WHERE other_ksr.ingest_id = ksr.ingest_id
                        AND other_ksr.workspace_id = $2
                        AND other_ksr.user_id = $3
                        AND other_ksr.id <> ksr.id
                        AND other_ksr.deleted_at IS NULL
                  );
                """,
                source_revision_id,
                auth.workspace_id,
                auth.user_id,
                now,
            )

            cleanup_job = await self._job_repo.enqueue_job(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                job_type="REBUILD_VECTORS",
                max_attempts=3,
                payload={
                    "source_revision_id": str(source_revision_id),
                    "item_ids": [str(i) for i in affected_item_ids],
                    "invalidated_build_ids": [str(b) for b in invalidated_build_ids],
                    "reason": "SOURCE_DELETED",
                },
                now=now,
                conn=conn,
            )
            await self._audit_repo.append_event(
                action="source_revision.deleted",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="source_revision",
                resource_id=str(source_revision_id),
                payload={
                    "affected_item_ids": [str(i) for i in affected_item_ids],
                    "invalidated_build_ids": [str(b) for b in invalidated_build_ids],
                    "cleanup_job_id": str(cleanup_job["id"]),
                },
                now=now,
                conn=conn,
            )

        await _notify_knowledge_worker(self._cfg)

        if hasattr(self._qdrant_store, "delete_build_vectors"):
            try:
                await self._qdrant_store.delete_build_vectors(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    source_revision_id=source_revision_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Best-effort source vector purge failed for %s; cleanup job %s queued: %s",
                    source_revision_id,
                    cleanup_job["id"],
                    exc,
                )
            for bid in invalidated_build_ids:
                try:
                    await self._qdrant_store.delete_build_vectors(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        build_id=bid,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Best-effort build vector purge failed for build %s; cleanup job %s queued: %s",
                        bid,
                        cleanup_job["id"],
                        exc,
                    )

        return SourceDeleteResponse(
            source_revision_id=source_revision_id,
            status="DELETED",
            affected_memories=affected,
            invalidated_build_ids=invalidated_build_ids,
            cleanup_job_id=cleanup_job["id"],
        )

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
              AND i.lifecycle_status NOT IN ('DELETED', 'DISCARDED')
              AND NOT EXISTS (
                  SELECT 1
                  FROM knowledge_source_revisions ksr
                  WHERE ksr.ingest_id = us.ingest_id
                    AND ksr.workspace_id = us.workspace_id
                    AND ksr.user_id = us.user_id
                    AND ksr.deleted_at IS NOT NULL
                    AND NOT EXISTS (
                        SELECT 1
                        FROM knowledge_source_revisions ksr2
                        WHERE ksr2.ingest_id = us.ingest_id
                          AND ksr2.workspace_id = us.workspace_id
                          AND ksr2.user_id = us.user_id
                          AND ksr2.deleted_at IS NULL
                    )
              )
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

    @staticmethod
    def _parse_evidence_uuid(evidence_id: str | uuid.UUID) -> uuid.UUID:
        if isinstance(evidence_id, uuid.UUID):
            return evidence_id
        if not isinstance(evidence_id, str):
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_EVIDENCE_ID",
                detail="Invalid evidence identifier.",
            )
        if (
            not evidence_id
            or evidence_id != evidence_id.strip()
            or "/" in evidence_id
            or "\\" in evidence_id
            or ".." in evidence_id
            or "\x00" in evidence_id
        ):
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_EVIDENCE_ID",
                detail="Invalid evidence identifier.",
            )
        try:
            return uuid.UUID(evidence_id)
        except ValueError as exc:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_EVIDENCE_ID",
                detail="Invalid evidence identifier.",
            ) from exc

    async def get_evidence_inspection(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
        evidence_id: str | uuid.UUID,
        version_id: uuid.UUID | None = None,
        source_revision_id: uuid.UUID | None = None,
    ) -> EvidenceInspectionResponse:
        evidence_uuid = self._parse_evidence_uuid(evidence_id)
        record = await self._evidence_repo.get_evidence_inspection(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            item_id=item_id,
            evidence_id=evidence_uuid,
            version_id=version_id,
            source_revision_id=source_revision_id,
            conn=conn,
        )
        if record is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="EVIDENCE_UNAVAILABLE",
                detail="This evidence or its source has been deleted or is no longer accessible.",
            )

        assertions = [
            EvidenceAssertionSummaryDTO(
                assertion_id=a["assertion_id"],
                source_revision_id=a["source_revision_id"],
                text=str(a["text"]),
                kind=str(a["kind"]),
                polarity=str(a.get("polarity") or "affirmative"),
                verification_status=str(a.get("verification_status") or "PENDING"),
                status=str(a.get("status") or "INCLUDED"),
                superseded_by_assertion_id=a.get("superseded_by_assertion_id"),
                explicit_time=a.get("explicit_time"),
                evidence_excerpts=[
                    EvidenceExcerptDTO(
                        span_id=ev["span_id"],
                        block_id=ev["block_id"],
                        block_type=ev.get("block_type"),
                        start=int(ev["start"]),
                        end=int(ev["end"]),
                        quotation=str(ev["quotation"]),
                        heading_path=list(ev.get("heading_path") or []),
                    )
                    for ev in (a.get("evidence_excerpts") or [])
                ],
            )
            for a in (record.get("assertions") or [])
        ]

        return EvidenceInspectionResponse(
            item_id=record["item_id"],
            evidence_id=str(record["evidence_id"]),
            chunk_id=record.get("chunk_id"),
            item_version_id=record["item_version_id"],
            source_revision_id=record.get("source_revision_id"),
            build_id=record.get("build_id"),
            chunk_index=int(record["chunk_index"]),
            title=str(record["title"]),
            filename=record.get("filename"),
            source_url=record.get("source_url"),
            source_kind=str(record["source_kind"]),
            revision_number=record.get("revision_number"),
            version_number=int(record.get("version_number") or 1),
            source_created_at=record.get("source_created_at"),
            excerpt=str(record["excerpt"]),
            contextual_prefix=str(record.get("contextual_prefix") or ""),
            section_heading_path=list(record.get("section_heading_path") or []),
            source_spans=list(record.get("source_spans") or []),
            assertions=assertions,
            is_historical=bool(record.get("is_historical", False)),
            available=bool(record.get("available", True)),
        )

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

            # Merge active knowledge_sections heading FTS hits (pre-reindex items fall back to chunk/title search)
            section_rows = await self._sections_repo.search_active_sections_by_heading_fts(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query_text=cleaned,
                limit=clamped_limit,
                conn=conn,
            )
            for r in section_rows:
                iid = r["item_id"]
                score = float(r.get("fts_score") or 0.0)
                existing = memory_hits_by_item.get(iid)
                if existing is None or score > (existing.score or 0.0):
                    heading_label = str(r.get("heading_display") or "").strip()
                    body_text = str(r.get("exact_text") or "").strip()
                    snippet = (
                        f"{heading_label}: {body_text}"
                        if heading_label and body_text
                        else (heading_label or body_text)
                    )[:300]
                    memory_hits_by_item[iid] = SearchResultDTO(
                        id=f"memory:{iid}",
                        category="memories",
                        title=str(r.get("item_title") or "Untitled Memory"),
                        snippet=snippet,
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
