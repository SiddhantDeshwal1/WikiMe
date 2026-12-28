"""Compatibility facade for knowledge ingestion, review, conflicts, memories, and search."""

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

from app.knowledge import (
    confirmation as _confirmation,
    conflict_resolution as _conflict_resolution,
    corrections as _corrections,
    draft_review as _draft_review,
    ingest_submission as _ingest_submission,
)
from app.knowledge.conflict_strategies import (
    ConflictActionStrategy,
    ConflictStrategyFactory,
    _DiscardNewStrategy,
    _KeepOrReplaceStrategy,
    _MergeStrategy,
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
from app.knowledge.memory_search import MemorySearchService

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


class IngestService:
    """Facade delegating ingestion, review, conflict, and confirmation workflows."""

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

    async def _notify_worker(self, cfg: Settings) -> None:
        await _notify_knowledge_worker(cfg)

    async def _load_draft_with_context(self, conn: asyncpg.Connection, *, ingest_id: uuid.UUID, auth: AuthContext) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
        return await _draft_review._load_draft_with_context(self, conn, ingest_id=ingest_id, auth=auth)

    async def _load_draft_assertion_summary(self, conn: asyncpg.Connection, *, draft: dict[str, Any], auth: AuthContext) -> tuple[list[AssertionPreviewDTO], int, list[dict[str, Any]]]:
        return await _draft_review._load_draft_assertion_summary(self, conn, draft=draft, auth=auth)

    async def _draft_dto_from_context(self, conn: asyncpg.Connection, *, auth: AuthContext, draft: dict[str, Any], conflicts: Sequence[dict[str, Any]], extracted_text: str | None) -> IngestDraftDTO:
        return await _draft_review._draft_dto_from_context(self, conn, auth=auth, draft=draft, conflicts=conflicts, extracted_text=extracted_text)

    async def _build_draft_dto(self, conn: asyncpg.Connection, *, ingest_id: uuid.UUID, auth: AuthContext) -> IngestDraftDTO:
        return await _draft_review._build_draft_dto(self, conn, ingest_id=ingest_id, auth=auth)

    async def submit_ingest(self, conn: asyncpg.Connection, *, auth: AuthContext, text: str | None, title: str | None, staged_files: list[StagedUploadFile], idempotency_key: str | None, conversation_id: uuid.UUID | None=None, chat_origin: bool=False) -> tuple[int, dict[str, Any]]:
        return await _ingest_submission.submit_ingest(self, conn, auth=auth, text=text, title=title, staged_files=staged_files, idempotency_key=idempotency_key, conversation_id=conversation_id, chat_origin=chat_origin)

    async def submit_ingest_batch(self, conn: asyncpg.Connection, *, auth: AuthContext, text: str | None, title: str | None, staged_files: list[StagedUploadFile], rejected_files: Sequence[Mapping[str, Any]]=(), idempotency_key: str | None, conversation_id: uuid.UUID | None=None, chat_origin: bool=False) -> tuple[int, dict[str, Any]]:
        return await _ingest_submission.submit_ingest_batch(self, conn, auth=auth, text=text, title=title, staged_files=staged_files, rejected_files=rejected_files, idempotency_key=idempotency_key, conversation_id=conversation_id, chat_origin=chat_origin)

    async def list_drafts(self, conn: asyncpg.Connection, *, auth: AuthContext, status_filter: str='active', conversation_id: uuid.UUID | None=None, limit: int=50, offset: int=0) -> list[IngestDraftDTO]:
        return await _draft_review.list_drafts(self, conn, auth=auth, status_filter=status_filter, conversation_id=conversation_id, limit=limit, offset=offset)

    async def get_draft(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID) -> IngestDraftDTO:
        return await _draft_review.get_draft(self, conn, auth=auth, ingest_id=ingest_id)

    async def list_draft_assertions(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, limit: int=20, offset: int=0) -> IngestAssertionListResponse:
        return await _draft_review.list_draft_assertions(self, conn, auth=auth, ingest_id=ingest_id, limit=limit, offset=offset)

    async def _verify_draft_supersedes_targets(self, conn: asyncpg.Connection, *, auth: AuthContext, draft: dict[str, Any], supersedes_assertion_ids: Sequence[uuid.UUID]) -> None:
        return await _corrections._verify_draft_supersedes_targets(self, conn, auth=auth, draft=draft, supersedes_assertion_ids=supersedes_assertion_ids)

    async def submit_draft_correction(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, body: IngestCorrectionRequest, idempotency_key: str | None=None, request_id: str | None=None) -> tuple[int, dict[str, Any]]:
        return await _corrections.submit_draft_correction(self, conn, auth=auth, ingest_id=ingest_id, body=body, idempotency_key=idempotency_key, request_id=request_id)

    async def submit_memory_correction(self, conn: asyncpg.Connection, *, auth: AuthContext, item_id: uuid.UUID, body: MemoryCorrectionRequest, idempotency_key: str | None=None, request_id: str | None=None) -> tuple[int, dict[str, Any]]:
        return await _corrections.submit_memory_correction(self, conn, auth=auth, item_id=item_id, body=body, idempotency_key=idempotency_key, request_id=request_id)

    async def patch_draft(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, body: PatchIngestRequest, request_id: str | None=None) -> IngestDraftDTO:
        return await _draft_review.patch_draft(self, conn, auth=auth, ingest_id=ingest_id, body=body, request_id=request_id)

    async def discard_draft(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, expected_revision: int | None=None) -> dict[str, Any]:
        return await _draft_review.discard_draft(self, conn, auth=auth, ingest_id=ingest_id, expected_revision=expected_revision)

    async def retry_draft(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID) -> IngestDraftDTO:
        return await _draft_review.retry_draft(self, conn, auth=auth, ingest_id=ingest_id)

    async def _prepare_merge_payload(self, conn: asyncpg.Connection, *, auth: AuthContext, conflict: dict[str, Any], draft: dict[str, Any], extracted_text: str | None, request_id: str | None) -> dict[str, Any]:
        return await _conflict_resolution._prepare_merge_payload(self, conn, auth=auth, conflict=conflict, draft=draft, extracted_text=extracted_text, request_id=request_id)

    async def _check_expected_memory_version(self, conn: asyncpg.Connection, *, item_id: uuid.UUID, workspace_id: uuid.UUID, user_id: uuid.UUID, expected_version_id: uuid.UUID | None, for_update: bool=False) -> uuid.UUID | None:
        return await _conflict_resolution._check_expected_memory_version(self, conn, item_id=item_id, workspace_id=workspace_id, user_id=user_id, expected_version_id=expected_version_id, for_update=for_update)

    async def _validate_assertion_scope_params(self, conn: asyncpg.Connection, *, auth: AuthContext, conflict: dict[str, Any], draft: dict[str, Any], body: ConflictResolveRequest) -> dict[str, Any]:
        return await _conflict_resolution._validate_assertion_scope_params(self, conn, auth=auth, conflict=conflict, draft=draft, body=body)

    async def _update_assertion_relationship_decision(self, conn: asyncpg.Connection, *, workspace_id: uuid.UUID, user_id: uuid.UUID, relationship_id: uuid.UUID | None, incoming_assertion_id: uuid.UUID | None, target_assertion_id: uuid.UUID | None, resolution_status: str, resolution_action: str, actor_id: uuid.UUID, now: datetime, decision_revision: int) -> uuid.UUID | None:
        return await _conflict_resolution._update_assertion_relationship_decision(self, conn, workspace_id=workspace_id, user_id=user_id, relationship_id=relationship_id, incoming_assertion_id=incoming_assertion_id, target_assertion_id=target_assertion_id, resolution_status=resolution_status, resolution_action=resolution_action, actor_id=actor_id, now=now, decision_revision=decision_revision)

    async def _release_idempotency_reservation(self, conn: asyncpg.Connection, *, auth: AuthContext, scope: str, idempotency_key: str) -> None:
        return await _ingest_submission._release_idempotency_reservation(self, conn, auth=auth, scope=scope, idempotency_key=idempotency_key)

    @staticmethod
    def _unit_row_to_dto(row: Mapping[str, Any] | asyncpg.Record) -> KnowledgeUnitDTO:
        return _unit_row_to_dto(row)

    async def list_draft_units(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, publication_state: str | None=None, limit: int=50, offset: int=0) -> UnitListResponse:
        return await _draft_review.list_draft_units(self, conn, auth=auth, ingest_id=ingest_id, publication_state=publication_state, limit=limit, offset=offset)

    async def decide_draft_unit(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, unit_id: uuid.UUID, body: UnitDecisionRequest) -> UnitDecisionResponse:
        return await _draft_review.decide_draft_unit(self, conn, auth=auth, ingest_id=ingest_id, unit_id=unit_id, body=body)

    async def resolve_conflict(self, conn: asyncpg.Connection, *, auth: AuthContext, conflict_id: uuid.UUID, body: ConflictResolveRequest, idempotency_key: str | None=None, request_id: str | None=None) -> ConflictResolveResponse:
        return await _conflict_resolution.resolve_conflict(self, conn, auth=auth, conflict_id=conflict_id, body=body, idempotency_key=idempotency_key, request_id=request_id)

    async def _resolve_conflict_inner(self, conn: asyncpg.Connection, *, auth: AuthContext, conflict_id: uuid.UUID, body: ConflictResolveRequest, idempotency_key: str | None, request_id: str | None, now: datetime) -> ConflictResolveResponse:
        return await _conflict_resolution._resolve_conflict_inner(self, conn, auth=auth, conflict_id=conflict_id, body=body, idempotency_key=idempotency_key, request_id=request_id, now=now)

    async def confirm_draft(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, body: ConfirmIngestRequest, idempotency_key: str | None=None, request_id: str | None=None) -> tuple[int, dict[str, Any]]:
        return await _confirmation.confirm_draft(self, conn, auth=auth, ingest_id=ingest_id, body=body, idempotency_key=idempotency_key, request_id=request_id)

    async def _confirm_draft_inner(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID, body: ConfirmIngestRequest, idempotency_key: str | None, idem_scope: str, request_id: str | None, now: datetime, started_mono: float) -> tuple[int, dict[str, Any]]:
        return await _confirmation._confirm_draft_inner(self, conn, auth=auth, ingest_id=ingest_id, body=body, idempotency_key=idempotency_key, idem_scope=idem_scope, request_id=request_id, now=now, started_mono=started_mono)

    async def list_conflicts(self, conn: asyncpg.Connection, *, auth: AuthContext, ingest_id: uuid.UUID | None=None, resolution_status: str | None='PENDING') -> list[IngestConflictDTO]:
        return await _conflict_resolution.list_conflicts(self, conn, auth=auth, ingest_id=ingest_id, resolution_status=resolution_status)
