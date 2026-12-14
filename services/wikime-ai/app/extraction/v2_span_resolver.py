"""Deterministic strict span resolution for extracted v2 assertion candidates.

Implements Phase 4 Stage 4.1 task P04.S1.T3:
- Validates model-provided ``ModelEvidenceRef[]`` (``block_id``, ``quotation``,
  optional ``source_id``) strictly against unmodified
  ``LosslessParsedDocument.source_text`` and
  ``LosslessParsedDocument.to_source_block_spans()`` via
  ``wikime_db.contracts.resolve_evidence_span``.
- Never mutates ``source_text`` and never guesses or relaxes offsets on missing,
  modified, truncated, or intra-block ambiguous quotations.
- Deduplicates identical resolved ``(block_id, start, end)`` spans per assertion
  in first-seen order and assigns deterministic UUIDv5 ``assertion_id`` values
  keyed by ``source_revision_id``, canonical span coordinates, and canonicalized
  ``text``/``kind``/``polarity``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence

from pydantic import ConfigDict, Field
from wikime_db.contracts import (
    WIKIME_SPAN_NAMESPACE,
    Assertion,
    AssertionCandidate,
    AssertionKind,
    AssertionPolarity,
    EvidenceRef,
    IdentifierStr,
    ResolvedEvidenceSpan,
    SourceBlockSpan,
    SpanResolutionError,
    StrictContractModel,
    resolve_evidence_span,
)

from app.extraction.lossless_parser import LosslessParsedDocument

WIKIME_ASSERTION_NAMESPACE = uuid.uuid5(WIKIME_SPAN_NAMESPACE, "wikime:assertion:v2")

REJECTED_SPAN_CODES: frozenset[str] = frozenset(
    {
        "EMPTY_EVIDENCE_REFS",
        "EMPTY_QUOTATION",
        "SOURCE_ID_MISMATCH",
        "DUPLICATE_BLOCK_ID",
        "UNKNOWN_BLOCK_ID",
        "OUT_OF_RANGE_BLOCK_SPAN",
        "BLOCK_TEXT_MISMATCH",
        "QUOTATION_NOT_FOUND",
        "AMBIGUOUS_QUOTATION",
        "OUT_OF_RANGE_RESOLVED_SPAN",
    }
)


def _validate_identifier(value: str, field_name: str = "source_revision_id") -> str:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise SpanResolutionError(
            "INVALID_SOURCE_REVISION_ID",
            f"{field_name} must be non-empty and contain no whitespace.",
        )
    return value


class SpanRejectionDetail(StrictContractModel):
    """Typed rejection record for a single unresolvable evidence reference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    block_id: str | None = None
    quotation: str
    error_code: str
    reason: str


class EvidenceRefResolutionResult(StrictContractModel):
    """Resolution outcome for a sequence of model-provided evidence references."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolved_spans: list[ResolvedEvidenceSpan] = Field(default_factory=list)
    rejections: list[SpanRejectionDetail] = Field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        """Return True only when at least one span resolved and zero failed."""
        return bool(self.resolved_spans) and not self.rejections


class RejectedAssertionCandidate(StrictContractModel):
    """Candidate assertion rejected because one or more evidence refs failed resolution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_index: int = Field(ge=0)
    candidate: AssertionCandidate
    rejections: list[SpanRejectionDetail] = Field(min_length=1)


class ResolvedAssertionCandidate(StrictContractModel):
    """Verified candidate promoted to a canonical Assertion with exact Unicode spans."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_index: int = Field(ge=0)
    assertion: Assertion
    resolved_spans: list[ResolvedEvidenceSpan] = Field(min_length=1)
    heading_paths: list[list[str]] = Field(default_factory=list)


class AssertionSpanResolutionBatch(StrictContractModel):
    """Deterministic batch result partitioning resolved and rejected assertions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_revision_id: IdentifierStr
    resolved: list[ResolvedAssertionCandidate] = Field(default_factory=list)
    rejected: list[RejectedAssertionCandidate] = Field(default_factory=list)


