"""Unit tests for Phase 1 Stage 1.1 shared contracts, span resolution, and manifests."""

from __future__ import annotations

import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

import wikime_db
from wikime_db.contracts import (
    AnswerBlock,
    AnswerDraft,
    AnswerOutcome,
    AnswerVerification,
    ApprovedAnswerRecord,
    Assertion,
    AssertionCandidate,
    AssertionKind,
    AssertionPolarity,
    AssertionRecord,
    AssertionRelationship,
    AssertionRelationshipRecord,
    AssertionVerification,
    AssertionVerificationRecord,
    ClaimVerdict,
    DraftClaim,
    EvidenceAssessment,
    EvidenceOutcome,
    EvidenceRef,
    ModelEvidenceRef,
    ProcessingManifest,
    QueryPlan,
    RelationshipType,
    ReleaseDecision,
    ResolutionDecision,
    ResolvedEvidenceSpan,
    SourceBlockSpan,
    SourceBlockType,
    SpanResolutionError,
    StructuredExtraction,
    SubquestionAssessment,
    VerificationVerdict,
    compute_config_checksum,
    compute_source_sha256,
    resolve_evidence_span,
)


def _sample_sha256(text: str = "sample") -> str:
    return compute_source_sha256(text)


def _sample_resolved_span(
    quotation: str = "Postgres 18 on Neon",
    *,
    start: int = 10,
    span_id: str = "span-1",
) -> ResolvedEvidenceSpan:
    return ResolvedEvidenceSpan(
        span_id=span_id,
        source_revision_id="rev-1",
        block_id="blk-1",
        start=start,
        end=start + len(quotation),
        quotation=quotation,
        heading_path=["Architecture"],
    )


def _sample_manifest(**overrides: object) -> ProcessingManifest:
    base: dict[str, object] = {
        "schema_version": "1.0.0",
        "parser_version": "parser-1.0.0",
        "tokenizer_version": "tiktoken-cl100k-1.0.0",
        "chunker_version": "chunker-1.0.0",
        "prompt_versions": {"structure": "v1", "verify": "v1"},
        "model_versions": {
            "STRUCTURE_MODEL": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "EMBEDDING_MODEL": "nvidia/nemotron-3.5-embed-1b",
        },
        "embedding_dimension": 2048,
        "source_revision_id": "rev-001",
        "source_sha256": _sample_sha256("Atlas uses Postgres 18."),
        "config_checksum": compute_config_checksum({"chunk_target": 400, "hard_max": 600}),
    }
    base.update(overrides)
    return ProcessingManifest(**base)  # type: ignore[arg-type]


def test_package_reexports_contract_symbols() -> None:
    expected = (
        "EvidenceRef",
        "ModelEvidenceRef",
        "ResolvedEvidenceSpan",
        "SourceBlockSpan",
        "SpanResolutionError",
        "resolve_evidence_span",
        "Assertion",
        "AssertionCandidate",
        "AssertionRecord",
        "AssertionVerification",
        "AssertionRelationship",
        "QueryPlan",
        "EvidenceAssessment",
        "AnswerDraft",
        "AnswerVerification",
        "ProcessingManifest",
    )
    for name in expected:
        assert hasattr(wikime_db, name)


# ---------------------------------------------------------------------------
# P01.S1.T1: Shared schemas, round-trips, boundary separation, bounds/enums
# ---------------------------------------------------------------------------


def test_evidence_ref_distinguishes_model_boundary_and_persistence() -> None:
    model_ref = ModelEvidenceRef(block_id="blk-1", quotation="Postgres 18")
    assert EvidenceRef.model_validate_json(model_ref.model_dump_json()) == EvidenceRef(
        block_id="blk-1", quotation="Postgres 18"
    )

    with pytest.raises(ValidationError):
        ModelEvidenceRef(block_id="blk-1", quotation="Postgres 18", start=0, end=11)  # type: ignore[call-arg]

    resolved = _sample_resolved_span("Postgres 18", start=4)
    assert ResolvedEvidenceSpan.model_validate_json(resolved.model_dump_json()) == resolved

    with pytest.raises(ValidationError):
        ResolvedEvidenceSpan(
            span_id="span-1",
            source_revision_id="rev-1",
            block_id="blk-1",
            start=4,
            end=20,
            quotation="Postgres 18",
        )


