"""Typed shared contracts, Unicode span resolution, and processing manifests for WikiMe.

Implements Phase 1 Stage 1.1 contracts:
- P01.S1.T1: Strict Pydantic v2 DTOs separating provider outputs from persistence records.
- P01.S1.T2: Deterministic Unicode code-point half-open [start, end) evidence span resolution.
- P01.S1.T3: Immutable ProcessingManifest with deterministic SHA-256 fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

CONTRACT_SCHEMA_VERSION = "1.0.0"
WIKIME_SPAN_NAMESPACE = uuid.UUID("c7f1c2e4-8b9a-4f10-9c71-2a5e3f9d8b10")


def _require_non_blank(value: str) -> str:
    """Reject empty or whitespace-only text without altering preserved characters."""
    if not value or not value.strip():
        raise ValueError("Value must not be empty or whitespace-only.")
    return value


def _require_identifier(value: str) -> str:
    """Reject empty strings or identifiers containing whitespace."""
    if not value or not value.strip() or any(ch.isspace() for ch in value):
        raise ValueError("Identifier must be non-empty and contain no whitespace.")
    return value


NonEmptyStr = Annotated[str, Field(min_length=1), AfterValidator(_require_non_blank)]
IdentifierStr = Annotated[str, Field(min_length=1), AfterValidator(_require_identifier)]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


def compute_source_sha256(source_text: str) -> str:
    """Return the lowercase SHA-256 hex digest of exact UTF-8 source text."""
    return hashlib.sha256(source_text.encode("utf-8")).hexdigest()


def compute_config_checksum(config: Mapping[str, Any]) -> str:
    """Return a deterministic SHA-256 hex checksum for canonical configuration data."""
    encoded = json.dumps(
        config,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class StrictContractModel(BaseModel):
    """Base contract enforcing strict schema boundaries with extra fields forbidden."""

    model_config = ConfigDict(extra="forbid")


class SourceBlockType(StrEnum):
    """Canonical structural block kinds recognized in source documents."""

    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST = "list"
    CODE = "code"
    TABLE = "table"
    BLOCKQUOTE = "blockquote"


class AssertionKind(StrEnum):
    """Typed assertion categories distinguishing facts from preferences/hypotheses."""

    FACT = "fact"
    PREFERENCE = "preference"
    DECISION = "decision"
    INSTRUCTION = "instruction"
    HYPOTHESIS = "hypothesis"
    QUESTION = "question"


class AssertionPolarity(StrEnum):
    """Polarity of an extracted assertion."""

    AFFIRMATIVE = "affirmative"
    NEGATIVE = "negative"
    UNCERTAIN = "uncertain"


class VerificationVerdict(StrEnum):
    """Verification verdicts for assertions and answer claims."""

    SUPPORTED = "SUPPORTED"
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    NOT_SUPPORTED = "NOT_SUPPORTED"


class RelationshipType(StrEnum):
    """Pairwise comparison relationships between source-backed assertions."""

    DUPLICATE = "DUPLICATE"
    COMPLEMENTARY = "COMPLEMENTARY"
    CONTRADICTORY = "CONTRADICTORY"
    TEMPORAL_CHANGE = "TEMPORAL_CHANGE"
    UNRELATED = "UNRELATED"
    UNCERTAIN = "UNCERTAIN"


class ResolutionDecision(StrEnum):
    """Explicit user resolution choices for assertion relationships."""

    KEEP_BOTH = "KEEP_BOTH"
    REPLACE_EXISTING = "REPLACE_EXISTING"
    MERGE = "MERGE"
    DISCARD_NEW = "DISCARD_NEW"


class EvidenceOutcome(StrEnum):
    """Sufficiency classification for subquestions and overall retrieved evidence."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    CONFLICTING = "conflicting"
    AMBIGUOUS = "ambiguous"
    INSUFFICIENT = "insufficient"


class AnswerOutcome(StrEnum):
    """High-level outcome declared by an AnswerDraft."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    CONFLICTING = "conflicting"
    CLARIFY = "clarify"
    ABSTAIN = "abstain"


class ReleaseDecision(StrEnum):
    """Pre-display gate decision emitted by AnswerVerification."""

    APPROVE = "approve"
    REPAIR = "repair"
    PARTIAL_ONLY = "partial_only"
    ABSTAIN = "abstain"


# ---------------------------------------------------------------------------
# P01.S1.T2: Evidence references & deterministic Unicode code-point spans
# ---------------------------------------------------------------------------


class SpanResolutionError(ValueError):
    """Typed failure raised when a model evidence reference cannot resolve safely."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        block_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.block_id = block_id


