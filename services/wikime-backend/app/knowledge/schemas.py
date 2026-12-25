"""Pydantic request and response DTOs for knowledge ingestion, conflicts, memories, and search."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

ConflictActionLiteral = Literal[
    "KEEP_BOTH",
    "REPLACE_EXISTING",
    "MERGE",
    "DISCARD_NEW",
]


def project_ingest_display(
    status: str,
    failure_message: str | None = None,
    retryable: bool = False,
    source_state: str | None = None,
    enrichment_status: str | None = None,
) -> tuple[str, str, bool, bool]:
    """Project internal ingest lifecycle status or 5-state source_state into display fields."""
    if source_state is not None:
        normalized_state = str(source_state).strip().lower()
        normalized_enrich = str(enrichment_status or "").strip().lower()
        if normalized_state == "received":
            return ("Received", "Upload received \u2014 preparing search", False, False)
        if normalized_state == "source_searchable":
            if normalized_enrich in {"degraded_unknown", "failed"}:
                return (
                    "Searchable",
                    "Searchable from source text \u2014 structured organization incomplete",
                    False,
                    False,
                )
            return (
                "Searchable",
                "Saved and searchable from source text",
                False,
                False,
            )
        if normalized_state == "organizing":
            return (
                "Organizing",
                "Organizing details while source remains searchable",
                False,
                False,
            )
        if normalized_state == "needs_review":
            return ("Needs review", "Ready for your review", True, False)
        if normalized_state == "failed":
            msg = (failure_message or "").strip() or "Could not finish processing this upload."
            return ("Could not finish", msg, False, bool(retryable))

    normalized = str(status or "").strip().upper()
    if normalized in {"QUEUED", "EXTRACTING", "ANALYZING"}:
        return ("Parsing", "Preparing your review", False, False)
    if normalized == "AWAITING_REVIEW":
        return ("Review", "Ready for your review", True, False)
    if normalized == "INDEXING":
        return ("Saving", "Saving\u2026", False, False)
    if normalized == "INDEXED":
        return (
            "Done",
            "Done \u2014 saved to memory and available for questions",
            False,
            False,
        )
    if normalized == "FAILED":
        msg = (failure_message or "").strip() or "Could not finish processing this upload."
        return ("Could not finish", msg, False, bool(retryable))
    if normalized == "DISCARDED":
        return ("Discarded", "Discarded", False, False)
    return (normalized or "Parsing", "Preparing your review", False, False)


class RejectedFileDTO(BaseModel):
    filename: str
    code: str
    message: str


class IngestSubmitResponse(BaseModel):
    ingest_id: uuid.UUID
    job_id: uuid.UUID
    status: str = "QUEUED"
    review_revision: int = 1
    message: str = "Upload received—processing."
    display_stage: str = "Parsing"
    display_message: str = "Preparing your review"
    can_review: bool = False
    can_retry: bool = False
    conversation_id: uuid.UUID | None = None
    chat_id: str | None = None
    source_kind: str | None = None
    source_filename: str | None = None
    source_byte_size: int | None = None


class IngestBatchSubmitResponse(BaseModel):
    batch_id: uuid.UUID | None = None
    items: list[IngestSubmitResponse] = Field(default_factory=list)
    rejected_files: list[RejectedFileDTO] = Field(default_factory=list)


UnitDecisionActionLiteral = Literal[
    "confirm",
    "reject",
    "mark_not_personal",
    "edit_correction",
]


class KnowledgeUnitDTO(BaseModel):
    id: uuid.UUID
    build_id: uuid.UUID | None = None
    item_id: uuid.UUID | None = None
    item_version_id: uuid.UUID | None = None
    source_revision_id: uuid.UUID | None = None
    section_id: uuid.UUID | None = None
    extraction_origin: str = "bounded_ai"
    unit_type: str
    subject: str = ""
    subject_scope: str = "unknown"
    attributed_speaker: str | None = None
    epistemic_status: str = "unknown"
    stated_source_date: datetime | None = None
    event_at: datetime | None = None
    due_at: datetime | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    date_precision: str = "none"
    raw_time_expression: str | None = None
    exact_text: str
    related_entities: list[Any] = Field(default_factory=list)
    source_spans: list[Any] = Field(default_factory=list)
    confidence: float | None = None
    publication_state: str = "AUTO_PUBLISHED"
    review_reason: str | None = None
    superseded_by_unit_id: uuid.UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UnitListResponse(BaseModel):
    ingest_id: uuid.UUID
    items: list[KnowledgeUnitDTO] = Field(default_factory=list)
    total: int = 0


class UnitDecisionRequest(BaseModel):
    action: UnitDecisionActionLiteral
    corrected_text: str | None = None
    review_revision: int | None = Field(default=None, ge=1)


class UnitDecisionResponse(BaseModel):
    unit_id: uuid.UUID
    ingest_id: uuid.UUID
    action: UnitDecisionActionLiteral
    publication_state: str
    subject_scope: str | None = None
    superseded_by_unit_id: uuid.UUID | None = None
    unit: KnowledgeUnitDTO | None = None


class IngestSourceDTO(BaseModel):
    source_id: uuid.UUID
    source_kind: str
    original_filename: str | None = None
    declared_mime: str | None = None
    detected_mime: str | None = None
    byte_size: int = 0
    page_count: int | None = None
    char_count: int = 0
    extraction_status: str = "PENDING"
    extraction_error_code: str | None = None
    extraction_error_message: str | None = None


class IngestFailureDTO(BaseModel):
    stage: str | None = None
    code: str | None = None
    message: str | None = None
    retryable: bool = False


class IngestConflictDTO(BaseModel):
    conflict_id: uuid.UUID
    ingest_id: uuid.UUID
    existing_item_id: uuid.UUID
    existing_version_id: uuid.UUID | None = None
    existing_title: str | None = None
    existing_summary: str | None = None
    existing_claims: list[Any] = Field(default_factory=list)
    incoming_claims: list[Any] = Field(default_factory=list)
    claim_pairs: list[dict[str, Any]] = Field(default_factory=list)
    claim_comparison: dict[str, Any] = Field(default_factory=dict)
    conflict_scope: str = "upload_review"
    match_kind: str
    similarity_score: float
    requires_resolution: bool = True
    resolution_status: str
    resolution_action: str | None = None
    reason: str | None = None
    created_at: datetime | None = None
    resolved_at: datetime | None = None


class EvidenceExcerptDTO(BaseModel):
    span_id: uuid.UUID
    block_id: uuid.UUID
    block_type: str | None = None
    start: int
    end: int
    quotation: str
    heading_path: list[str] = Field(default_factory=list)


class AssertionPreviewDTO(BaseModel):
    assertion_id: uuid.UUID
    source_revision_id: uuid.UUID
    text: str
    kind: str
    polarity: str
    verification_status: str
    is_retrieval_aid: bool = False
    conditions: list[str] = Field(default_factory=list)
    quantities_and_units: list[str] = Field(default_factory=list)
    attribution: str | None = None
    explicit_time: str | None = None
    verification_issues: list[Any] = Field(default_factory=list)
    evidence_excerpts: list[EvidenceExcerptDTO] = Field(default_factory=list)


class IngestAssertionListResponse(BaseModel):
    ingest_id: uuid.UUID
    source_revision_id: uuid.UUID | None = None
    items: list[AssertionPreviewDTO] = Field(default_factory=list)
    total: int = 0
    limit: int = 20
    offset: int = 0


class IngestCorrectionRequest(BaseModel):
    review_revision: int = Field(ge=1)
    text: str = Field(min_length=1)
    supersedes_assertion_ids: list[uuid.UUID] = Field(default_factory=list)

    @field_validator("text")
    @classmethod
    def _validate_non_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must contain non-whitespace characters.")
        return value


class IngestCorrectionResponse(BaseModel):
    ingest_id: uuid.UUID
    job_id: uuid.UUID
    source_revision_id: uuid.UUID
    status: str = "QUEUED"
    review_revision: int
    analysis_status: str = "STALE"
    message: str = "Correction received—re-analysis queued."


class MemoryCorrectionRequest(BaseModel):
    expected_version_id: uuid.UUID
    text: str = Field(min_length=1)
    title: str | None = None
    supersedes_assertion_ids: list[uuid.UUID] = Field(default_factory=list)

    @field_validator("text")
    @classmethod
    def _validate_non_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must contain non-whitespace characters.")
        return value


class MemoryCorrectionResponse(BaseModel):
    ingest_id: uuid.UUID
    job_id: uuid.UUID
    item_id: uuid.UUID
    expected_version_id: uuid.UUID
    source_revision_id: uuid.UUID
    status: str = "QUEUED"
    review_revision: int = 1
    analysis_status: str = "STALE"
    message: str = "Correction draft opened—analysis queued."


class IngestDraftDTO(BaseModel):
    ingest_id: uuid.UUID
    item_id: uuid.UUID | None = None
    item_version_id: uuid.UUID | None = None
    status: str
    review_revision: int
    title: str | None = None
    summary: str | None = None
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    claims: list[Any] = Field(default_factory=list)
    sources: list[IngestSourceDTO] = Field(default_factory=list)
    extracted_text_preview: str | None = None
    warnings: list[Any] = Field(default_factory=list)
    conflicts: list[IngestConflictDTO] = Field(default_factory=list)
    failure: IngestFailureDTO | None = None
    analyzed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    source_revision_id: uuid.UUID | None = None
    analyzed_source_revision_id: uuid.UUID | None = None
    analysis_revision: int | None = None
    analysis_status: str = "NOT_ANALYZED"
    assertion_previews: list[AssertionPreviewDTO] = Field(default_factory=list)
    total_assertions_count: int = 0
    extraction_warnings: list[dict[str, Any]] = Field(default_factory=list)
    expires_at: datetime | None = None
    display_stage: str = "Parsing"
    display_message: str = "Preparing your review"
    can_review: bool = False
    can_retry: bool = False
    conversation_id: uuid.UUID | None = None
    chat_id: str | None = None


class IngestListResponse(BaseModel):
    items: list[IngestDraftDTO] = Field(default_factory=list)


class PatchIngestRequest(BaseModel):
    review_revision: int = Field(ge=1)
    title: str | None = None
    summary: str | None = None
    topics: list[str] | None = None
    entities: list[str] | None = None
    claims: list[Any] | None = None
    tags: list[str] | None = None


class ConfirmResolutionItem(BaseModel):
    conflict_id: uuid.UUID
    action: ConflictActionLiteral
    target_scope: Literal["memory", "assertion"] = "memory"
    target_assertion_id: uuid.UUID | None = None
    incoming_assertion_id: uuid.UUID | None = None
    relationship_id: uuid.UUID | None = None
    expected_version_id: uuid.UUID | None = None


class ConfirmIngestRequest(BaseModel):
    review_revision: int = Field(ge=1)
    title: str | None = None
    summary: str | None = None
    resolutions: list[ConfirmResolutionItem] = Field(default_factory=list)
    expected_version_id: uuid.UUID | None = None


class DiscardIngestRequest(BaseModel):
    review_revision: int | None = Field(default=None, ge=1)


class DiscardIngestResponse(BaseModel):
    ingest_id: uuid.UUID
    status: str = "DISCARDED"


class ConflictListResponse(BaseModel):
    conflicts: list[IngestConflictDTO] = Field(default_factory=list)


class ConflictResolveRequest(BaseModel):
    action: ConflictActionLiteral
    review_revision: int | None = Field(default=None, ge=1)
    target_scope: Literal["memory", "assertion"] = "memory"
    target_assertion_id: uuid.UUID | None = None
    incoming_assertion_id: uuid.UUID | None = None
    relationship_id: uuid.UUID | None = None
    expected_version_id: uuid.UUID | None = None


class ConflictResolveResponse(BaseModel):
    conflict_id: uuid.UUID
    status: str
    ingest_id: uuid.UUID
    draft: IngestDraftDTO | None = None
    target_scope: str = "memory"
    relationship_id: uuid.UUID | None = None
    superseded_assertion_id: uuid.UUID | None = None
    preserved_assertion_ids: list[uuid.UUID] = Field(default_factory=list)


class MemorySummaryDTO(BaseModel):
    item_id: uuid.UUID
    title: str
    summary: str | None = None
    source_kind: str = "file"
    lifecycle_status: str = "INDEXED"
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    version_number: int = 1
    chunks_count: int = 0
    source_count: int = 0
    canonical_url: str | None = None
    created_at: datetime
    updated_at: datetime
    indexed_at: datetime | None = None


class MemoryListResponse(BaseModel):
    items: list[MemorySummaryDTO] = Field(default_factory=list)
    total: int = 0


class MemoryDetailDTO(MemorySummaryDTO):
    current_version_id: uuid.UUID | None = None
    claims: list[Any] = Field(default_factory=list)
    extracted_text: str | None = None
    sources: list[IngestSourceDTO] = Field(default_factory=list)


class DeleteMemoryResponse(BaseModel):
    item_id: uuid.UUID
    status: str = "DELETED"


class UpdateMemoryTagsRequest(BaseModel):
    tags: list[str] = Field(default_factory=list)


class MemoryTagsResponse(BaseModel):
    item_id: uuid.UUID
    tags: list[str] = Field(default_factory=list)
    tag_revision: int


class SourceAffectedMemoryDTO(BaseModel):
    item_id: uuid.UUID
    title: str
    item_version_id: uuid.UUID
    source_role: str
    is_current_version: bool = False


class SourceDeleteResponse(BaseModel):
    source_revision_id: uuid.UUID
    status: str = "DELETED"
    affected_memories: list[SourceAffectedMemoryDTO] = Field(default_factory=list)
    invalidated_build_ids: list[uuid.UUID] = Field(default_factory=list)
    cleanup_job_id: uuid.UUID | None = None


class EvidenceAssertionSummaryDTO(BaseModel):
    assertion_id: uuid.UUID
    source_revision_id: uuid.UUID
    text: str
    kind: str
    polarity: str = "affirmative"
    verification_status: str = "PENDING"
    status: str = "INCLUDED"
    superseded_by_assertion_id: uuid.UUID | None = None
    explicit_time: str | None = None
    evidence_excerpts: list[EvidenceExcerptDTO] = Field(default_factory=list)


class EvidenceInspectionResponse(BaseModel):
    item_id: uuid.UUID
    evidence_id: str
    chunk_id: uuid.UUID | None = None
    item_version_id: uuid.UUID
    source_revision_id: uuid.UUID | None = None
    build_id: uuid.UUID | None = None
    chunk_index: int
    title: str
    filename: str | None = None
    source_url: str | None = None
    source_kind: str
    revision_number: int | None = None
    version_number: int = 1
    source_created_at: datetime | None = None
    excerpt: str
    contextual_prefix: str = ""
    section_heading_path: list[str] = Field(default_factory=list)
    source_spans: list[dict[str, Any]] = Field(default_factory=list)
    assertions: list[EvidenceAssertionSummaryDTO] = Field(default_factory=list)
    is_historical: bool = False
    available: bool = True


class SearchResultDTO(BaseModel):
    id: str
    category: Literal["memories", "chats"]
    title: str
    snippet: str
    score: float | None = None
    item_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    updated_at: datetime | None = None


class SearchResponse(BaseModel):
    results: list[SearchResultDTO] = Field(default_factory=list)
    total: int = 0


class DeadReportDTO(BaseModel):
    id: uuid.UUID
    ingest_id: uuid.UUID
    user_id: uuid.UUID
    source_url: str
    error_code: str
    error_message: str
    retry_count: int = 0
    failed_at: datetime
    status: str = "FAILED"


class DeadReportListResponse(BaseModel):
    items: list[DeadReportDTO] = Field(default_factory=list)