@pytest.mark.parametrize(
    "kind",
    [
        AssertionKind.FACT,
        AssertionKind.PREFERENCE,
        AssertionKind.DECISION,
        AssertionKind.INSTRUCTION,
        AssertionKind.HYPOTHESIS,
        AssertionKind.QUESTION,
    ],
)
def test_assertion_candidate_domain_and_record_round_trips(kind: AssertionKind) -> None:
    candidate = AssertionCandidate(
        text="We decided to use Postgres 18 for 30 days.",
        kind=kind,
        subject="Database",
        relation="engine",
        value="Postgres 18",
        polarity=AssertionPolarity.AFFIRMATIVE,
        conditions=["only for staging"],
        quantities_and_units=["30 days"],
        attribution="Siddhant",
        explicit_time="2026-12-10",
        evidence_refs=[ModelEvidenceRef(block_id="blk-1", quotation="Postgres 18")],
    )
    assert AssertionCandidate.model_validate_json(candidate.model_dump_json()) == candidate

    # Provider output forbids persistence fields
    with pytest.raises(ValidationError):
        AssertionCandidate(
            **candidate.model_dump(),
            assertion_id="asrt-1",  # type: ignore[call-arg]
        )

    span = _sample_resolved_span("Postgres 18", start=18)
    assertion = Assertion(
        assertion_id="asrt-1",
        text=candidate.text,
        kind=kind,
        subject=candidate.subject,
        relation=candidate.relation,
        value=candidate.value,
        polarity=candidate.polarity,
        conditions=candidate.conditions,
        quantities_and_units=candidate.quantities_and_units,
        attribution=candidate.attribution,
        explicit_time=candidate.explicit_time,
        evidence_refs=[span],
    )
    assert Assertion.model_validate_json(assertion.model_dump_json()) == assertion

    manifest = _sample_manifest()
    record = AssertionRecord(
        assertion_id="asrt-1",
        workspace_id="ws-1",
        user_id="usr-1",
        source_revision_id="rev-1",
        text=candidate.text,
        kind=kind,
        polarity=AssertionPolarity.NEGATIVE,
        conditions=["unless disabled"],
        quantities_and_units=["30 days"],
        attribution="Siddhant",
        explicit_time="2026-12-10",
        evidence_refs=[span],
        verification_verdict=VerificationVerdict.SUPPORTED,
        manifest_fingerprint=manifest.manifest_fingerprint,
        created_at=datetime(2026, 12, 14, 3, 0, tzinfo=UTC),
    )
    assert AssertionRecord.model_validate_json(record.model_dump_json()) == record

    # Persistence DTO rejects unresolved ModelEvidenceRef
    with pytest.raises(ValidationError):
        AssertionRecord(
            assertion_id="asrt-1",
            workspace_id="ws-1",
            user_id="usr-1",
            source_revision_id="rev-1",
            text=candidate.text,
            kind=kind,
            polarity=AssertionPolarity.AFFIRMATIVE,
            evidence_refs=[ModelEvidenceRef(block_id="blk-1", quotation="Postgres 18")],  # type: ignore[list-item]
            verification_verdict=VerificationVerdict.SUPPORTED,
            manifest_fingerprint=manifest.manifest_fingerprint,
        )


def test_structured_extraction_and_invalid_assertion_enums_rejected() -> None:
    extraction = StructuredExtraction(
        title="Atlas Migration Notes",
        summary="Migration notes for Atlas.",
        topics=["database", "migration"],
        entities=["Atlas", "Postgres 18"],
        assertions=[
            AssertionCandidate(
                text="Atlas uses Postgres 18.",
                kind=AssertionKind.FACT,
                polarity=AssertionPolarity.AFFIRMATIVE,
                evidence_refs=[ModelEvidenceRef(block_id="blk-1", quotation="Postgres 18")],
            )
        ],
    )
    assert StructuredExtraction.model_validate_json(extraction.model_dump_json()) == extraction

    with pytest.raises(ValidationError):
        AssertionCandidate(
            text="Invalid kind",
            kind="opinion",  # type: ignore[arg-type]
            polarity=AssertionPolarity.AFFIRMATIVE,
            evidence_refs=[ModelEvidenceRef(block_id="blk-1", quotation="quote")],
        )

    with pytest.raises(ValidationError):
        AssertionCandidate(
            text="Invalid polarity",
            kind=AssertionKind.FACT,
            polarity="positive",  # type: ignore[arg-type]
            evidence_refs=[ModelEvidenceRef(block_id="blk-1", quotation="quote")],
        )

    with pytest.raises(ValidationError):
        AssertionCandidate(
            text="Missing refs",
            kind=AssertionKind.FACT,
            polarity=AssertionPolarity.AFFIRMATIVE,
            evidence_refs=[],
        )


