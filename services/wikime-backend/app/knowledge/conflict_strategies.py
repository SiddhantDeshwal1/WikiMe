"""Conflict resolution action strategies and factory."""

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

from app.knowledge.mappers import _parse_optional_uuid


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
