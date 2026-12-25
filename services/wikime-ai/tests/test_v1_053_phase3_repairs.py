"""Unit tests for V1_053 Phase 3 RAG, Answerability, Verification & Model Routing repairs."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_AI_ROOT = Path(__file__).resolve().parents[1]
if str(_AI_ROOT) not in sys.path:
    sys.path.insert(0, str(_AI_ROOT))

from app.chunking.tokenizer import PinnedLosslessTokenizer
from app.rag.assistant_pipeline import (
    GENERAL_FALLBACK_PREFIX,
    PERSONAL_MISS_MESSAGE,
    AssistantRequest,
    KnowledgeAssistantPipeline,
)
from app.rag.evidence_assembler import (
    CorrectiveRoundBudget,
    EvidenceAssembler,
)
from app.rag.grounded_answerer import GroundedAnswerer
from app.rag.question_planner import ConditionalQueryPlanner, RequestedPart
from app.rag.source_retriever import (
    AuthoritativeSection,
    CandidateHit,
    RetrievalResult,
    SourceRetriever,
    extract_bounded_source_window,
)
from app.rag.verification_gate import VerificationGate


def _offline_tokenizer() -> PinnedLosslessTokenizer:
    return PinnedLosslessTokenizer(allow_cached_tiktoken=False)


def _make_section(
    section_id: str,
    text: str,
    *,
    heading: str = "Notes",
    item_id: str = "item-1",
    item_version_id: str = "ver-1",
    source_revision_id: str = "rev-1",
    line_start: int = 1,
    char_start: int = 0,
    matched_part_ids: tuple[str, ...] = ("P1",),
    unreadable_pages: tuple[int, ...] = (),
    is_partial_source: bool = False,
) -> AuthoritativeSection:
    tok = _offline_tokenizer()
    return AuthoritativeSection(
        section_id=section_id,
        item_id=item_id,
        item_version_id=item_version_id,
        source_revision_id=source_revision_id,
        heading_display=heading,
        exact_text=text,
        line_start=line_start,
        line_end=line_start + max(0, text.rstrip("\n").count("\n")),
        char_start=char_start,
        char_end=char_start + len(text),
        document_title="Doc",
        unreadable_pages=unreadable_pages,
        is_partial_source=is_partial_source,
        token_count=tok.count_tokens(text),
        matched_part_ids=matched_part_ids,
    )


def _valid_semantic_json(
    *,
    unit_index: int = 0,
    claim: str = "Claim text",
    verdict: str = "SUPPORTED",
    cited_eids: list[str] | None = None,
    supporting_quote: str = "alpha fact",
    part_verdicts: list[dict[str, Any]] | None = None,
    coverage_omissions: list[str] | None = None,
) -> str:
    return json.dumps(
        {
            "claims": [
                {
                    "unit_index": unit_index,
                    "claim": claim,
                    "verdict": verdict,
                    "cited_eids": cited_eids if cited_eids is not None else ["E1"],
                    "supporting_quote": supporting_quote,
                    "reason": "Checked.",
                }
            ],
            "part_verdicts": (
                part_verdicts
                if part_verdicts is not None
                else [{"part_id": "P1", "status": "ANSWERED", "reason": "ok"}]
            ),
            "coverage_omissions": coverage_omissions if coverage_omissions is not None else [],
        }
    )


# ---------------------------------------------------------------------------
# 1. SourceRetriever repairs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_source_retriever_batch_fetches_chunk_text_before_reranking() -> None:
    chunk_fetch_calls: list[list[str]] = []
    rerank_seen_texts: list[tuple[str, str, str]] = []

    sec1 = _make_section("s1", "Full alpha passage about deploy pipeline.", heading="Deploy")
    sec2 = _make_section("s2", "Full beta passage about auth tokens.", heading="Auth")

    def fetch_chunks(ws_id: str, chunk_ids: list[str]) -> list[dict[str, str]]:
        assert ws_id == "ws-1"
        chunk_fetch_calls.append(list(chunk_ids))
        return [
            {"chunk_id": "c1", "exact_text": "alpha deploy pipeline chunk text"},
            {"chunk_id": "c2", "exact_text": "beta auth tokens chunk text"},
        ]

    def rerank(query: str, cands: list[CandidateHit]) -> list[tuple[int, float]]:
        for c in cands:
            rerank_seen_texts.append((c.section_id, c.text, c.heading_display))
        return [(idx, 0.9 if c.section_id == "s1" else 0.4) for idx, c in enumerate(cands)]

    retriever = SourceRetriever(
        fetch_active_sections_by_ids=lambda ws, ids: [
            s for s in (sec1, sec2) if s.section_id in ids
        ],
        fetch_chunks_by_ids=fetch_chunks,
        embed_query=lambda q: [0.1, 0.2],
        qdrant_search=lambda ws, vec, lim: [
            CandidateHit("s1", "i1", 0.95, "dense", chunk_id="c1", text="", heading_display="Deploy"),
            CandidateHit("s2", "i2", 0.85, "dense", chunk_id="c2", text="", heading_display="Auth"),
        ],
        rerank=rerank,
        tokenizer=_offline_tokenizer(),
    )

    result = await retriever.retrieve(
        workspace_id="ws-1",
        original_query="deploy pipeline",
        requested_parts=[RequestedPart("P1", "deploy pipeline")],
    )

    assert len(chunk_fetch_calls) == 1
    assert set(chunk_fetch_calls[0]) == {"c1", "c2"}
    assert ("s1", "alpha deploy pipeline chunk text", "Deploy") in rerank_seen_texts
    assert ("s2", "beta auth tokens chunk text", "Auth") in rerank_seen_texts
    assert result.degraded is False
    assert [s.section_id for s in result.sections] == ["s1", "s2"]


@pytest.mark.asyncio
async def test_source_retriever_never_compares_raw_scores_across_routes_and_prefers_passages() -> None:
    rerank_inputs: list[CandidateHit] = []
    sec1 = _make_section("s1", "Real exact passage with ERR-42.", heading="Runbook")

    def rerank(query: str, cands: list[CandidateHit]) -> list[tuple[int, float]]:
        rerank_inputs.extend(cands)
        return [(idx, 0.8) for idx in range(len(cands))]

    retriever = SourceRetriever(
        fetch_active_sections_by_ids=lambda ws, ids: [sec1] if "s1" in ids else [],
        # Heading-only hit has huge raw score 100.0, dense has 0.95 with no text, FTS has 0.05 WITH real text.
        heading_fts_search=lambda ws, q, lim: [
            CandidateHit("s1", "i1", 100.0, "heading", text="", heading_display="Runbook"),
        ],
        qdrant_search=lambda ws, vec, lim: [
            CandidateHit("s1", "i1", 0.95, "dense", text="", heading_display="Runbook"),
        ],
        embed_query=lambda q: [0.5],
        chunk_fts_search=lambda ws, q, lim: [
            CandidateHit("s1", "i1", 0.05, "fts", chunk_id="c1", text="Real passage mentioning ERR-42.", heading_display="Runbook"),
        ],
        rerank=rerank,
        tokenizer=_offline_tokenizer(),
    )

    await retriever.retrieve(
        workspace_id="ws-1",
        original_query="ERR-42",
        requested_parts=[RequestedPart("P1", "ERR-42")],
    )

    assert len(rerank_inputs) == 1
    chosen = rerank_inputs[0]
    assert chosen.route == "fts"
    assert chosen.text == "Real passage mentioning ERR-42."


@pytest.mark.asyncio
async def test_source_retriever_summary_hints_never_used_as_rerank_or_cited_text() -> None:
    rerank_inputs: list[CandidateHit] = []
    sec_sum = _make_section(
        "s-sum",
        "Authoritative parent section text: launch date is June 10.",
        heading="Launch",
    )

    def rerank(query: str, cands: list[CandidateHit]) -> list[tuple[int, float]]:
        rerank_inputs.extend(cands)
        return [(idx, 0.9) for idx in range(len(cands))]

    retriever = SourceRetriever(
        fetch_active_sections_by_ids=lambda ws, ids: [sec_sum] if "s-sum" in ids else [],
        summary_fts_search=lambda ws, q, lim: [
            {
                "section_id": "s-sum",
                "item_id": "i-sum",
                "score": 9.9,
                "text": "SUMMARY_LEAK_SENTINEL should never be cited",
                "heading_display": "Launch",
            }
        ],
        rerank=rerank,
        tokenizer=_offline_tokenizer(),
    )

    result = await retriever.retrieve(
        workspace_id="ws-1",
        original_query="launch date",
        requested_parts=[RequestedPart("P1", "launch date")],
    )

    assert result.route_counts["summary"] == 1
    assert len(rerank_inputs) == 1
    assert "SUMMARY_LEAK_SENTINEL" not in rerank_inputs[0].text
    assert "Authoritative parent section text" in rerank_inputs[0].text
    assert len(result.sections) == 1
    assert "SUMMARY_LEAK_SENTINEL" not in result.sections[0].exact_text
    assert "June 10" in result.sections[0].exact_text


def test_extract_bounded_source_window_anchors_on_chunk_and_tracks_exact_offsets() -> None:
    tok = _offline_tokenizer()
    lines = [f"Line {i}: filler background detail about historical logs and notes.\n" for i in range(1, 41)]
    lines[20] = "Line 21: CRITICAL_ANCHOR release token is REL-909 for prod.\n"
    full_text = "".join(lines)
    sec = _make_section(
        "s-big",
        full_text,
        heading="Release Log",
        line_start=100,
        char_start=500,
        is_partial_source=False,
    )
    hit = CandidateHit(
        section_id="s-big",
        item_id="item-1",
        score=0.9,
        route="fts",
        chunk_id="c-21",
        text="CRITICAL_ANCHOR release token is REL-909 for prod.",
    )
    max_tokens = 220
    assert sec.token_count > max_tokens

    win = extract_bounded_source_window(sec, [hit], max_tokens=max_tokens, tokenizer=tok)
    assert win is not None
    assert "CRITICAL_ANCHOR release token is REL-909" in win.exact_text
    assert win.token_count <= max_tokens
    assert tok.count_tokens(win.exact_text) <= max_tokens
    assert win.metadata["is_windowed"] is True
    assert win.metadata["source_section_char_start"] == 500
    assert win.metadata["source_section_line_start"] == 100
    assert win.is_partial_source is False
    assert win.heading_display == "Release Log"
    rel_s = win.char_start - sec.char_start
    rel_e = win.char_end - sec.char_start
    assert sec.exact_text[rel_s:rel_e] == win.exact_text
    assert win.line_start >= 100
    assert win.line_start < 120 < win.line_end


@pytest.mark.asyncio
async def test_source_retriever_windows_oversized_top_section_instead_of_dropping() -> None:
    tok = _offline_tokenizer()
    lines = [f"Entry {i}: routine telemetry heartbeat record alpha beta gamma delta.\n" for i in range(1, 50)]
    lines[25] = "Entry 26: TARGET_FACT billing cutoff is day 15 of every month.\n"
    full_text = "".join(lines)
    sec = _make_section("s-huge", full_text, heading="Billing Policy", line_start=10, char_start=200)

    retriever = SourceRetriever(
        fetch_active_sections_by_ids=lambda ws, ids: [sec],
        chunk_fts_search=lambda ws, q, lim: [
            CandidateHit(
                "s-huge",
                "item-1",
                1.0,
                "fts",
                chunk_id="c26",
                text="TARGET_FACT billing cutoff is day 15 of every month.",
            )
        ],
        max_evidence_tokens=220,
        tokenizer=tok,
    )

    res = await retriever.retrieve(
        workspace_id="ws-1",
        original_query="billing cutoff",
        requested_parts=[RequestedPart("P1", "billing cutoff")],
    )

    assert len(res.sections) == 1
    selected = res.sections[0]
    assert selected.metadata["is_windowed"] is True
    assert "TARGET_FACT billing cutoff" in selected.exact_text
    assert selected.token_count <= 220


# ---------------------------------------------------------------------------
# 2. EvidenceAssembler span-grounded answerability repairs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_evidence_assembler_paraphrase_passes_with_verbatim_quote() -> None:
    sec = _make_section(
        "s1",
        "The team meets every Thursday at 9:30 AM to review open incidents.",
        heading="Cadence",
        matched_part_ids=("P1",),
    )

    async def assessor(query: str, part: RequestedPart, cits: Any) -> dict[str, Any]:
        return {
            "status": "covered",
            "supporting_eids": ["E1"],
            "exact_quotes": ["meets every Thursday at 9:30 AM"],
            "reason": "Direct paraphrase match for weekly sync timing.",
        }

    assembler = EvidenceAssembler(assess_answerability=assessor)
    packet = await assembler.assemble(
        workspace_id="ws-1",
        original_query="When is our weekly incident sync?",
        requested_parts=[RequestedPart("P1", "weekly incident sync timing")],
        initial_result=RetrievalResult(
            sections=(sec,),
            route_counts={"selected": 1},
            degraded=False,
            degraded_reason=None,
            part_section_ids={"P1": ("s1",)},
        ),
    )

    assert packet.knowledge_status == "supported"
    assert packet.part_coverages[0].status == "covered"
    assert packet.part_coverages[0].matched_eids == ("E1",)


@pytest.mark.asyncio
async def test_evidence_assembler_false_lexical_overlap_and_fabricated_quote_fail_closed() -> None:
    # False lexical overlap: words match "Tokyo hotel budget" but assessor says missing.
    sec = _make_section(
        "s1",
        "Tokyo hotel budget discussions were postponed without choosing a number.",
        heading="Travel",
        matched_part_ids=("P1",),
    )
    empty_missing_assembler = EvidenceAssembler(
        assess_answerability=lambda q, p, c: {
            "status": "missing",
            "supporting_eids": [],
            "exact_quotes": [],
            "reason": "No budget figure is stated.",
        }
    )
    pkt1 = await empty_missing_assembler.assemble(
        workspace_id="ws-1",
        original_query="What is my Tokyo hotel budget?",
        requested_parts=[RequestedPart("P1", "Tokyo hotel budget")],
        initial_result=RetrievalResult(
            sections=(sec,),
            route_counts={"selected": 1},
            degraded=False,
            degraded_reason=None,
            part_section_ids={"P1": ("s1",)},
        ),
    )
    assert pkt1.part_coverages[0].status == "missing"
    assert pkt1.knowledge_status == "none"

    # Fabricated quote fails closed to missing.
    fab_assembler = EvidenceAssembler(
        assess_answerability=lambda q, p, c: {
            "status": "covered",
            "supporting_eids": ["E1"],
            "exact_quotes": ["Budget is $500 per night"],
            "reason": "Fabricated.",
        }
    )
    pkt2 = await fab_assembler.assemble(
        workspace_id="ws-1",
        original_query="What is my Tokyo hotel budget?",
        requested_parts=[RequestedPart("P1", "Tokyo hotel budget")],
        initial_result=RetrievalResult(
            sections=(sec,),
            route_counts={"selected": 1},
            degraded=False,
            degraded_reason=None,
            part_section_ids={"P1": ("s1",)},
        ),
    )
    assert pkt2.part_coverages[0].status == "missing"
    assert pkt2.part_coverages[0].reason == "answerability_quote_verification_failed"


@pytest.mark.asyncio
async def test_evidence_assembler_exception_preserves_citations_as_partial_and_caps_rounds() -> None:
    sec = _make_section("s1", "API timeout is 15 seconds.", heading="Config", matched_part_ids=("P1",))
    corrective_calls = 0

    async def boom(q: str, p: RequestedPart, c: Any) -> dict[str, Any]:
        raise RuntimeError("assessor down")

    async def corrective(ws: str, parts: list[RequestedPart]) -> RetrievalResult:
        nonlocal corrective_calls
        corrective_calls += 1
        return RetrievalResult(
            sections=(),
            route_counts={"fts": 0},
            degraded=False,
            degraded_reason=None,
            part_section_ids={},
        )

    assembler = EvidenceAssembler(
        corrective_budget=CorrectiveRoundBudget(max_rounds=1, max_queries=2),
        assess_answerability=boom,
    )
    pkt = await assembler.assemble(
        workspace_id="ws-1",
        original_query="API timeout?",
        requested_parts=[RequestedPart("P1", "API timeout")],
        initial_result=RetrievalResult(
            sections=(sec,),
            route_counts={"selected": 1},
            degraded=False,
            degraded_reason=None,
            part_section_ids={"P1": ("s1",)},
        ),
        corrective_retrieve=corrective,
    )

    assert pkt.knowledge_status == "partial"
    assert pkt.part_coverages[0].status == "partial"
    assert pkt.part_coverages[0].matched_eids == ("E1",)
    assert pkt.part_coverages[0].reason == "answerability_error:RuntimeError"
    assert corrective_calls == 1
    assert pkt.corrective_rounds_used == 1


# ---------------------------------------------------------------------------
# 3. VerificationGate strict schema & timeout/error fail-closed repairs
# ---------------------------------------------------------------------------


async def _single_packet(text: str = "Service alpha fact value is blue.") -> Any:
    sec = _make_section("s1", text, heading="Alpha", matched_part_ids=("P1",))
    return await EvidenceAssembler().assemble(
        workspace_id="ws-1",
        original_query="alpha fact",
        requested_parts=[RequestedPart("P1", "alpha fact")],
        initial_result=RetrievalResult(
            sections=(sec,),
            route_counts={"selected": 1},
            degraded=False,
            degraded_reason=None,
            part_section_ids={"P1": ("s1",)},
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload_str,expected_code",
    [
        ("{}", "VERIFIER_PARSE_ERROR"),
        (
            json.dumps(
                {
                    "claims": [
                        {
                            "unit_index": 0,
                            "claim": "Alpha is blue.",
                            "verdict": "SUPPORTED",
                            "cited_eids": ["E1"],
                            "supporting_quote": "alpha fact value is blue",
                        }
                    ],
                    "coverage_omissions": [],
                }
            ),
            "VERIFIER_PARSE_ERROR",
        ),
        (
            json.dumps(
                {
                    "claims": [],
                    "part_verdicts": [{"part_id": "P1", "status": "ANSWERED"}],
                    "coverage_omissions": [],
                }
            ),
            "VERIFIER_INCOMPLETE_CLAIMS",
        ),
        (
            _valid_semantic_json(
                unit_index=0,
                cited_eids=["E2"],
                supporting_quote="alpha fact value is blue",
            ),
            "VERIFIER_INVALID_CITED_EID",
        ),
        (
            _valid_semantic_json(
                unit_index=0,
                cited_eids=["E1"],
                supporting_quote="completely fabricated quote",
            ),
            "VERIFIER_UNSUPPORTED_QUOTE",
        ),
        (
            _valid_semantic_json(
                unit_index=0,
                cited_eids=["E1"],
                supporting_quote="alpha fact value is blue",
                part_verdicts=[{"part_id": "P1", "status": "OMITTED", "reason": "skipped"}],
            ),
            "PART_OMITTED",
        ),
        (
            _valid_semantic_json(
                unit_index=0,
                cited_eids=["E1"],
                supporting_quote="alpha fact value is blue",
                part_verdicts=[],
            ),
            "VERIFIER_MISSING_PART_VERDICT",
        ),
    ],
)
async def test_verification_gate_rejects_malformed_or_incomplete_verdicts(
    payload_str: str,
    expected_code: str,
) -> None:
    packet = await _single_packet()
    gate = VerificationGate(verify_model=lambda s, u: payload_str, max_repairs=0)
    res = await gate.verify_and_repair(
        workspace_id="ws-1",
        query="alpha fact",
        draft_text="The alpha fact value is blue [E1].",
        packet=packet,
        requested_parts=[RequestedPart("P1", "alpha fact")],
    )
    assert res.passed is False
    assert res.used_safe_extract is True
    assert expected_code in {iss.code for iss in res.issues}


@pytest.mark.asyncio
async def test_verification_gate_checks_mismatched_cited_eids_and_missing_unit_index() -> None:
    s1 = _make_section("s1", "Alpha uses blue.", heading="Alpha", matched_part_ids=("P1",))
    s2 = _make_section("s2", "Beta uses green.", heading="Beta", matched_part_ids=("P2",))
    packet = await EvidenceAssembler().assemble(
        workspace_id="ws-1",
        original_query="alpha and beta",
        requested_parts=[RequestedPart("P1", "alpha"), RequestedPart("P2", "beta")],
        initial_result=RetrievalResult(
            sections=(s1, s2),
            route_counts={"selected": 2},
            degraded=False,
            degraded_reason=None,
            part_section_ids={"P1": ("s1",), "P2": ("s2",)},
        ),
    )

    draft = "Alpha uses blue [E1].\nBeta uses green [E2]."

    # Missing unit_index 1 + mismatched cited_eids for unit 0 (claims E2 instead of E1).
    bad_json = json.dumps(
        {
            "claims": [
                {
                    "unit_index": 0,
                    "claim": "Alpha uses blue.",
                    "verdict": "SUPPORTED",
                    "cited_eids": ["E2"],
                    "supporting_quote": "Beta uses green.",
                    "reason": "mismatched",
                }
            ],
            "part_verdicts": [
                {"part_id": "P1", "status": "ANSWERED"},
                {"part_id": "P2", "status": "ANSWERED"},
            ],
            "coverage_omissions": [],
        }
    )
    gate = VerificationGate(verify_model=lambda s, u: bad_json, max_repairs=0)
    res = await gate.verify_and_repair(
        workspace_id="ws-1",
        query="alpha and beta",
        draft_text=draft,
        packet=packet,
        requested_parts=[RequestedPart("P1", "alpha"), RequestedPart("P2", "beta")],
    )
    codes = {iss.code for iss in res.issues}
    assert res.passed is False
    assert "VERIFIER_CITED_EID_MISMATCH" in codes
    assert "VERIFIER_INCOMPLETE_CLAIMS" in codes


@pytest.mark.asyncio
async def test_verification_gate_timeout_and_exception_fail_closed_to_safe_extract() -> None:
    packet = await _single_packet()

    async def slow_verifier(s: str, u: str) -> str:
        await asyncio.sleep(0.5)
        return _valid_semantic_json()

    timeout_gate = VerificationGate(verify_model=slow_verifier, max_repairs=0, timeout_seconds=0.05)
    t_res = await timeout_gate.verify_and_repair(
        workspace_id="ws-1",
        query="alpha fact",
        draft_text="The alpha fact value is blue [E1].",
        packet=packet,
    )
    assert t_res.passed is False
    assert t_res.used_safe_extract is True
    assert "VERIFIER_TIMEOUT" in {iss.code for iss in t_res.issues}

    async def failing_verifier(s: str, u: str) -> str:
        raise ConnectionError("verifier unavailable")

    err_gate = VerificationGate(verify_model=failing_verifier, max_repairs=0)
    e_res = await err_gate.verify_and_repair(
        workspace_id="ws-1",
        query="alpha fact",
        draft_text="The alpha fact value is blue [E1].",
        packet=packet,
    )
    assert e_res.passed is False
    assert e_res.used_safe_extract is True
    assert "VERIFIER_ERROR" in {iss.code for iss in e_res.issues}


@pytest.mark.asyncio
async def test_verification_gate_passes_complete_valid_verdicts() -> None:
    packet = await _single_packet("Service alpha fact value is blue.")
    gate = VerificationGate(
        verify_model=lambda s, u: _valid_semantic_json(
            unit_index=0,
            claim="The alpha fact value is blue.",
            verdict="SUPPORTED",
            cited_eids=["E1"],
            supporting_quote="alpha fact value is blue.",
            part_verdicts=[{"part_id": "P1", "status": "ANSWERED", "reason": "direct"}],
            coverage_omissions=[],
        ),
        max_repairs=0,
    )
    res = await gate.verify_and_repair(
        workspace_id="ws-1",
        query="alpha fact",
        draft_text="The alpha fact value is blue [E1].",
        packet=packet,
        requested_parts=[RequestedPart("P1", "alpha fact")],
    )
    assert res.passed is True
    assert res.verification_status == "verified"
    assert res.used_safe_extract is False
    assert res.final_text == "The alpha fact value is blue [E1]."


# ---------------------------------------------------------------------------
# 4. AssistantPipeline model routing trace metadata & fallback contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pipeline_emits_model_profile_effort_and_trace_metadata_on_done() -> None:
    s1 = _make_section("s1", "Service alpha fact value is blue.", heading="Alpha", matched_part_ids=("P1",))
    seen_requested_parts: list[Any] = []

    class _SpyVerifier(VerificationGate):
        async def verify_and_repair(self, **kwargs: Any) -> Any:
            seen_requested_parts.append(kwargs.get("requested_parts"))
            return await super().verify_and_repair(**kwargs)

    pipeline = KnowledgeAssistantPipeline(
        planner=ConditionalQueryPlanner(planner_mode="off"),
        retriever=SourceRetriever(
            fetch_active_sections_by_ids=lambda ws, ids: [s1],
            chunk_fts_search=lambda ws, q, lim: [CandidateHit("s1", "i1", 1.0, "fts")],
            tokenizer=_offline_tokenizer(),
        ),
        answerer=GroundedAnswerer(answer_model=lambda s, u: "Service alpha fact value is blue [E1]."),
        verifier=_SpyVerifier(
            verify_model=lambda s, u: _valid_semantic_json(
                unit_index=0,
                claim="Service alpha fact value is blue.",
                cited_eids=["E1"],
                supporting_quote="alpha fact value is blue.",
            )
        ),
        trace_context=lambda: {
            "effective_answer_model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "query_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
            "verify_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
            "generation_id": "gen-42",
            "route_version": "v1_053",
            "collection_name": "wikime_chunks_v2",
        },
        general_answer_model=lambda s, u: "Nitrogen boils at -195.8 C.",
    )

    events = [
        ev
        async for ev in pipeline.stream(
            AssistantRequest(
                request_id="req-trace",
                workspace_id="ws-1",
                query="alpha fact",
                model_profile="reasoning",
                effort="high",
                think_mode=True,
            )
        )
    ]
    done = [e for e in events if e.event == "done"][-1]
    assert done.data["verification_status"] == "verified"
    assert done.data["model_profile"] == "reasoning"
    assert done.data["effort"] == "high"
    assert done.data["effective_answer_model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert done.data["query_model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert done.data["verify_model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert done.data["generation_id"] == "gen-42"
    assert done.data["route_version"] == "v1_053"
    assert done.data["collection_name"] == "wikime_chunks_v2"
    assert len(seen_requested_parts) == 1
    assert seen_requested_parts[0]

    # Verify fallback contract still intact on healthy personal miss and general miss.
    empty_pipeline = KnowledgeAssistantPipeline(
        planner=ConditionalQueryPlanner(planner_mode="off"),
        retriever=SourceRetriever(
            fetch_active_sections_by_ids=lambda ws, ids: [],
            chunk_fts_search=lambda ws, q, lim: [],
            tokenizer=_offline_tokenizer(),
        ),
        answerer=GroundedAnswerer(answer_model=lambda s, u: "unused"),
        verifier=VerificationGate(),
        general_answer_model=lambda s, u: "Nitrogen boils at -195.8 C.",
        trace_context=lambda: {"generation_id": "gen-miss"},
    )
    gen_events = [
        ev
        async for ev in empty_pipeline.stream(
            AssistantRequest(
                request_id="req-g",
                workspace_id="ws-1",
                query="What is the boiling point of liquid nitrogen?",
                model_profile="everyday",
                effort="medium",
            )
        )
    ]
    gen_done = [e for e in gen_events if e.event == "done"][-1]
    gen_text = "".join(e.data["text"] for e in gen_events if e.event == "token")
    assert gen_text.startswith(GENERAL_FALLBACK_PREFIX)
    assert gen_done.data["knowledge_status"] == "general_fallback"
    assert gen_done.data["outside_notes"] is True
    assert gen_done.data["citations"] == []
    assert gen_done.data["model_profile"] == "everyday"
    assert gen_done.data["effort"] == "medium"
    assert gen_done.data["generation_id"] == "gen-miss"

    per_events = [
        ev
        async for ev in empty_pipeline.stream(
            AssistantRequest(
                request_id="req-p",
                workspace_id="ws-1",
                query="What did I save about my passport?",
            )
        )
    ]
    per_done = [e for e in per_events if e.event == "done"][-1]
    per_text = "".join(e.data["text"] for e in per_events if e.event == "token")
    assert per_text == PERSONAL_MISS_MESSAGE
    assert per_done.data["knowledge_status"] == "none"
    assert per_done.data["outside_notes"] is False
    assert per_done.data["citations"] == []