@pytest.mark.parametrize(
    ("verdict", "ev_ids", "corrected"),
    [
        (VerificationVerdict.SUPPORTED, ["ev-1"], None),
        (VerificationVerdict.PARTIALLY_SUPPORTED, ["ev-1"], "Corrected claim"),
        (VerificationVerdict.CONTRADICTED, [], "Corrected claim"),
        (VerificationVerdict.NOT_SUPPORTED, [], None),
    ],
)
def test_assertion_verification_round_trip_and_rules(
    verdict: VerificationVerdict,
    ev_ids: list[str],
    corrected: str | None,
) -> None:
    item = AssertionVerification(
        assertion_id="asrt-1",
        verdict=verdict,
        supporting_evidence_ids=ev_ids,
        issue_codes=["UNIT_MISMATCH"] if verdict != VerificationVerdict.SUPPORTED else [],
        corrected_text=corrected,
    )
    assert AssertionVerification.model_validate_json(item.model_dump_json()) == item

    manifest = _sample_manifest()
    rec = AssertionVerificationRecord(
        verification_id="ver-1",
        source_revision_id="rev-1",
        assertion_id=item.assertion_id,
        verdict=item.verdict,
        supporting_evidence_ids=item.supporting_evidence_ids,
        issue_codes=item.issue_codes,
        corrected_text=item.corrected_text,
        manifest_fingerprint=manifest.manifest_fingerprint,
    )
    assert AssertionVerificationRecord.model_validate_json(rec.model_dump_json()) == rec


def test_assertion_verification_rejects_invalid_combinations() -> None:
    with pytest.raises(ValidationError):
        AssertionVerification(
            assertion_id="asrt-1",
            verdict=VerificationVerdict.SUPPORTED,
            supporting_evidence_ids=[],
        )

    with pytest.raises(ValidationError):
        AssertionVerification(
            assertion_id="asrt-1",
            verdict=VerificationVerdict.NOT_SUPPORTED,
            supporting_evidence_ids=["ev-1"],
        )

    with pytest.raises(ValidationError):
        AssertionVerification(
            assertion_id="asrt-1",
            verdict="MAYBE",  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "rel_type",
    [
        RelationshipType.DUPLICATE,
        RelationshipType.COMPLEMENTARY,
        RelationshipType.CONTRADICTORY,
        RelationshipType.TEMPORAL_CHANGE,
        RelationshipType.UNRELATED,
        RelationshipType.UNCERTAIN,
    ],
)
def test_assertion_relationship_round_trip_and_distinct_ids(
    rel_type: RelationshipType,
) -> None:
    rel = AssertionRelationship(
        incoming_assertion_id="asrt-new",
        existing_assertion_id="asrt-old",
        relationship=rel_type,
        evidence_ids=["ev-1", "ev-2"],
        explanation="Comparison explanation.",
        requires_resolution=rel_type in {RelationshipType.DUPLICATE, RelationshipType.CONTRADICTORY},
    )
    assert AssertionRelationship.model_validate_json(rel.model_dump_json()) == rel

    rec = AssertionRelationshipRecord(
        relationship_id="rel-1",
        workspace_id="ws-1",
        user_id="usr-1",
        incoming_assertion_id="asrt-new",
        existing_assertion_id="asrt-old",
        relationship=rel_type,
        evidence_ids=["ev-1", "ev-2"],
        explanation="Comparison explanation.",
        requires_resolution=rel.requires_resolution,
        resolution_decision=ResolutionDecision.KEEP_BOTH,
    )
    assert AssertionRelationshipRecord.model_validate_json(rec.model_dump_json()) == rec


