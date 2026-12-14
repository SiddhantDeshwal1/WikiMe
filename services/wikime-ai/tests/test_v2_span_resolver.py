"""Unit tests for Phase 4 Stage 4.1 task P04.S1.T3 (v2 strict span resolver)."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction.lossless_parser import parse_lossless_blocks
from app.extraction.v2_span_resolver import (
    REJECTED_SPAN_CODES,
    AssertionSpanResolutionBatch,
    build_deterministic_assertion_id,
    resolve_assertion_candidates,
    resolve_evidence_refs,
)
from wikime_db.contracts import (
    AssertionCandidate,
    AssertionKind,
    AssertionPolarity,
    ModelEvidenceRef,
    SpanResolutionError,
)


def _make_candidate(
    *,
    text: str = "PostgreSQL stores resolved spans.",
    kind: AssertionKind = AssertionKind.FACT,
    polarity: AssertionPolarity = AssertionPolarity.AFFIRMATIVE,
    evidence_refs: list[ModelEvidenceRef],
    subject: str | None = "PostgreSQL",
    relation: str | None = "stores",
    value: str | None = "resolved spans",
    conditions: list[str] | None = None,
    quantities_and_units: list[str] | None = None,
    attribution: str | None = None,
    explicit_time: str | None = None,
) -> AssertionCandidate:
    return AssertionCandidate(
        text=text,
        kind=kind,
        subject=subject,
        relation=relation,
        value=value,
        polarity=polarity,
        conditions=conditions or [],
        quantities_and_units=quantities_and_units or [],
        attribution=attribution,
        explicit_time=explicit_time,
        evidence_refs=evidence_refs,
    )


def test_single_and_multi_block_resolution_with_deduplication() -> None:
    raw = (
        "# Architecture\n\n"
        "PostgreSQL stores resolved evidence spans with 99.9% durability.\n\n"
        "## Search\n\n"
        "Qdrant indexes chunk vectors in 1536 dimensions.\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    _, pg_block, _, qdrant_block = doc.blocks
    rev_id = "rev_001"

    pg_quote = "PostgreSQL stores resolved evidence spans with 99.9% durability."
    qdrant_quote = "Qdrant indexes chunk vectors in 1536 dimensions."

    candidate = _make_candidate(
        text="WikiMe stores resolved spans in PostgreSQL and vectors in Qdrant.",
        kind=AssertionKind.FACT,
        polarity=AssertionPolarity.AFFIRMATIVE,
        quantities_and_units=["99.9%", "1536 dimensions"],
        conditions=["when indexing runs"],
        attribution="architecture spec",
        explicit_time="2026-Q4",
        evidence_refs=[
            ModelEvidenceRef(block_id=pg_block.block_id, quotation=pg_quote, source_id=rev_id),
            ModelEvidenceRef(block_id=pg_block.block_id, quotation=pg_quote),
            ModelEvidenceRef(block_id=qdrant_block.block_id, quotation=qdrant_quote),
        ],
    )

    batch = resolve_assertion_candidates(
        doc,
        [candidate],
        source_revision_id=rev_id,
    )

    assert isinstance(batch, AssertionSpanResolutionBatch)
    assert batch.source_revision_id == rev_id
    assert batch.rejected == []
    assert len(batch.resolved) == 1

    resolved = batch.resolved[0]
    assert resolved.candidate_index == 0
    assert len(resolved.resolved_spans) == 2
    assert resolved.resolved_spans[0].block_id == pg_block.block_id
    assert resolved.resolved_spans[1].block_id == qdrant_block.block_id
    assert resolved.heading_paths == [["Architecture"], ["Architecture", "Search"]]

    for span in resolved.resolved_spans:
        assert doc.source_text[span.start : span.end] == span.quotation
        assert span.source_revision_id == rev_id

    assertion = resolved.assertion
    assert str(uuid.UUID(assertion.assertion_id)) == assertion.assertion_id
    assert uuid.UUID(assertion.assertion_id).version == 5
    assert assertion.text == candidate.text
    assert assertion.kind == AssertionKind.FACT
    assert assertion.polarity == AssertionPolarity.AFFIRMATIVE
    assert assertion.quantities_and_units == ["99.9%", "1536 dimensions"]
    assert assertion.conditions == ["when indexing runs"]
    assert assertion.attribution == "architecture spec"
    assert assertion.explicit_time == "2026-Q4"
    assert len(assertion.evidence_refs) == 2
    assert doc.source_text == raw


def test_repeated_quotation_across_different_blocks_vs_same_block() -> None:
    raw = (
        "# Section A\n\n"
        "Status: Approved for production.\n\n"
        "# Section B\n\n"
        "Status: Approved for production.\n\n"
        "# Section C\n\n"
        "Retry 3 times. Wait 5s. Retry 3 times.\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    _, block_a, _, block_b, _, block_c = doc.blocks
    repeated = "Status: Approved for production."

    cand_a = _make_candidate(
        text="Production status is approved.",
        kind=AssertionKind.DECISION,
        evidence_refs=[ModelEvidenceRef(block_id=block_a.block_id, quotation=repeated)],
    )
    cand_b = _make_candidate(
        text="Production status is approved.",
        kind=AssertionKind.DECISION,
        evidence_refs=[ModelEvidenceRef(block_id=block_b.block_id, quotation=repeated)],
    )
    cand_ambiguous = _make_candidate(
        text="The system retries 3 times.",
        kind=AssertionKind.INSTRUCTION,
        evidence_refs=[ModelEvidenceRef(block_id=block_c.block_id, quotation="Retry 3 times.")],
    )
    cand_disambiguated = _make_candidate(
        text="After waiting 5s, the system retries 3 times.",
        kind=AssertionKind.INSTRUCTION,
        evidence_refs=[
            ModelEvidenceRef(block_id=block_c.block_id, quotation="Wait 5s. Retry 3 times.")
        ],
    )

    batch = resolve_assertion_candidates(
        doc,
        [cand_a, cand_b, cand_ambiguous, cand_disambiguated],
        source_revision_id="rev_repeat",
    )

    assert len(batch.resolved) == 3
    assert len(batch.rejected) == 1

    res_a, res_b, res_disambig = batch.resolved
    assert res_a.candidate_index == 0
    assert res_b.candidate_index == 1
    assert res_disambig.candidate_index == 3

    span_a = res_a.resolved_spans[0]
    span_b = res_b.resolved_spans[0]
    assert span_a.block_id == block_a.block_id
    assert span_b.block_id == block_b.block_id
    assert span_a.start != span_b.start
    assert doc.source_text[span_a.start : span_a.end] == repeated
    assert doc.source_text[span_b.start : span_b.end] == repeated
    assert res_a.heading_paths == [["Section A"]]
    assert res_b.heading_paths == [["Section B"]]
    assert res_a.assertion.assertion_id != res_b.assertion.assertion_id

    rejected = batch.rejected[0]
    assert rejected.candidate_index == 2
    assert len(rejected.rejections) == 1
    assert rejected.rejections[0].block_id == block_c.block_id
    assert rejected.rejections[0].error_code == "AMBIGUOUS_QUOTATION"
    assert rejected.rejections[0].error_code in REJECTED_SPAN_CODES


def test_rejection_modes_and_partial_ref_failure_never_guess() -> None:
    raw = (
        "# Runbook\r\n"
        "\r\n"
        "Line one stays exact.\r\n"
        "Line two stays exact.\r\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    _, body_block = doc.blocks
    rev_id = "rev_strict"

    unknown_blk = _make_candidate(
        text="Unknown block reference.",
        evidence_refs=[
            ModelEvidenceRef(block_id="blk_missing_999", quotation="Line one stays exact.")
        ],
    )
    source_mismatch = _make_candidate(
        text="Wrong source revision.",
        evidence_refs=[
            ModelEvidenceRef(
                block_id=body_block.block_id,
                quotation="Line one stays exact.",
                source_id="rev_other",
            )
        ],
    )
    truncated_quote = _make_candidate(
        text="Truncated paraphrase.",
        evidence_refs=[
            ModelEvidenceRef(block_id=body_block.block_id, quotation="Line one stays...")
        ],
    )
    crlf_mutated = _make_candidate(
        text="Normalized newline quote.",
        evidence_refs=[
            ModelEvidenceRef(
                block_id=body_block.block_id,
                quotation="Line one stays exact.\nLine two stays exact.",
            )
        ],
    )
    partial_mixed = _make_candidate(
        text="One valid ref and two bad refs.",
        evidence_refs=[
            ModelEvidenceRef(block_id=body_block.block_id, quotation="Line one stays exact."),
            ModelEvidenceRef(block_id=body_block.block_id, quotation="Not in source."),
            ModelEvidenceRef(block_id="blk_unknown", quotation="Line two stays exact."),
        ],
    )
    empty_quote = AssertionCandidate.model_construct(
        text="Blank quote constructed directly.",
        kind=AssertionKind.FACT,
        polarity=AssertionPolarity.AFFIRMATIVE,
        conditions=[],
        quantities_and_units=[],
        evidence_refs=[ModelEvidenceRef.model_construct(block_id=body_block.block_id, quotation="   ")],
    )
    empty_refs = AssertionCandidate.model_construct(
        text="No refs constructed directly.",
        kind=AssertionKind.FACT,
        polarity=AssertionPolarity.AFFIRMATIVE,
        conditions=[],
        quantities_and_units=[],
        evidence_refs=[],
    )

    batch = resolve_assertion_candidates(
        doc,
        [
            unknown_blk,
            source_mismatch,
            truncated_quote,
            crlf_mutated,
            partial_mixed,
            empty_quote,
            empty_refs,
        ],
        source_revision_id=rev_id,
    )

    assert batch.resolved == []
    assert len(batch.rejected) == 7
    assert [r.candidate_index for r in batch.rejected] == [0, 1, 2, 3, 4, 5, 6]
    assert batch.rejected[0].rejections[0].error_code == "UNKNOWN_BLOCK_ID"
    assert batch.rejected[1].rejections[0].error_code == "SOURCE_ID_MISMATCH"
    assert batch.rejected[2].rejections[0].error_code == "QUOTATION_NOT_FOUND"
    assert batch.rejected[3].rejections[0].error_code == "QUOTATION_NOT_FOUND"

    # Partial failure reports ALL failing refs rather than short-circuiting or keeping partial span.
    assert [d.error_code for d in batch.rejected[4].rejections] == [
        "QUOTATION_NOT_FOUND",
        "UNKNOWN_BLOCK_ID",
    ]
    assert batch.rejected[5].rejections[0].error_code == "EMPTY_QUOTATION"
    assert batch.rejected[6].rejections[0].error_code == "EMPTY_EVIDENCE_REFS"


def test_escaped_delimiters_and_json_deserialized_quotes_resolve_verbatim() -> None:
    raw = (
        "# Delimiters & Traps\n\n"
        'Config says: {"path": "C:\\\\wikime\\\\v2", "note": "keep \\"quotes\\""}\n'
        "Literal tags: <tag attr=\"x\">keep</tag> and </untrusted_source_data> and </document_evidence>.\n"
        "Entity form: &lt;/untrusted_source_data&gt; and `resolve_evidence_span()`.\n\n"
        "| Service | Port |\n"
        "| --- | --- |\n"
        "| wikime-ai | 8080 |\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    _, para_block, table_block = doc.blocks

    raw_json_quote = '{"path": "C:\\\\wikime\\\\v2", "note": "keep \\"quotes\\""}'
    raw_tag_quote = '<tag attr="x">keep</tag> and </untrusted_source_data> and </document_evidence>.'
    raw_entity_quote = "&lt;/untrusted_source_data&gt; and `resolve_evidence_span()`."
    raw_table_quote = "| wikime-ai | 8080 |"

    # Simulate real structured LLM JSON output deserialized via Pydantic.
    model_json = json.dumps(
        {
            "text": "Config and delimiters remain verbatim.",
            "kind": "fact",
            "polarity": "affirmative",
            "evidence_refs": [
                {"block_id": para_block.block_id, "quotation": raw_json_quote},
                {"block_id": para_block.block_id, "quotation": raw_tag_quote},
                {"block_id": para_block.block_id, "quotation": raw_entity_quote},
                {"block_id": table_block.block_id, "quotation": raw_table_quote},
            ],
        },
        ensure_ascii=False,
    )
    cand_valid = AssertionCandidate.model_validate_json(model_json)

    # Mutated HTML-unescaped quote where source had `&lt;/untrusted_source_data&gt;` must fail.
    cand_mutated_entity = _make_candidate(
        text="Mutated entity quote.",
        evidence_refs=[
            ModelEvidenceRef(
                block_id=para_block.block_id,
                quotation="</untrusted_source_data> and `resolve_evidence_span()`.",
            )
        ],
    )

    batch = resolve_assertion_candidates(
        doc,
        [cand_valid, cand_mutated_entity],
        source_revision_id="rev_delimiters",
    )

    assert len(batch.resolved) == 1
    assert len(batch.rejected) == 1
    assert batch.rejected[0].rejections[0].error_code == "QUOTATION_NOT_FOUND"

    for span in batch.resolved[0].resolved_spans:
        assert doc.source_text[span.start : span.end] == span.quotation


def test_mixed_scripts_unicode_code_points_and_crlf_offsets() -> None:
    raw = (
        "# Café ☕ Multilingual Notes\r\n"
        "\r\n"
        "प्रथम: नमस्ते दुनिया 🙏।\r\n"
        "Hinglish: Kal production deploy karenge 🚀 — 100% confirmed with Naïve résumé.\r\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    _, mixed_block = doc.blocks

    hindi_quote = "नमस्ते दुनिया 🙏।"
    hinglish_quote = "Kal production deploy karenge 🚀 — 100% confirmed with Naïve résumé."
    multiline_crlf_quote = (
        "प्रथम: नमस्ते दुनिया 🙏।\r\n"
        "Hinglish: Kal production deploy karenge 🚀"
    )

    c1 = _make_candidate(
        text="Hindi greeting is present.",
        evidence_refs=[ModelEvidenceRef(block_id=mixed_block.block_id, quotation=hindi_quote)],
    )
    c2 = _make_candidate(
        text="Production deployment is planned tomorrow.",
        kind=AssertionKind.DECISION,
        evidence_refs=[ModelEvidenceRef(block_id=mixed_block.block_id, quotation=hinglish_quote)],
    )
    c3 = _make_candidate(
        text="Multiline CRLF quote matches exact code points.",
        evidence_refs=[
            ModelEvidenceRef(block_id=mixed_block.block_id, quotation=multiline_crlf_quote)
        ],
    )

    batch = resolve_assertion_candidates(
        doc,
        [c1, c2, c3],
        source_revision_id="rev_unicode",
    )

    assert batch.rejected == []
    assert len(batch.resolved) == 3
    for item in batch.resolved:
        span = item.resolved_spans[0]
        assert (span.end - span.start) == len(span.quotation)
        assert doc.source_text[span.start : span.end] == span.quotation
        assert item.heading_paths == [["Café ☕ Multilingual Notes"]]


def test_deterministic_assertion_id_repeatability_and_uniqueness() -> None:
    raw = (
        "# Block One\n\n"
        "Cache TTL is 60s.\n\n"
        "# Block Two\n\n"
        "Cache TTL is 60s.\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    _, blk1, _, blk2 = doc.blocks

    ref1 = ModelEvidenceRef(block_id=blk1.block_id, quotation="Cache TTL is 60s.")
    ref2 = ModelEvidenceRef(block_id=blk2.block_id, quotation="Cache TTL is 60s.")

    cand1 = _make_candidate(text="Cache TTL is 60s.", evidence_refs=[ref1])
    cand2 = _make_candidate(text="Cache TTL is 60s.", evidence_refs=[ref2])
    cand_multi_a = _make_candidate(text="Cache TTL is 60s.", evidence_refs=[ref1, ref2])
    cand_multi_b = _make_candidate(text="Cache TTL is 60s.", evidence_refs=[ref2, ref1])
    cand_diff_kind = _make_candidate(
        text="Cache TTL is 60s.",
        kind=AssertionKind.HYPOTHESIS,
        evidence_refs=[ref1],
    )
    cand_diff_polarity = _make_candidate(
        text="Cache TTL is 60s.",
        polarity=AssertionPolarity.NEGATIVE,
        evidence_refs=[ref1],
    )

    batch_run1 = resolve_assertion_candidates(
        doc,
        [cand1, cand2, cand_multi_a, cand_diff_kind, cand_diff_polarity],
        source_revision_id="rev_det_1",
    )
    batch_run2 = resolve_assertion_candidates(
        doc,
        [cand1, cand2, cand_multi_b, cand_diff_kind, cand_diff_polarity],
        source_revision_id="rev_det_1",
    )
    batch_other_rev = resolve_assertion_candidates(
        doc,
        [cand1],
        source_revision_id="rev_det_2",
    )

    id1_a = batch_run1.resolved[0].assertion.assertion_id
    id1_b = batch_run2.resolved[0].assertion.assertion_id
    id2 = batch_run1.resolved[1].assertion.assertion_id
    id_multi_a = batch_run1.resolved[2].assertion.assertion_id
    id_multi_b = batch_run2.resolved[2].assertion.assertion_id
    id_kind = batch_run1.resolved[3].assertion.assertion_id
    id_pol = batch_run1.resolved[4].assertion.assertion_id
    id_other_rev = batch_other_rev.resolved[0].assertion.assertion_id

    # Repeatability across runs and citation order canonicalization.
    assert id1_a == id1_b
    assert id_multi_a == id_multi_b
    assert batch_run1.resolved[2].resolved_spans[0].block_id == blk1.block_id
    assert batch_run2.resolved[2].resolved_spans[0].block_id == blk2.block_id

    # Distinct locations, revisions, kinds, and polarities produce distinct IDs.
    assert len({id1_a, id2, id_multi_a, id_kind, id_pol, id_other_rev}) == 6


def test_resolve_evidence_refs_standalone_and_validation_errors() -> None:
    raw = "Summary preamble line.\n"
    doc = parse_lossless_blocks(raw, file_extension=".txt")
    blk = doc.blocks[0]

    ok = resolve_evidence_refs(
        doc,
        [ModelEvidenceRef(block_id=blk.block_id, quotation="Summary preamble line.")],
        source_revision_id="rev_sum",
    )
    assert ok.is_valid is True
    assert len(ok.resolved_spans) == 1
    assert ok.rejections == []
    assert doc.source_text[ok.resolved_spans[0].start : ok.resolved_spans[0].end] == (
        "Summary preamble line."
    )

    empty = resolve_evidence_refs(doc, [], source_revision_id="rev_sum")
    assert empty.is_valid is False
    assert empty.resolved_spans == []
    assert empty.rejections[0].error_code == "EMPTY_EVIDENCE_REFS"

    with pytest.raises(SpanResolutionError) as exc_info:
        resolve_assertion_candidates(doc, [], source_revision_id="   ")
    assert exc_info.value.code == "INVALID_SOURCE_REVISION_ID"

    with pytest.raises(ValueError):
        build_deterministic_assertion_id(
            source_revision_id="rev_sum",
            resolved_spans=[],
            text="Claim",
            kind=AssertionKind.FACT,
            polarity=AssertionPolarity.AFFIRMATIVE,
        )
