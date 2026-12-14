"""Unit tests for Phase 4 Stage 4.2 task P04.S2.T3 (faithful summary & presentation audit)."""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction.lossless_parser import LosslessParsedDocument, parse_lossless_blocks
from app.extraction.v2_prompts import (
    ASSERTION_VERIFIER_SYSTEM_PROMPT,
    FAITHFUL_SUMMARY_SYSTEM_PROMPT,
)
from app.extraction.v2_span_resolver import resolve_evidence_refs
from app.extraction.v2_summary import (
    FaithfulSummaryExtraction,
    PresentationSummaryAudit,
    SummaryStatementCandidate,
    V2FaithfulSummaryResult,
    V2FaithfulSummarySynthesizer,
    VerifiedSummaryStatement,
)
from wikime_db.contracts import (
    Assertion,
    AssertionKind,
    AssertionPolarity,
    AssertionVerification,
    ModelEvidenceRef,
    ResolvedEvidenceSpan,
    VerificationVerdict,
)


class _RecordingChatModel:
    """Fake ChatModel recording all generate_structured calls and returning canned responses."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[Any],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> Any:
        call = {
            "messages": list(messages),
            "response_model": response_model,
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "json_schema_name": json_schema_name,
        }
        self.calls.append(call)
        return self._handler(call)

    def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> AsyncIterator[str]:
        raise NotImplementedError


def _decode_user_envelope(user_content: str) -> dict[str, Any]:
    assert user_content.startswith("<untrusted_source_data>\n")
    assert user_content.endswith("\n</untrusted_source_data>")
    inner = user_content.removeprefix("<untrusted_source_data>\n").removesuffix(
        "\n</untrusted_source_data>"
    )
    return json.loads(inner)


def _make_assertion_and_spans(
    document: LosslessParsedDocument,
    *,
    assertion_id: str,
    text: str,
    block_id: str,
    quotation: str,
    source_revision_id: str,
    kind: AssertionKind = AssertionKind.FACT,
    polarity: AssertionPolarity = AssertionPolarity.AFFIRMATIVE,
) -> tuple[Assertion, list[ResolvedEvidenceSpan]]:
    res = resolve_evidence_refs(
        document,
        [ModelEvidenceRef(block_id=block_id, quotation=quotation)],
        source_revision_id=source_revision_id,
    )
    assert res.is_valid
    assertion = Assertion(
        assertion_id=assertion_id,
        text=text,
        kind=kind,
        polarity=polarity,
        evidence_refs=res.resolved_spans,
    )
    return assertion, res.resolved_spans


def _build_sample_doc() -> tuple[LosslessParsedDocument, str, str]:
    source = (
        "# API Incident Report\n\n"
        "The gateway timeout is 500 ms under normal load.\n\n"
        "Ticket INV-1042 tracks the retry policy.\n\n"
        "Legacy v1 webhooks are disabled in production.\n"
    )
    doc = parse_lossless_blocks(
        source,
        document_title="API Incident Report",
        file_extension=".md",
    )
    return doc, "rev_api_01", "b" * 64


@pytest.mark.asyncio
async def test_zero_supported_assertions_emits_zero_llm_calls_and_empty_summary() -> None:
    def _fail_handler(_call: dict[str, Any]) -> Any:
        raise AssertionError("LLM must not be invoked when zero supported assertions remain")

    model = _RecordingChatModel(_fail_handler)
    synthesizer = V2FaithfulSummarySynthesizer(
        chat_model=model,
        structure_model="nvidia/structure-v2",
        verify_model="nvidia/verify-v2",
    )
    doc, rev_id, fp = _build_sample_doc()
    a1, spans1 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_1",
        text="The gateway timeout is 500 ms under normal load.",
        block_id=doc.blocks[1].block_id,
        quotation="The gateway timeout is 500 ms under normal load.",
        source_revision_id=rev_id,
    )

    # Case 1: Empty supported_assertions
    res_empty = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[],
        resolved_spans_by_assertion_id={},
    )
    assert res_empty.faithful_summary == ""
    assert res_empty.verified_statements == []
    assert res_empty.rejected_statements == []
    assert res_empty.canonical_summary_is_evidence is False

    # Case 2: All assertions excluded via excluded_assertion_ids
    res_excluded = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a1],
        resolved_spans_by_assertion_id={"ast_1": spans1},
        excluded_assertion_ids=["ast_1"],
    )
    assert res_excluded.faithful_summary == ""
    assert res_excluded.verified_statements == []
    assert res_excluded.canonical_summary_is_evidence is False

    # Case 3: Assertions lack valid resolved_spans_by_assertion_id entries
    res_no_spans = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a1],
        resolved_spans_by_assertion_id={},
    )
    assert res_no_spans.faithful_summary == ""
    assert res_no_spans.canonical_summary_is_evidence is False

    # Case 4: Empty document blocks
    empty_doc = parse_lossless_blocks("   \n ", document_title="Blank")
    res_blank = await synthesizer.generate_faithful_summary(
        empty_doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a1],
        resolved_spans_by_assertion_id={"ast_1": spans1},
    )
    assert res_blank.faithful_summary == ""
    assert model.calls == []


@pytest.mark.asyncio
async def test_deterministic_mode_without_chat_model() -> None:
    synthesizer = V2FaithfulSummarySynthesizer(chat_model=None)
    doc, rev_id, fp = _build_sample_doc()

    a1, spans1 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_1",
        text="The gateway timeout is 500 ms under normal load.",
        block_id=doc.blocks[1].block_id,
        quotation="The gateway timeout is 500 ms under normal load.",
        source_revision_id=rev_id,
    )
    a2, spans2 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_2",
        text="Ticket INV-1042 tracks the retry policy.",
        block_id=doc.blocks[2].block_id,
        quotation="Ticket INV-1042 tracks the retry policy.",
        source_revision_id=rev_id,
    )

    result = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a1, a2],
        resolved_spans_by_assertion_id={"ast_1": spans1, "ast_2": spans2},
        excluded_assertion_ids=["ast_2"],
    )

    assert isinstance(result, V2FaithfulSummaryResult)
    assert result.canonical_summary_is_evidence is False
    assert result.title == "API Incident Report"
    assert result.faithful_summary == "The gateway timeout is 500 ms under normal load."
    assert len(result.verified_statements) == 1
    assert result.verified_statements[0].supporting_assertion_ids == ["ast_1"]
    assert result.rejected_statements == []


@pytest.mark.asyncio
async def test_happy_path_verified_summary_and_prompt_isolation() -> None:
    doc, rev_id, fp = _build_sample_doc()
    a1, spans1 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_1",
        text="The gateway timeout is 500 ms under normal load.",
        block_id=doc.blocks[1].block_id,
        quotation="The gateway timeout is 500 ms under normal load.",
        source_revision_id=rev_id,
    )
    a2, spans2 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_2",
        text="Ticket INV-1042 tracks the retry policy.",
        block_id=doc.blocks[2].block_id,
        quotation="Ticket INV-1042 tracks the retry policy.",
        source_revision_id=rev_id,
    )
    a3_neg, spans3 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_3",
        text="Legacy v1 webhooks are disabled in production.",
        block_id=doc.blocks[3].block_id,
        quotation="Legacy v1 webhooks are disabled in production.",
        source_revision_id=rev_id,
        polarity=AssertionPolarity.NEGATIVE,
    )

    def _handler(call: dict[str, Any]) -> Any:
        if call["response_model"] is FaithfulSummaryExtraction:
            return FaithfulSummaryExtraction(
                title="API Incident Report",
                statements=[
                    SummaryStatementCandidate(
                        text="Gateway timeout is 500 ms under normal load.",
                        supporting_assertion_ids=["ast_1"],
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=doc.blocks[1].block_id,
                                quotation="The gateway timeout is 500 ms under normal load.",
                            )
                        ],
                    ),
                    SummaryStatementCandidate(
                        text="Legacy v1 webhooks are disabled in production.",
                        supporting_assertion_ids=["ast_3"],
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=doc.blocks[3].block_id,
                                quotation="Legacy v1 webhooks are disabled in production.",
                            )
                        ],
                    ),
                ],
            )
        raise AssertionError(f"Unexpected response_model: {call['response_model']}")

    model = _RecordingChatModel(_handler)
    synthesizer = V2FaithfulSummarySynthesizer(
        chat_model=model,
        structure_model="nvidia/nemotron-structure",
        max_tokens=768,
    )
    result = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a1, a2, a3_neg],
        resolved_spans_by_assertion_id={"ast_1": spans1, "ast_2": spans2, "ast_3": spans3},
        excluded_assertion_ids=["ast_2"],
    )

    assert len(model.calls) == 1
    struct_call = model.calls[0]
    assert struct_call["model"] == "nvidia/nemotron-structure"
    assert struct_call["temperature"] == 0.0
    assert struct_call["max_tokens"] == 768
    assert struct_call["json_schema_name"] == "faithful_summary_extraction"
    assert struct_call["messages"][0] == {
        "role": "system",
        "content": FAITHFUL_SUMMARY_SYSTEM_PROMPT,
    }
    env = _decode_user_envelope(struct_call["messages"][1]["content"])
    assert [a["assertion_id"] for a in env["supported_assertions"]] == ["ast_1", "ast_3"]
    # Excluded assertion's exclusive block must not be fed into the prompt.
    assert [b["block_id"] for b in env["evidence_blocks"]] == [
        doc.blocks[1].block_id,
        doc.blocks[3].block_id,
    ]

    assert result.canonical_summary_is_evidence is False
    assert result.rejected_statements == []
    assert len(result.verified_statements) == 2
    assert result.faithful_summary == (
        "Gateway timeout is 500 ms under normal load. "
        "Legacy v1 webhooks are disabled in production."
    )


@pytest.mark.asyncio
async def test_hallucinated_claims_altered_identifiers_units_and_excluded_ids_are_stripped() -> None:
    doc, rev_id, fp = _build_sample_doc()
    a1, spans1 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_1",
        text="The gateway timeout is 500 ms under normal load.",
        block_id=doc.blocks[1].block_id,
        quotation="The gateway timeout is 500 ms under normal load.",
        source_revision_id=rev_id,
    )
    a2, spans2 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_2",
        text="Ticket INV-1042 tracks the retry policy.",
        block_id=doc.blocks[2].block_id,
        quotation="Ticket INV-1042 tracks the retry policy.",
        source_revision_id=rev_id,
    )
    a3, spans3 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_3",
        text="Legacy v1 webhooks are disabled in production.",
        block_id=doc.blocks[3].block_id,
        quotation="Legacy v1 webhooks are disabled in production.",
        source_revision_id=rev_id,
        polarity=AssertionPolarity.NEGATIVE,
    )

    def _handler(_call: dict[str, Any]) -> Any:
        return FaithfulSummaryExtraction(
            title="API Incident Report",
            statements=[
                # 0: Valid supported statement
                SummaryStatementCandidate(
                    text="The gateway timeout is 500 ms under normal load.",
                    supporting_assertion_ids=["ast_1"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[1].block_id,
                            quotation="The gateway timeout is 500 ms under normal load.",
                        )
                    ],
                ),
                # 1: Altered identifier INV-9999
                SummaryStatementCandidate(
                    text="Ticket INV-9999 tracks the retry policy.",
                    supporting_assertion_ids=["ast_2"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[2].block_id,
                            quotation="Ticket INV-1042 tracks the retry policy.",
                        )
                    ],
                ),
                # 2: Altered unit 500 ms -> 500 s
                SummaryStatementCandidate(
                    text="The gateway timeout is 500 s under normal load.",
                    supporting_assertion_ids=["ast_1"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[1].block_id,
                            quotation="The gateway timeout is 500 ms under normal load.",
                        )
                    ],
                ),
                # 3: Cites excluded/unsupported assertion ID
                SummaryStatementCandidate(
                    text="Legacy v1 webhooks are disabled in production.",
                    supporting_assertion_ids=["ast_excluded"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[3].block_id,
                            quotation="Legacy v1 webhooks are disabled in production.",
                        )
                    ],
                ),
                # 4: Hallucinated quotation not in document
                SummaryStatementCandidate(
                    text="All clusters auto-scaled to 12 nodes.",
                    supporting_assertion_ids=["ast_1"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[1].block_id,
                            quotation="All clusters auto-scaled to 12 nodes.",
                        )
                    ],
                ),
                # 5: Dropped negation (disabled -> enabled)
                SummaryStatementCandidate(
                    text="Legacy v1 webhooks are enabled in production.",
                    supporting_assertion_ids=["ast_3"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[3].block_id,
                            quotation="Legacy v1 webhooks are disabled in production.",
                        )
                    ],
                ),
            ],
        )

    model = _RecordingChatModel(_handler)
    synthesizer = V2FaithfulSummarySynthesizer(chat_model=model)
    result = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a1, a2, a3],
        resolved_spans_by_assertion_id={"ast_1": spans1, "ast_2": spans2, "ast_3": spans3},
        excluded_assertion_ids=["ast_excluded"],
    )

    assert len(result.verified_statements) == 1
    assert result.verified_statements[0].statement_index == 0
    assert result.faithful_summary == "The gateway timeout is 500 ms under normal load."
    assert result.canonical_summary_is_evidence is False

    assert len(result.rejected_statements) == 5
    rejected_by_idx = {stmt.statement_index: stmt for stmt in result.rejected_statements}
    assert "UNSUPPORTED_IDENTIFIER" in rejected_by_idx[1].issue_codes
    assert "NUMBER_OR_UNIT_MISMATCH" in rejected_by_idx[2].issue_codes
    assert "UNKNOWN_OR_UNSUPPORTED_ASSERTION_ID" in rejected_by_idx[3].issue_codes
    assert "QUOTATION_NOT_FOUND" in rejected_by_idx[4].issue_codes
    assert "POLARITY_MISMATCH" in rejected_by_idx[5].issue_codes


@pytest.mark.asyncio
async def test_verify_model_rejecting_subtle_distortion_strips_statement() -> None:
    doc, rev_id, fp = _build_sample_doc()
    a1, spans1 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_1",
        text="The gateway timeout is 500 ms under normal load.",
        block_id=doc.blocks[1].block_id,
        quotation="The gateway timeout is 500 ms under normal load.",
        source_revision_id=rev_id,
    )
    a2, spans2 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_2",
        text="Ticket INV-1042 tracks the retry policy.",
        block_id=doc.blocks[2].block_id,
        quotation="Ticket INV-1042 tracks the retry policy.",
        source_revision_id=rev_id,
    )

    def _handler(call: dict[str, Any]) -> Any:
        if call["response_model"] is FaithfulSummaryExtraction:
            return FaithfulSummaryExtraction(
                title="API Incident Report",
                statements=[
                    SummaryStatementCandidate(
                        text="The gateway timeout is 500 ms under normal load.",
                        supporting_assertion_ids=["ast_1"],
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=doc.blocks[1].block_id,
                                quotation="The gateway timeout is 500 ms under normal load.",
                            )
                        ],
                    ),
                    SummaryStatementCandidate(
                        # Passes deterministic token/span checks, but subtly distorts
                        # "tracks the retry policy" -> "resolved the retry policy".
                        text="Ticket INV-1042 resolved the retry policy.",
                        supporting_assertion_ids=["ast_2"],
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=doc.blocks[2].block_id,
                                quotation="Ticket INV-1042 tracks the retry policy.",
                            )
                        ],
                    ),
                ],
            )
        if call["response_model"] is AssertionVerification:
            env = _decode_user_envelope(call["messages"][1]["content"])
            cand = env["candidates"][0]
            aid = cand["assertion_id"]
            span_id = env["evidence_spans"][0]["span_id"]
            if "resolved" in cand["text"]:
                return AssertionVerification(
                    assertion_id=aid,
                    verdict=VerificationVerdict.CONTRADICTED,
                    supporting_evidence_ids=[],
                    issue_codes=["DISTORTED_ACTION_STATUS"],
                )
            return AssertionVerification(
                assertion_id=aid,
                verdict=VerificationVerdict.SUPPORTED,
                supporting_evidence_ids=[span_id],
                issue_codes=[],
            )
        raise AssertionError(f"Unexpected call: {call}")

    model = _RecordingChatModel(_handler)
    synthesizer = V2FaithfulSummarySynthesizer(
        chat_model=model,
        structure_model="nvidia/structure-v2",
        verify_model="nvidia/verify-v2",
    )
    result = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a1, a2],
        resolved_spans_by_assertion_id={"ast_1": spans1, "ast_2": spans2},
    )

    assert len(model.calls) == 3  # 1 structure + 2 verify
    verify_calls = [c for c in model.calls if c["response_model"] is AssertionVerification]
    assert all(c["model"] == "nvidia/verify-v2" for c in verify_calls)
    assert all(
        c["messages"][0]["content"] == ASSERTION_VERIFIER_SYSTEM_PROMPT
        for c in verify_calls
    )

    assert result.faithful_summary == "The gateway timeout is 500 ms under normal load."
    assert len(result.verified_statements) == 1
    assert len(result.rejected_statements) == 1
    rejected = result.rejected_statements[0]
    assert isinstance(rejected, VerifiedSummaryStatement)
    assert rejected.supported is False
    assert "VERIFY_CONTRADICTED" in rejected.issue_codes
    assert "DISTORTED_ACTION_STATUS" in rejected.issue_codes


def test_audit_user_presentation_summary_allows_reordering_and_flags_novel_claims() -> None:
    doc, rev_id, _ = _build_sample_doc()
    a1, spans1 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_1",
        text="The gateway timeout is 500 ms under normal load.",
        block_id=doc.blocks[1].block_id,
        quotation="The gateway timeout is 500 ms under normal load.",
        source_revision_id=rev_id,
    )
    a2, spans2 = _make_assertion_and_spans(
        doc,
        assertion_id="ast_2",
        text="Ticket INV-1042 tracks the retry policy.",
        block_id=doc.blocks[2].block_id,
        quotation="Ticket INV-1042 tracks the retry policy.",
        source_revision_id=rev_id,
    )
    assertions = [a1, a2]
    snapshot_before = [item.model_dump(mode="json") for item in assertions]
    spans_map = {"ast_1": spans1, "ast_2": spans2}

    synthesizer = V2FaithfulSummarySynthesizer()

    # 1. Reordered & bullet-formatted summary with equivalent unit phrasing -> no novel claims
    reordered = (
        "# API Incident Report\n"
        "- The retry policy is tracked by ticket INV-1042.\n"
        "- Under normal load, the gateway timeout is 500 milliseconds."
    )
    clean_audit = synthesizer.audit_user_presentation_summary(
        reordered,
        supported_assertions=assertions,
        resolved_spans_by_assertion_id=spans_map,
        document_title="API Incident Report",
    )
    assert isinstance(clean_audit, PresentationSummaryAudit)
    assert clean_audit.contains_novel_claims is False
    assert clean_audit.requires_correction_workflow is False
    assert clean_audit.can_update_presentation_only is True
    assert clean_audit.novel_unverified_segments == []
    assert len(clean_audit.matched_supported_statements) == 2

    # 2. User injects a novel claim with date + ticket ID -> flagged, assertions untouched
    edited_with_novel = (
        "- The gateway timeout is 500 ms under normal load.\n"
        "- Migration finished on 2026-12-20 with ticket MIG-42."
    )
    novel_audit = synthesizer.audit_user_presentation_summary(
        edited_with_novel,
        supported_assertions=assertions,
        resolved_spans_by_assertion_id=spans_map,
        document_title="API Incident Report",
    )
    assert novel_audit.contains_novel_claims is True
    assert novel_audit.requires_correction_workflow is True
    assert novel_audit.can_update_presentation_only is True
    assert novel_audit.matched_supported_statements == [
        "The gateway timeout is 500 ms under normal load."
    ]
    assert novel_audit.novel_unverified_segments == [
        "Migration finished on 2026-12-20 with ticket MIG-42."
    ]

    # 3. Novel prose/polarity/unit distortions are also caught without mutating assertions
    subtle_novel = (
        "The gateway timeout is not 500 ms under normal load. "
        "The gateway timeout is 500 s under normal load. "
        "Alice approved the emergency rollback."
    )
    subtle_audit = synthesizer.audit_user_presentation_summary(
        subtle_novel,
        supported_assertions=assertions,
        resolved_spans_by_assertion_id=spans_map,
    )
    assert subtle_audit.contains_novel_claims is True
    assert subtle_audit.requires_correction_workflow is True
    assert len(subtle_audit.novel_unverified_segments) == 3

    # Canonical assertions remain completely unmutated
    assert [item.model_dump(mode="json") for item in assertions] == snapshot_before


@pytest.mark.asyncio
async def test_proposal_hedging_preserved_while_coercion_and_all_rejected_yield_empty() -> None:
    source = (
        "# Migration Notes\n\n"
        "The team proposed migrating cache nodes to Redis 7.\n"
    )
    doc = parse_lossless_blocks(source, document_title="Migration Notes", file_extension=".md")
    rev_id = "rev_mig_01"
    fp = "c" * 64
    a_prop, spans_prop = _make_assertion_and_spans(
        doc,
        assertion_id="ast_prop",
        text="The team proposed migrating cache nodes to Redis 7.",
        block_id=doc.blocks[1].block_id,
        quotation="The team proposed migrating cache nodes to Redis 7.",
        source_revision_id=rev_id,
        kind=AssertionKind.HYPOTHESIS,
        polarity=AssertionPolarity.UNCERTAIN,
    )

    # 1. Hedged statement passes; coerced affirmative fact is rejected.
    def _mixed_handler(_call: dict[str, Any]) -> Any:
        return FaithfulSummaryExtraction(
            title="Migration Notes",
            statements=[
                SummaryStatementCandidate(
                    text="The team proposed migrating cache nodes to Redis 7.",
                    supporting_assertion_ids=["ast_prop"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[1].block_id,
                            quotation="The team proposed migrating cache nodes to Redis 7.",
                        )
                    ],
                ),
                SummaryStatementCandidate(
                    text="The team migrated cache nodes to Redis 7.",
                    supporting_assertion_ids=["ast_prop"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=doc.blocks[1].block_id,
                            quotation="The team proposed migrating cache nodes to Redis 7.",
                        )
                    ],
                ),
            ],
        )

    synth_mixed = V2FaithfulSummarySynthesizer(chat_model=_RecordingChatModel(_mixed_handler))
    res_mixed = await synth_mixed.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a_prop],
        resolved_spans_by_assertion_id={"ast_prop": spans_prop},
    )
    assert res_mixed.faithful_summary == "The team proposed migrating cache nodes to Redis 7."
    assert len(res_mixed.verified_statements) == 1
    assert len(res_mixed.rejected_statements) == 1
    assert "PROPOSAL_COERCED_TO_FACT_OR_DECISION" in res_mixed.rejected_statements[0].issue_codes

    # 2. When VERIFY_MODEL cites an unknown evidence ID, all statements reject -> ""
    def _bad_verifier_handler(call: dict[str, Any]) -> Any:
        if call["response_model"] is FaithfulSummaryExtraction:
            return FaithfulSummaryExtraction(
                title="Migration Notes",
                statements=[
                    SummaryStatementCandidate(
                        text="The team proposed migrating cache nodes to Redis 7.",
                        supporting_assertion_ids=["ast_prop"],
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=doc.blocks[1].block_id,
                                quotation="The team proposed migrating cache nodes to Redis 7.",
                            )
                        ],
                    )
                ],
            )
        env = _decode_user_envelope(call["messages"][1]["content"])
        return AssertionVerification(
            assertion_id=env["candidates"][0]["assertion_id"],
            verdict=VerificationVerdict.SUPPORTED,
            supporting_evidence_ids=["span_forged_999"],
            issue_codes=[],
        )

    synth_bad_verify = V2FaithfulSummarySynthesizer(
        chat_model=_RecordingChatModel(_bad_verifier_handler),
        verify_model="nvidia/verify-v2",
    )
    res_all_rejected = await synth_bad_verify.generate_faithful_summary(
        doc,
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        supported_assertions=[a_prop],
        resolved_spans_by_assertion_id={"ast_prop": spans_prop},
    )
    assert res_all_rejected.faithful_summary == ""
    assert res_all_rejected.verified_statements == []
    assert len(res_all_rejected.rejected_statements) == 1
    assert "VERIFIER_UNKNOWN_EVIDENCE_ID" in res_all_rejected.rejected_statements[0].issue_codes


def test_audit_user_presentation_summary_empty_cases() -> None:
    synthesizer = V2FaithfulSummarySynthesizer()

    empty_audit = synthesizer.audit_user_presentation_summary(
        "   ",
        supported_assertions=[],
        resolved_spans_by_assertion_id={},
    )
    assert empty_audit.contains_novel_claims is False
    assert empty_audit.requires_correction_workflow is False
    assert empty_audit.can_update_presentation_only is True

    no_evidence_audit = synthesizer.audit_user_presentation_summary(
        "Service uptime was 99.99%.",
        supported_assertions=[],
        resolved_spans_by_assertion_id={},
    )
    assert no_evidence_audit.contains_novel_claims is True
    assert no_evidence_audit.requires_correction_workflow is True
    assert no_evidence_audit.can_update_presentation_only is True
    assert no_evidence_audit.novel_unverified_segments == ["Service uptime was 99.99%."]