def test_assertion_relationship_rejects_self_comparison_and_unknown_enum() -> None:
    with pytest.raises(ValidationError):
        AssertionRelationship(
            incoming_assertion_id="asrt-1",
            existing_assertion_id="asrt-1",
            relationship=RelationshipType.DUPLICATE,
            evidence_ids=["ev-1"],
            explanation="Self",
            requires_resolution=True,
        )

    with pytest.raises(ValidationError):
        AssertionRelationship(
            incoming_assertion_id="asrt-1",
            existing_assertion_id="asrt-2",
            relationship="CONFLICTING",  # type: ignore[arg-type]
            evidence_ids=["ev-1"],
            explanation="Bad enum",
            requires_resolution=True,
        )


def test_query_plan_round_trip_and_bounds() -> None:
    plan = QueryPlan(
        original_query="Which DB did Atlas move to in Dec 2026?",
        standalone_query="Which database did Project Atlas migrate to in December 2026?",
        intent="factual_lookup",
        exact_terms=["Atlas", "Dec 2026"],
        time_scope="2026-12",
        subquestions=["Which database?", "When did migration occur?"],
        retrieval_variants=[
            "Which DB did Atlas move to in Dec 2026?",
            "Project Atlas database migration December 2026",
        ],
        clarification=None,
    )
    assert QueryPlan.model_validate_json(plan.model_dump_json()) == plan

    # Max 3 subquestions
    with pytest.raises(ValidationError):
        QueryPlan(
            original_query="q",
            standalone_query="q",
            intent="lookup",
            subquestions=["s1", "s2", "s3", "s4"],
            retrieval_variants=["q"],
        )

    # Max 4 retrieval_variants
    with pytest.raises(ValidationError):
        QueryPlan(
            original_query="q",
            standalone_query="q",
            intent="lookup",
            retrieval_variants=["q", "v2", "v3", "v4", "v5"],
        )

    # original_query must be included in retrieval_variants
    with pytest.raises(ValidationError):
        QueryPlan(
            original_query="q",
            standalone_query="q",
            intent="lookup",
            retrieval_variants=["other variant"],
        )


@pytest.mark.parametrize(
    ("outcome", "supporting", "conflicting"),
    [
        (EvidenceOutcome.COMPLETE, ["p1"], []),
        (EvidenceOutcome.PARTIAL, ["p1"], []),
        (EvidenceOutcome.CONFLICTING, ["p1"], ["p2"]),
        (EvidenceOutcome.AMBIGUOUS, [], []),
        (EvidenceOutcome.INSUFFICIENT, [], []),
    ],
)
def test_evidence_assessment_round_trip_and_bounds(
    outcome: EvidenceOutcome,
    supporting: list[str],
    conflicting: list[str],
) -> None:
    sq = SubquestionAssessment(
        subquestion="Which database?",
        outcome=outcome,
        supporting_passage_ids=supporting,
        conflicting_passage_ids=conflicting,
        missing_information=[] if outcome == EvidenceOutcome.COMPLETE else ["cutover date"],
    )
    assessment = EvidenceAssessment(
        subquestions=[sq],
        overall_outcome=outcome,
        corrective_queries=["Atlas cutover date"] if outcome != EvidenceOutcome.COMPLETE else [],
    )
    assert EvidenceAssessment.model_validate_json(assessment.model_dump_json()) == assessment


def test_evidence_assessment_rejects_invalid_bounds_and_invariants() -> None:
    # > 2 corrective queries rejected
    with pytest.raises(ValidationError):
        EvidenceAssessment(
            subquestions=[
                SubquestionAssessment(
                    subquestion="q1",
                    outcome=EvidenceOutcome.INSUFFICIENT,
                )
            ],
            corrective_queries=["q1", "q2", "q3"],
        )

    # > 3 subquestions rejected
    with pytest.raises(ValidationError):
        EvidenceAssessment(
            subquestions=[
                SubquestionAssessment(subquestion=f"q{i}", outcome=EvidenceOutcome.INSUFFICIENT)
                for i in range(4)
            ]
        )

    # complete without supporting_passage_ids rejected
    with pytest.raises(ValidationError):
        SubquestionAssessment(
            subquestion="q1",
            outcome=EvidenceOutcome.COMPLETE,
            supporting_passage_ids=[],
        )

    # conflicting without conflicting_passage_ids rejected
    with pytest.raises(ValidationError):
        SubquestionAssessment(
            subquestion="q1",
            outcome=EvidenceOutcome.CONFLICTING,
            supporting_passage_ids=["p1"],
            conflicting_passage_ids=[],
        )

    # overall_outcome complete rejected when subquestion is partial
    with pytest.raises(ValidationError):
        EvidenceAssessment(
            subquestions=[
                SubquestionAssessment(
                    subquestion="q1",
                    outcome=EvidenceOutcome.PARTIAL,
                    supporting_passage_ids=["p1"],
                )
            ],
            overall_outcome=EvidenceOutcome.COMPLETE,
        )


