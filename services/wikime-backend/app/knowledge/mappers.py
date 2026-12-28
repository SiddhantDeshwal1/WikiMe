"""Pure DTO projection helpers for knowledge ingestion, conflicts, assertions, and units."""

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