def build_deterministic_assertion_id(
    *,
    source_revision_id: str,
    resolved_spans: Sequence[ResolvedEvidenceSpan],
    text: str,
    kind: AssertionKind,
    polarity: AssertionPolarity,
) -> str:
    """Compute a deterministic UUIDv5 assertion ID from revision, spans, and claim core."""
    rev_id = _validate_identifier(source_revision_id)
    if not resolved_spans:
        raise ValueError("resolved_spans must contain at least one ResolvedEvidenceSpan.")
    canonical_text = " ".join(text.strip().split())
    if not canonical_text:
        raise ValueError("Assertion text must not be empty or whitespace-only.")

    canonical_spans = [
        {
            "block_id": span.block_id,
            "start": span.start,
            "end": span.end,
        }
        for span in sorted(
            resolved_spans,
            key=lambda item: (item.start, item.end, item.block_id),
        )
    ]
    payload = {
        "source_revision_id": rev_id,
        "spans": canonical_spans,
        "text": canonical_text,
        "kind": kind.value,
        "polarity": polarity.value,
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return str(uuid.uuid5(WIKIME_ASSERTION_NAMESPACE, encoded))


def resolve_evidence_refs(
    document: LosslessParsedDocument,
    evidence_refs: Sequence[EvidenceRef],
    *,
    source_revision_id: str,
    source_block_spans: Sequence[SourceBlockSpan] | None = None,
) -> EvidenceRefResolutionResult:
    """Strictly resolve model evidence references against ``document`` without guessing.

    Validates every reference in ``evidence_refs`` (never short-circuiting on the
    first failure) and deduplicates identical resolved ``(block_id, start, end)``
    spans while preserving first-seen order.
    """
    rev_id = _validate_identifier(source_revision_id)
    blocks = (
        list(source_block_spans)
        if source_block_spans is not None
        else document.to_source_block_spans()
    )

    if not evidence_refs:
        return EvidenceRefResolutionResult(
            resolved_spans=[],
            rejections=[
                SpanRejectionDetail(
                    block_id=None,
                    quotation="",
                    error_code="EMPTY_EVIDENCE_REFS",
                    reason="Candidate must cite at least one evidence reference.",
                )
            ],
        )

    resolved_spans: list[ResolvedEvidenceSpan] = []
    rejections: list[SpanRejectionDetail] = []
    seen_coords: set[tuple[str, int, int]] = set()

    for ref in evidence_refs:
        try:
            span = resolve_evidence_span(
                document.source_text,
                blocks,
                ref,
                source_revision_id=rev_id,
            )
        except SpanResolutionError as exc:
            rejections.append(
                SpanRejectionDetail(
                    block_id=exc.block_id if exc.block_id is not None else ref.block_id,
                    quotation=ref.quotation,
                    error_code=exc.code,
                    reason=exc.message,
                )
            )
            continue

        coord_key = (span.block_id, span.start, span.end)
        if coord_key not in seen_coords:
            seen_coords.add(coord_key)
            resolved_spans.append(span)

    return EvidenceRefResolutionResult(
        resolved_spans=resolved_spans,
        rejections=rejections,
    )


def _extract_unique_heading_paths(
    resolved_spans: Sequence[ResolvedEvidenceSpan],
) -> list[list[str]]:
    heading_paths: list[list[str]] = []
    seen_paths: set[tuple[str, ...]] = set()
    for span in resolved_spans:
        if not span.heading_path:
            continue
        path_key = tuple(span.heading_path)
        if path_key not in seen_paths:
            seen_paths.add(path_key)
            heading_paths.append(list(span.heading_path))
    return heading_paths


def resolve_assertion_candidates(
    document: LosslessParsedDocument,
    candidates: Sequence[AssertionCandidate],
    *,
    source_revision_id: str,
    manifest_fingerprint: str | None = None,
) -> AssertionSpanResolutionBatch:
    """Resolve and verify all ``evidence_refs`` for a batch of ``AssertionCandidate``s.

    Every ``ModelEvidenceRef`` on a candidate must resolve verbatim within its
    target block. Candidates with empty ``evidence_refs`` or any failed reference
    (missing, modified, truncated, unknown block, source mismatch, or intra-block
    ambiguous quotation) are placed in ``rejected`` with full
    ``SpanRejectionDetail`` entries rather than dropping bad refs or guessing
    offsets.
    """
    rev_id = _validate_identifier(source_revision_id)
    if manifest_fingerprint is not None and not manifest_fingerprint.strip():
        raise ValueError("manifest_fingerprint must not be blank when provided.")

    source_block_spans = document.to_source_block_spans()
    resolved_candidates: list[ResolvedAssertionCandidate] = []
    rejected_candidates: list[RejectedAssertionCandidate] = []

    for idx, candidate in enumerate(candidates):
        ref_result = resolve_evidence_refs(
            document,
            candidate.evidence_refs,
            source_revision_id=rev_id,
            source_block_spans=source_block_spans,
        )
        if not ref_result.is_valid:
            rejections = list(ref_result.rejections)
            if not rejections:
                rejections.append(
                    SpanRejectionDetail(
                        block_id=None,
                        quotation="",
                        error_code="EMPTY_EVIDENCE_REFS",
                        reason="Candidate produced no resolved evidence spans.",
                    )
                )
            rejected_candidates.append(
                RejectedAssertionCandidate(
                    candidate_index=idx,
                    candidate=candidate,
                    rejections=rejections,
                )
            )
            continue

        resolved_spans = ref_result.resolved_spans
        assertion_id = build_deterministic_assertion_id(
            source_revision_id=rev_id,
            resolved_spans=resolved_spans,
            text=candidate.text,
            kind=candidate.kind,
            polarity=candidate.polarity,
        )
        assertion = Assertion(
            assertion_id=assertion_id,
            text=candidate.text,
            kind=candidate.kind,
            subject=candidate.subject,
            relation=candidate.relation,
            value=candidate.value,
            polarity=candidate.polarity,
            conditions=list(candidate.conditions),
            quantities_and_units=list(candidate.quantities_and_units),
            attribution=candidate.attribution,
            explicit_time=candidate.explicit_time,
            evidence_refs=list(resolved_spans),
        )
        resolved_candidates.append(
            ResolvedAssertionCandidate(
                candidate_index=idx,
                assertion=assertion,
                resolved_spans=list(resolved_spans),
                heading_paths=_extract_unique_heading_paths(resolved_spans),
            )
        )

    return AssertionSpanResolutionBatch(
        source_revision_id=rev_id,
        resolved=resolved_candidates,
        rejected=rejected_candidates,
    )


__all__ = [
    "REJECTED_SPAN_CODES",
    "WIKIME_ASSERTION_NAMESPACE",
    "AssertionSpanResolutionBatch",
    "EvidenceRefResolutionResult",
    "RejectedAssertionCandidate",
    "ResolvedAssertionCandidate",
    "SpanRejectionDetail",
    "build_deterministic_assertion_id",
    "resolve_assertion_candidates",
    "resolve_evidence_refs",
]