def test_answer_draft_and_verification_round_trips_and_gate_rules() -> None:
    draft = AnswerDraft(
        blocks=[
            AnswerBlock(
                text="Atlas migrated to Postgres 18.",
                claims=[
                    DraftClaim(
                        claim_id="c1",
                        text="Atlas migrated to Postgres 18.",
                        evidence_ids=["p1"],
                    )
                ],
            )
        ],
        missing_information=[],
        conflicts=[],
        outcome=AnswerOutcome.COMPLETE,
    )
    assert AnswerDraft.model_validate_json(draft.model_dump_json()) == draft

    for decision in (
        ReleaseDecision.APPROVE,
        ReleaseDecision.REPAIR,
        ReleaseDecision.PARTIAL_ONLY,
        ReleaseDecision.ABSTAIN,
    ):
        verification = AnswerVerification(
            claim_verdicts=[
                ClaimVerdict(
                    claim_id="c1",
                    claim_text="Atlas migrated to Postgres 18.",
                    verdict=(
                        VerificationVerdict.SUPPORTED
                        if decision == ReleaseDecision.APPROVE
                        else VerificationVerdict.PARTIALLY_SUPPORTED
                    ),
                    supporting_evidence_ids=["p1"],
                )
            ],
            verified_evidence_map={"c1": ["p1"]},
            coverage_omissions=[] if decision == ReleaseDecision.APPROVE else ["missing region"],
            conflict_omissions=[],
            required_corrections=[] if decision == ReleaseDecision.APPROVE else ["state region missing"],
            release_decision=decision,
        )
        assert AnswerVerification.model_validate_json(verification.model_dump_json()) == verification

    approved_ver = AnswerVerification(
        claim_verdicts=[
            ClaimVerdict(
                claim_id="c1",
                verdict=VerificationVerdict.SUPPORTED,
                supporting_evidence_ids=["p1"],
            )
        ],
        verified_evidence_map={"c1": ["p1"]},
        release_decision=ReleaseDecision.APPROVE,
    )
    approved_rec = ApprovedAnswerRecord(
        answer_id="ans-1",
        workspace_id="ws-1",
        user_id="usr-1",
        approved_text="Atlas migrated to Postgres 18.",
        claim_evidence_map={"c1": [_sample_resolved_span("Postgres 18", start=18)]},
        verification=approved_ver,
    )
    assert ApprovedAnswerRecord.model_validate_json(approved_rec.model_dump_json()) == approved_rec


def test_answer_draft_and_verification_reject_invalid_inputs() -> None:
    # Claim must cite at least one evidence ID
    with pytest.raises(ValidationError):
        DraftClaim(text="Claim", evidence_ids=[])

    # Empty blocks rejected
    with pytest.raises(ValidationError):
        AnswerDraft(blocks=[], outcome=AnswerOutcome.ABSTAIN)

    # Approve rejected when omissions or required_corrections exist
    with pytest.raises(ValidationError):
        AnswerVerification(
            claim_verdicts=[
                ClaimVerdict(
                    claim_id="c1",
                    verdict=VerificationVerdict.SUPPORTED,
                    supporting_evidence_ids=["p1"],
                )
            ],
            coverage_omissions=["missing part 2"],
            release_decision=ReleaseDecision.APPROVE,
        )

    # Approve rejected when a claim is not SUPPORTED
    with pytest.raises(ValidationError):
        AnswerVerification(
            claim_verdicts=[
                ClaimVerdict(
                    claim_id="c1",
                    verdict=VerificationVerdict.CONTRADICTED,
                    supporting_evidence_ids=[],
                )
            ],
            release_decision=ReleaseDecision.APPROVE,
        )

    # Invalid ID with whitespace rejected
    with pytest.raises(ValidationError):
        ClaimVerdict(
            claim_id="bad id",
            verdict=VerificationVerdict.NOT_SUPPORTED,
        )