class EvidenceRef(StrictContractModel):
    """Shared evidence reference at model boundaries (block ID + verbatim quotation)."""

    block_id: IdentifierStr
    quotation: NonEmptyStr
    source_id: IdentifierStr | None = None


class ModelEvidenceRef(EvidenceRef):
    """Provider output evidence reference without authoritative character offsets."""


class SourceBlockSpan(StrictContractModel):
    """Structural source block anchored by half-open Unicode code-point [start, end)."""

    block_id: IdentifierStr
    block_type: SourceBlockType
    heading_path: list[NonEmptyStr] = Field(default_factory=list)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: NonEmptyStr

    @model_validator(mode="after")
    def _validate_half_open_span(self) -> SourceBlockSpan:
        if self.start >= self.end:
            raise ValueError("SourceBlockSpan requires start < end.")
        if (self.end - self.start) != len(self.text):
            raise ValueError(
                "SourceBlockSpan (end - start) must equal len(text) in Unicode code points."
            )
        return self


class ResolvedEvidenceSpan(StrictContractModel):
    """Persisted evidence span resolved deterministically against a source revision."""

    span_id: IdentifierStr
    source_revision_id: IdentifierStr
    block_id: IdentifierStr
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quotation: NonEmptyStr
    heading_path: list[NonEmptyStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_resolved_offsets(self) -> ResolvedEvidenceSpan:
        if self.start >= self.end:
            raise ValueError("ResolvedEvidenceSpan requires start < end.")
        if (self.end - self.start) != len(self.quotation):
            raise ValueError(
                "ResolvedEvidenceSpan (end - start) must equal len(quotation) in Unicode code points."
            )
        return self


def resolve_evidence_span(
    source_text: str,
    blocks: Sequence[SourceBlockSpan],
    ref: EvidenceRef,
    *,
    source_revision_id: str,
    span_id: str | None = None,
) -> ResolvedEvidenceSpan:
    """Deterministically resolve a model-boundary EvidenceRef into a Unicode [start, end) span.

    Rejects unknown block IDs, source ID mismatches, empty quotations, negative or
    out-of-range offsets, mismatched block slices, missing quotations, and ambiguous
    repeated quotations within a block.
    """
    try:
        rev_id = _require_identifier(source_revision_id)
    except ValueError as exc:
        raise SpanResolutionError("INVALID_SOURCE_REVISION_ID", str(exc)) from exc

    if not ref.quotation or not ref.quotation.strip():
        raise SpanResolutionError(
            "EMPTY_QUOTATION",
            "Evidence quotation must not be empty or whitespace-only.",
            block_id=ref.block_id,
        )

    if ref.source_id is not None and ref.source_id != rev_id:
        raise SpanResolutionError(
            "SOURCE_ID_MISMATCH",
            f"EvidenceRef source_id {ref.source_id!r} does not match {rev_id!r}.",
            block_id=ref.block_id,
        )

    block_map: dict[str, SourceBlockSpan] = {}
    for block in blocks:
        if block.block_id in block_map:
            raise SpanResolutionError(
                "DUPLICATE_BLOCK_ID",
                f"Duplicate block_id {block.block_id!r} in source block list.",
                block_id=block.block_id,
            )
        block_map[block.block_id] = block

    target_block = block_map.get(ref.block_id)
    if target_block is None:
        raise SpanResolutionError(
            "UNKNOWN_BLOCK_ID",
            f"Unknown block_id {ref.block_id!r}.",
            block_id=ref.block_id,
        )

    source_len = len(source_text)
    if (
        target_block.start < 0
        or target_block.end <= target_block.start
        or target_block.end > source_len
    ):
        raise SpanResolutionError(
            "OUT_OF_RANGE_BLOCK_SPAN",
            (
                f"Block {target_block.block_id!r} span "
                f"[{target_block.start}, {target_block.end}) is out of range for source length {source_len}."
            ),
            block_id=target_block.block_id,
        )

    if source_text[target_block.start : target_block.end] != target_block.text:
        raise SpanResolutionError(
            "BLOCK_TEXT_MISMATCH",
            f"Block {target_block.block_id!r} text does not match source_text[{target_block.start}:{target_block.end}].",
            block_id=target_block.block_id,
        )

    first_idx = target_block.text.find(ref.quotation)
    if first_idx == -1:
        raise SpanResolutionError(
            "QUOTATION_NOT_FOUND",
            f"Quotation was not found verbatim in block {target_block.block_id!r}.",
            block_id=target_block.block_id,
        )

    second_idx = target_block.text.find(ref.quotation, first_idx + 1)
    if second_idx != -1:
        raise SpanResolutionError(
            "AMBIGUOUS_QUOTATION",
            f"Quotation appears multiple times in block {target_block.block_id!r} and cannot be disambiguated.",
            block_id=target_block.block_id,
        )

    abs_start = target_block.start + first_idx
    abs_end = abs_start + len(ref.quotation)
    if abs_start < 0 or abs_end > source_len or source_text[abs_start:abs_end] != ref.quotation:
        raise SpanResolutionError(
            "OUT_OF_RANGE_RESOLVED_SPAN",
            f"Resolved span [{abs_start}, {abs_end}) is invalid for source_text.",
            block_id=target_block.block_id,
        )

    if span_id is not None:
        try:
            resolved_span_id = _require_identifier(span_id)
        except ValueError as exc:
            raise SpanResolutionError(
                "INVALID_SPAN_ID", str(exc), block_id=target_block.block_id
            ) from exc
    else:
        resolved_span_id = str(
            uuid.uuid5(
                WIKIME_SPAN_NAMESPACE,
                f"{rev_id}:{target_block.block_id}:{abs_start}:{abs_end}",
            )
        )

    return ResolvedEvidenceSpan(
        span_id=resolved_span_id,
        source_revision_id=rev_id,
        block_id=target_block.block_id,
        start=abs_start,
        end=abs_end,
        quotation=ref.quotation,
        heading_path=list(target_block.heading_path),
    )


# ---------------------------------------------------------------------------
# P01.S1.T1: Shared schemas (provider outputs vs persistence DTOs)
# ---------------------------------------------------------------------------


class AssertionCandidate(StrictContractModel):
    """Provider-emitted assertion candidate citing model-boundary EvidenceRefs."""

    text: NonEmptyStr
    kind: AssertionKind
    subject: NonEmptyStr | None = None
    relation: NonEmptyStr | None = None
    value: NonEmptyStr | None = None
    polarity: AssertionPolarity
    conditions: list[NonEmptyStr] = Field(default_factory=list)
    quantities_and_units: list[NonEmptyStr] = Field(default_factory=list)
    attribution: NonEmptyStr | None = None
    explicit_time: NonEmptyStr | None = None
    evidence_refs: list[ModelEvidenceRef] = Field(min_length=1)


class StructuredExtraction(StrictContractModel):
    """Provider output contract for STRUCTURE_MODEL source extraction."""

    title: NonEmptyStr
    summary: NonEmptyStr
    topics: list[NonEmptyStr] = Field(default_factory=list)
    entities: list[NonEmptyStr] = Field(default_factory=list)
    assertions: list[AssertionCandidate] = Field(default_factory=list)


class Assertion(StrictContractModel):
    """Shared canonical assertion contract with server-assigned assertion ID."""

    assertion_id: IdentifierStr
    text: NonEmptyStr
    kind: AssertionKind
    subject: NonEmptyStr | None = None
    relation: NonEmptyStr | None = None
    value: NonEmptyStr | None = None
    polarity: AssertionPolarity
    conditions: list[NonEmptyStr] = Field(default_factory=list)
    quantities_and_units: list[NonEmptyStr] = Field(default_factory=list)
    attribution: NonEmptyStr | None = None
    explicit_time: NonEmptyStr | None = None
    evidence_refs: list[ResolvedEvidenceSpan | EvidenceRef] = Field(min_length=1)


class AssertionRecord(StrictContractModel):
    """Persistence DTO for verified, span-resolved assertions stored in PostgreSQL."""

    assertion_id: IdentifierStr
    workspace_id: IdentifierStr
    user_id: IdentifierStr
    source_revision_id: IdentifierStr
    text: NonEmptyStr
    kind: AssertionKind
    subject: NonEmptyStr | None = None
    relation: NonEmptyStr | None = None
    value: NonEmptyStr | None = None
    polarity: AssertionPolarity
    conditions: list[NonEmptyStr] = Field(default_factory=list)
    quantities_and_units: list[NonEmptyStr] = Field(default_factory=list)
    attribution: NonEmptyStr | None = None
    explicit_time: NonEmptyStr | None = None
    evidence_refs: list[ResolvedEvidenceSpan] = Field(min_length=1)
    verification_verdict: VerificationVerdict
    manifest_fingerprint: Sha256Hex
    created_at: datetime | None = None
    superseded_by_id: IdentifierStr | None = None


class AssertionVerification(StrictContractModel):
    """Provider output contract for VERIFY_MODEL assertion verification."""

    assertion_id: IdentifierStr
    verdict: VerificationVerdict
    supporting_evidence_ids: list[IdentifierStr] = Field(default_factory=list)
    issue_codes: list[IdentifierStr] = Field(default_factory=list)
    corrected_text: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_verdict_evidence(self) -> AssertionVerification:
        if self.verdict == VerificationVerdict.SUPPORTED and not self.supporting_evidence_ids:
            raise ValueError("SUPPORTED assertion verification requires supporting_evidence_ids.")
        if self.verdict == VerificationVerdict.NOT_SUPPORTED and self.supporting_evidence_ids:
            raise ValueError("NOT_SUPPORTED assertion verification must not list supporting_evidence_ids.")
        return self


class AssertionVerificationRecord(StrictContractModel):
    """Persistence DTO for recorded assertion verification outcomes."""

    verification_id: IdentifierStr
    source_revision_id: IdentifierStr
    assertion_id: IdentifierStr
    verdict: VerificationVerdict
    supporting_evidence_ids: list[IdentifierStr] = Field(default_factory=list)
    issue_codes: list[IdentifierStr] = Field(default_factory=list)
    corrected_text: NonEmptyStr | None = None
    manifest_fingerprint: Sha256Hex
    verified_at: datetime | None = None


class AssertionRelationship(StrictContractModel):
    """Provider output contract for CONFLICT_MODEL pairwise assertion comparison."""

    incoming_assertion_id: IdentifierStr
    existing_assertion_id: IdentifierStr
    relationship: RelationshipType
    evidence_ids: list[IdentifierStr] = Field(default_factory=list)
    explanation: NonEmptyStr
    requires_resolution: bool

    @model_validator(mode="after")
    def _validate_distinct_assertions(self) -> AssertionRelationship:
        if self.incoming_assertion_id == self.existing_assertion_id:
            raise ValueError(
                "AssertionRelationship requires incoming_assertion_id and existing_assertion_id to differ."
            )
        return self


class AssertionRelationshipRecord(StrictContractModel):
    """Persistence DTO for stored assertion relationships and user resolution decisions."""

    relationship_id: IdentifierStr
    workspace_id: IdentifierStr
    user_id: IdentifierStr
    incoming_assertion_id: IdentifierStr
    existing_assertion_id: IdentifierStr
    relationship: RelationshipType
    evidence_ids: list[IdentifierStr] = Field(default_factory=list)
    explanation: NonEmptyStr
    requires_resolution: bool
    resolution_decision: ResolutionDecision | None = None
    resolved_by_user_id: IdentifierStr | None = None
    resolved_at: datetime | None = None
    created_at: datetime | None = None

    @model_validator(mode="after")
    def _validate_distinct_assertions(self) -> AssertionRelationshipRecord:
        if self.incoming_assertion_id == self.existing_assertion_id:
            raise ValueError(
                "AssertionRelationshipRecord requires incoming_assertion_id and existing_assertion_id to differ."
            )
        return self


class QueryPlan(StrictContractModel):
    """Bounded query planning contract for QUERY_MODEL."""

    original_query: NonEmptyStr
    standalone_query: NonEmptyStr
    intent: NonEmptyStr
    exact_terms: list[NonEmptyStr] = Field(default_factory=list)
    time_scope: NonEmptyStr | None = None
    subquestions: list[NonEmptyStr] = Field(default_factory=list, max_length=3)
    retrieval_variants: list[NonEmptyStr] = Field(min_length=1, max_length=4)
    clarification: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_original_in_variants(self) -> QueryPlan:
        if self.original_query not in self.retrieval_variants:
            raise ValueError("retrieval_variants must include original_query.")
        return self


class SubquestionAssessment(StrictContractModel):
    """Per-subquestion evidence sufficiency classification."""

    subquestion: NonEmptyStr
    outcome: EvidenceOutcome
    supporting_passage_ids: list[IdentifierStr] = Field(default_factory=list)
    conflicting_passage_ids: list[IdentifierStr] = Field(default_factory=list)
    missing_information: list[NonEmptyStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_passage_presence(self) -> SubquestionAssessment:
        if self.outcome == EvidenceOutcome.COMPLETE and not self.supporting_passage_ids:
            raise ValueError("Complete subquestion assessment requires supporting_passage_ids.")
        if self.outcome == EvidenceOutcome.CONFLICTING and not self.conflicting_passage_ids:
            raise ValueError("Conflicting subquestion assessment requires conflicting_passage_ids.")
        return self


class EvidenceAssessment(StrictContractModel):
    """Bounded sufficiency assessment and optional corrective retrieval proposal."""

    subquestions: list[SubquestionAssessment] = Field(min_length=1, max_length=3)
    overall_outcome: EvidenceOutcome | None = None
    missing_information: list[NonEmptyStr] = Field(default_factory=list)
    corrective_queries: list[NonEmptyStr] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def _validate_overall_consistency(self) -> EvidenceAssessment:
        if self.overall_outcome == EvidenceOutcome.COMPLETE and any(
            sq.outcome != EvidenceOutcome.COMPLETE for sq in self.subquestions
        ):
            raise ValueError(
                "overall_outcome cannot be 'complete' when any subquestion is not complete."
            )
        return self


class DraftClaim(StrictContractModel):
    """Single factual claim inside an AnswerDraft block citing evidence IDs."""

    claim_id: IdentifierStr | None = None
    text: NonEmptyStr
    evidence_ids: list[IdentifierStr] = Field(min_length=1)


class AnswerBlock(StrictContractModel):
    """Structured section/block inside an unverified server-side AnswerDraft."""

    text: NonEmptyStr
    claims: list[DraftClaim] = Field(default_factory=list)


class AnswerDraft(StrictContractModel):
    """Server-side structured answer draft generated before pre-display verification."""

    blocks: list[AnswerBlock] = Field(min_length=1)
    missing_information: list[NonEmptyStr] = Field(default_factory=list)
    conflicts: list[NonEmptyStr] = Field(default_factory=list)
    outcome: AnswerOutcome


class ClaimVerdict(StrictContractModel):
    """Verification verdict for a single factual claim in an AnswerDraft or prose."""

    claim_id: IdentifierStr
    claim_text: NonEmptyStr | None = None
    verdict: VerificationVerdict
    supporting_evidence_ids: list[IdentifierStr] = Field(default_factory=list)
    issue_codes: list[IdentifierStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_verdict_evidence(self) -> ClaimVerdict:
        if self.verdict == VerificationVerdict.SUPPORTED and not self.supporting_evidence_ids:
            raise ValueError("SUPPORTED claim verdict requires supporting_evidence_ids.")
        if self.verdict == VerificationVerdict.NOT_SUPPORTED and self.supporting_evidence_ids:
            raise ValueError("NOT_SUPPORTED claim verdict must not list supporting_evidence_ids.")
        return self


class AnswerVerification(StrictContractModel):
    """Pre-display verification result governing answer release or bounded repair."""

    claim_verdicts: list[ClaimVerdict] = Field(default_factory=list)
    verified_evidence_map: dict[
        IdentifierStr, Annotated[list[IdentifierStr], Field(min_length=1)]
    ] = Field(default_factory=dict)
    coverage_omissions: list[NonEmptyStr] = Field(default_factory=list)
    conflict_omissions: list[NonEmptyStr] = Field(default_factory=list)
    required_corrections: list[NonEmptyStr] = Field(default_factory=list)
    release_decision: ReleaseDecision

    @model_validator(mode="after")
    def _validate_release_gate(self) -> AnswerVerification:
        if self.release_decision == ReleaseDecision.APPROVE:
            if self.coverage_omissions or self.conflict_omissions or self.required_corrections:
                raise ValueError(
                    "Cannot approve answer while omissions or required_corrections remain."
                )
            if any(cv.verdict != VerificationVerdict.SUPPORTED for cv in self.claim_verdicts):
                raise ValueError(
                    "Cannot approve answer when any claim verdict is not SUPPORTED."
                )
        return self


class ApprovedAnswerRecord(StrictContractModel):
    """Persistence DTO for verified answers released to the user."""

    answer_id: IdentifierStr
    workspace_id: IdentifierStr
    user_id: IdentifierStr
    conversation_id: IdentifierStr | None = None
    approved_text: NonEmptyStr
    claim_evidence_map: dict[
        IdentifierStr, Annotated[list[ResolvedEvidenceSpan], Field(min_length=1)]
    ]
    verification: AnswerVerification
    created_at: datetime | None = None


# ---------------------------------------------------------------------------
# P01.S1.T3: Immutable ProcessingManifest & deterministic SHA-256 fingerprint
# ---------------------------------------------------------------------------


class ProcessingManifest(BaseModel):
    """Immutable processing provenance manifest with deterministic SHA-256 fingerprint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: NonEmptyStr
    parser_version: NonEmptyStr
    tokenizer_version: NonEmptyStr
    chunker_version: NonEmptyStr
    prompt_versions: dict[IdentifierStr, NonEmptyStr]
    model_versions: dict[IdentifierStr, NonEmptyStr]
    embedding_dimension: int = Field(gt=0)
    source_revision_id: IdentifierStr
    source_sha256: Sha256Hex
    config_checksum: NonEmptyStr
    embedding_generation: Sha256Hex | None = None
    manifest_fingerprint: Sha256Hex = Field(default="", validate_default=False)

    def fingerprint_payload(self) -> dict[str, Any]:
        """Return the canonical dictionary of all artifact-affecting manifest fields."""
        payload = {
            "schema_version": self.schema_version,
            "parser_version": self.parser_version,
            "tokenizer_version": self.tokenizer_version,
            "chunker_version": self.chunker_version,
            "prompt_versions": dict(sorted(self.prompt_versions.items())),
            "model_versions": dict(sorted(self.model_versions.items())),
            "embedding_dimension": self.embedding_dimension,
            "source_revision_id": self.source_revision_id,
            "source_sha256": self.source_sha256,
            "config_checksum": self.config_checksum,
        }
        if self.embedding_generation is not None:
            # Only present when set so pre-A2 manifest fingerprints stay stable.
            payload["embedding_generation"] = self.embedding_generation
        return payload

    def compute_fingerprint(self) -> str:
        """Compute deterministic SHA-256 fingerprint across all artifact-affecting fields."""
        encoded = json.dumps(
            self.fingerprint_payload(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @model_validator(mode="after")
    def _populate_or_verify_fingerprint(self) -> ProcessingManifest:
        expected = self.compute_fingerprint()
        if "manifest_fingerprint" not in self.model_fields_set:
            object.__setattr__(self, "manifest_fingerprint", expected)
        elif self.manifest_fingerprint != expected:
            raise ValueError(
                "manifest_fingerprint does not match canonical ProcessingManifest digest."
            )
        return self


__all__ = [
    "CONTRACT_SCHEMA_VERSION",
    "WIKIME_SPAN_NAMESPACE",
    "AnswerBlock",
    "AnswerDraft",
    "AnswerOutcome",
    "AnswerVerification",
    "ApprovedAnswerRecord",
    "Assertion",
    "AssertionCandidate",
    "AssertionKind",
    "AssertionPolarity",
    "AssertionRecord",
    "AssertionRelationship",
    "AssertionRelationshipRecord",
    "AssertionVerification",
    "AssertionVerificationRecord",
    "ClaimVerdict",
    "DraftClaim",
    "EvidenceAssessment",
    "EvidenceOutcome",
    "EvidenceRef",
    "IdentifierStr",
    "ModelEvidenceRef",
    "NonEmptyStr",
    "ProcessingManifest",
    "QueryPlan",
    "RelationshipType",
    "ReleaseDecision",
    "ResolutionDecision",
    "ResolvedEvidenceSpan",
    "Sha256Hex",
    "SourceBlockSpan",
    "SourceBlockType",
    "SpanResolutionError",
    "StrictContractModel",
    "StructuredExtraction",
    "SubquestionAssessment",
    "VerificationVerdict",
    "compute_config_checksum",
    "compute_source_sha256",
    "resolve_evidence_span",
]