# ---------------------------------------------------------------------------
# P01.S1.T3: Unicode code-point span resolution
# ---------------------------------------------------------------------------


def test_resolve_evidence_span_unicode_emoji_and_mixed_scripts() -> None:
    source_text = (
        "# Café ☕ Notes\n\n"
        "  Indent: नमस्ते 🙏 team moved 🚀 to Neon on 2026-12-11."
    )
    heading = "# Café ☕ Notes"
    body = "  Indent: नमस्ते 🙏 team moved 🚀 to Neon on 2026-12-11."
    b1_start = 0
    b1_end = len(heading)
    b2_start = len(heading) + 2  # after "\n\n"
    b2_end = b2_start + len(body)

    blocks = [
        SourceBlockSpan(
            block_id="blk-1",
            block_type=SourceBlockType.HEADING,
            heading_path=["Café ☕ Notes"],
            start=b1_start,
            end=b1_end,
            text=heading,
        ),
        SourceBlockSpan(
            block_id="blk-2",
            block_type=SourceBlockType.PARAGRAPH,
            heading_path=["Café ☕ Notes"],
            start=b2_start,
            end=b2_end,
            text=body,
        ),
    ]

    quotation = "नमस्ते 🙏 team moved 🚀 to Neon"
    ref = ModelEvidenceRef(block_id="blk-2", quotation=quotation)
    resolved = resolve_evidence_span(
        source_text,
        blocks,
        ref,
        source_revision_id="rev-unicode-1",
    )

    assert source_text[resolved.start : resolved.end] == quotation
    assert resolved.end - resolved.start == len(quotation)
    # Verify code-point length differs from UTF-16 code units because of supplementary-plane emojis
    assert len(quotation.encode("utf-16-le")) // 2 > len(quotation)
    assert resolved.heading_path == ["Café ☕ Notes"]

    # Deterministic UUIDv5 span_id when omitted
    resolved_again = resolve_evidence_span(
        source_text,
        blocks,
        ref,
        source_revision_id="rev-unicode-1",
    )
    assert resolved_again.span_id == resolved.span_id
    assert uuid.UUID(resolved.span_id).version == 5


def test_resolve_evidence_span_rejections() -> None:
    source_text = "First block alpha.\n\nSecond block foo bar foo and aaa."
    b1 = SourceBlockSpan(
        block_id="blk-1",
        block_type=SourceBlockType.PARAGRAPH,
        start=0,
        end=18,
        text="First block alpha.",
    )
    b2 = SourceBlockSpan(
        block_id="blk-2",
        block_type=SourceBlockType.PARAGRAPH,
        start=20,
        end=len(source_text),
        text="Second block foo bar foo and aaa.",
    )
    blocks = [b1, b2]

    # Unknown block_id
    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_evidence_span(
            source_text,
            blocks,
            ModelEvidenceRef(block_id="blk-missing", quotation="alpha"),
            source_revision_id="rev-1",
        )
    assert exc_info.value.code == "UNKNOWN_BLOCK_ID"

    # Source ID mismatch
    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_evidence_span(
            source_text,
            blocks,
            ModelEvidenceRef(block_id="blk-1", quotation="alpha", source_id="rev-other"),
            source_revision_id="rev-1",
        )
    assert exc_info.value.code == "SOURCE_ID_MISMATCH"

    # Quotation missing from referenced block (even though present in another block)
    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_evidence_span(
            source_text,
            blocks,
            ModelEvidenceRef(block_id="blk-2", quotation="alpha"),
            source_revision_id="rev-1",
        )
    assert exc_info.value.code == "QUOTATION_NOT_FOUND"

    # Ambiguous non-overlapping repeated quotation in block
    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_evidence_span(
            source_text,
            blocks,
            ModelEvidenceRef(block_id="blk-2", quotation="foo"),
            source_revision_id="rev-1",
        )
    assert exc_info.value.code == "AMBIGUOUS_QUOTATION"

    # Ambiguous overlapping repeated quotation in block ("aa" inside "aaa")
    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_evidence_span(
            source_text,
            blocks,
            ModelEvidenceRef(block_id="blk-2", quotation="aa"),
            source_revision_id="rev-1",
        )
    assert exc_info.value.code == "AMBIGUOUS_QUOTATION"

    # Empty quotation bypassed via model_construct
    empty_ref = ModelEvidenceRef.model_construct(block_id="blk-1", quotation="   ", source_id=None)
    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_evidence_span(source_text, blocks, empty_ref, source_revision_id="rev-1")
    assert exc_info.value.code == "EMPTY_QUOTATION"

    # Negative / out-of-range block spans on SourceBlockSpan
    with pytest.raises(ValidationError):
        SourceBlockSpan(
            block_id="blk-bad",
            block_type=SourceBlockType.PARAGRAPH,
            start=-1,
            end=4,
            text="12345",
        )
    with pytest.raises(ValidationError):
        SourceBlockSpan(
            block_id="blk-bad",
            block_type=SourceBlockType.PARAGRAPH,
            start=5,
            end=5,
            text="x",
        )

    # Out-of-range block span passed via model_construct
    oob_block = SourceBlockSpan.model_construct(
        block_id="blk-oob",
        block_type=SourceBlockType.PARAGRAPH,
        heading_path=[],
        start=0,
        end=len(source_text) + 5,
        text="x" * (len(source_text) + 5),
    )
    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_evidence_span(
            source_text,
            [oob_block],
            ModelEvidenceRef(block_id="blk-oob", quotation="xxx"),
            source_revision_id="rev-1",
        )
    assert exc_info.value.code == "OUT_OF_RANGE_BLOCK_SPAN"


# ---------------------------------------------------------------------------
# P01.S1.T3: ProcessingManifest immutability & fingerprint sensitivity
# ---------------------------------------------------------------------------


def test_processing_manifest_is_immutable_and_deterministic() -> None:
    m1 = _sample_manifest()
    m2 = _sample_manifest(
        prompt_versions={"verify": "v1", "structure": "v1"},
        model_versions={
            "EMBEDDING_MODEL": "nvidia/nemotron-3.5-embed-1b",
            "STRUCTURE_MODEL": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        },
    )

    assert m1.manifest_fingerprint == m2.manifest_fingerprint
    assert len(m1.manifest_fingerprint) == 64

    # Frozen immutability
    with pytest.raises(ValidationError):
        m1.parser_version = "parser-2.0.0"  # type: ignore[misc]

    # Round-trip preserves exact equality and verifies fingerprint
    round_tripped = ProcessingManifest.model_validate_json(m1.model_dump_json())
    assert round_tripped == m1


@pytest.mark.parametrize(
    ("field_name", "new_value"),
    [
        ("schema_version", "1.0.1"),
        ("parser_version", "parser-1.0.1"),
        ("tokenizer_version", "tiktoken-o200k-1.0.0"),
        ("chunker_version", "chunker-1.1.0"),
        ("prompt_versions", {"structure": "v2", "verify": "v1"}),
        (
            "model_versions",
            {
                "STRUCTURE_MODEL": "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "EMBEDDING_MODEL": "nvidia/nemotron-3.5-embed-2b",
            },
        ),
        ("embedding_dimension", 1024),
        ("source_revision_id", "rev-002"),
        ("source_sha256", compute_source_sha256("Different source")),
        ("config_checksum", compute_config_checksum({"chunk_target": 450, "hard_max": 600})),
    ],
)
def test_processing_manifest_fingerprint_changes_on_any_artifact_field(
    field_name: str,
    new_value: object,
) -> None:
    baseline = _sample_manifest()
    mutated = _sample_manifest(**{field_name: new_value})
    assert mutated.manifest_fingerprint != baseline.manifest_fingerprint


def test_processing_manifest_rejects_forged_fingerprint_and_exact_hash_preserves_details() -> None:
    baseline = _sample_manifest()
    with pytest.raises(ValidationError):
        _sample_manifest(manifest_fingerprint="0" * 64)

    with pytest.raises(ValidationError):
        _sample_manifest(manifest_fingerprint="not-a-sha256")

    with pytest.raises(ValidationError):
        ProcessingManifest.model_validate(
            {**baseline.model_dump(), "parser_version": "tampered"}
        )

    assert compute_source_sha256("Cafe") != compute_source_sha256("Café")
    assert compute_source_sha256("  a") != compute_source_sha256("a")
    assert compute_source_sha256("Foo") != compute_source_sha256("foo")
