"""Unit tests for Stage 8.2 (`P08.S2.T1`–`P08.S2.T2`) bounded selection and cross-encoder reranking."""

from __future__ import annotations

import math
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import settings
from app.nvidia.schemas import (
    NvidiaAuthError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
    RerankResult,
    sigmoid,
)
from app.rag.v2_reranker import (
    RerankerProviderError,
    RerankerValidationError,
    V2RerankedCandidate,
    V2Reranker,
    V2RerankResult,
    build_rerank_query,
    select_candidates_for_rerank,
)
from app.rag.v2_retriever import V2RetrievedCandidate


def _uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, seed))


def _make_candidate(
    seed: str,
    *,
    rrf_score: float = 0.02,
    best_rank: int = 1,
    chunk_index: int = 0,
    build_seed: str = "build-1",
    rev_seed: str | None = None,
    covered_subquestions: Sequence[str] = (),
    covered_variants: Sequence[str] = (),
    matched_routes: Sequence[str] = ("dense_chunk",),
    route_ranks: dict[str, int] | None = None,
    retrieval_text: str | None = None,
    exact_text: str | None = None,
    contextual_prefix: str = "Memory: Test | Section: Intro",
    title: str = "Architecture Note",
    filename: str | None = "arch.md",
    source_url: str | None = "https://example.internal/arch",
    section_heading_path: Sequence[str] = ("Intro",),
    source_spans: Sequence[dict[str, Any]] = ({"start_char": 0, "end_char": 24},),
) -> V2RetrievedCandidate:
    exact = exact_text if exact_text is not None else f"Exact content for {seed}"
    retrieval = (
        retrieval_text
        if retrieval_text is not None
        else f"{contextual_prefix}\n{exact}"
    )
    return V2RetrievedCandidate(
        chunk_id=_uid(f"chunk:{seed}"),
        build_id=_uid(f"build:{build_seed}"),
        item_id=_uid(f"item:{seed}"),
        item_version_id=_uid(f"ver:{seed}"),
        source_revision_id=_uid(f"rev:{rev_seed or seed}"),
        chunk_index=chunk_index,
        title=title,
        exact_text=exact,
        contextual_prefix=contextual_prefix,
        retrieval_text=retrieval,
        exact_token_count=10,
        retrieval_token_count=16,
        section_heading_path=list(section_heading_path),
        source_spans=[dict(s) for s in source_spans],
        filename=filename,
        source_url=source_url,
        rrf_score=rrf_score,
        best_rank=best_rank,
        route_ranks=dict(route_ranks or {"dense_chunk": best_rank}),
        matched_routes=list(matched_routes),
        covered_subquestions=list(covered_subquestions),
        covered_variants=list(covered_variants),
    )


class _RecordingRerankModel:
    """Fake RerankModel recording every batch call and returning mapped scores."""

    def __init__(
        self,
        *,
        score_fn: Any = None,
        fail_on_call: int | None = None,
        exc_factory: Any = None,
        omit_indices: set[int] | None = None,
        override_results: list[Any] | None = None,
        reverse_order: bool = False,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._score_fn = score_fn
        self._fail_on_call = fail_on_call
        self._exc_factory = exc_factory
        self._omit_indices = omit_indices or set()
        self._override_results = override_results
        self._reverse_order = reverse_order

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[Any]:
        call_num = len(self.calls) + 1
        self.calls.append(
            {
                "query": query,
                "passages": list(passages),
                "model": model,
                "top_n": top_n,
            }
        )
        if self._fail_on_call == call_num:
            assert self._exc_factory is not None
            raise self._exc_factory()

        if self._override_results is not None:
            return list(self._override_results)

        results: list[RerankResult] = []
        for idx, text in enumerate(passages):
            if idx in self._omit_indices:
                continue
            if self._score_fn is not None:
                raw_score, score, kind = self._score_fn(call_num, idx, text)
            else:
                raw_score = 1.5 - (idx * 0.01)
                score = sigmoid(raw_score)
                kind = "logit"
            results.append(
                RerankResult(
                    index=idx,
                    text=text,
                    raw_score=raw_score,
                    score=score,
                    raw_score_kind=kind,
                )
            )
        if self._reverse_order:
            results.reverse()
        return results


# ---------------------------------------------------------------------------
# P08.S2.T1 — Bounded subquestion-preserving candidate selection
# ---------------------------------------------------------------------------


def test_select_candidates_preserves_minority_subquestion_under_dominant_flooding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "MAX_RERANK_CANDIDATES", 80)
    sq1 = "How does token rotation work?"
    sq2 = "What is the backup retention policy?"

    dominant = [
        _make_candidate(
            f"dom-{i}",
            rrf_score=0.90 - (i * 0.005),
            best_rank=1 + (i // 4),
            covered_subquestions=[sq1],
        )
        for i in range(100)
    ]
    minority = [
        _make_candidate(
            f"min-{i}",
            rrf_score=0.05 - (i * 0.002),
            best_rank=50 + i,
            covered_subquestions=[sq2],
        )
        for i in range(5)
    ]

    selected = select_candidates_for_rerank(
        dominant + minority,
        subquestions=[sq1, sq2],
        max_candidates=80,
    )

    assert len(selected) == 80
    selected_ids = {c.canonical_identity for c in selected}
    for min_cand in minority:
        assert min_cand.canonical_identity in selected_ids

    # Remaining 75 slots should come from top dominant candidates by RRF rank.
    for dom_cand in dominant[:75]:
        assert dom_cand.canonical_identity in selected_ids


def test_select_candidates_clamps_to_settings_max_and_deduplicates_canonical_identity() -> None:
    # Requesting above settings.MAX_RERANK_CANDIDATES (default 50) is hard-clamped.
    candidates = [
        _make_candidate(f"c-{i}", rrf_score=0.5 - (i * 0.001))
        for i in range(120)
    ]
    # Add duplicate canonical_identity with lower RRF score; higher RRF copy must win.
    dup_low = _make_candidate("c-0", rrf_score=0.001, best_rank=99)
    selected = select_candidates_for_rerank(
        [dup_low, *candidates],
        max_candidates=500,
    )

    assert len(selected) == settings.MAX_RERANK_CANDIDATES
    identities = [c.canonical_identity for c in selected]
    assert len(set(identities)) == len(selected)
    top_c0 = next(c for c in selected if c.canonical_identity == candidates[0].canonical_identity)
    assert top_c0.rrf_score == pytest.approx(0.5)


def test_select_candidates_handles_empty_or_overlapping_subquestions() -> None:
    assert select_candidates_for_rerank([], subquestions=["q1"]) == []

    sq1 = "Subquestion A"
    sq2 = "Subquestion B"
    shared = _make_candidate("shared", rrf_score=0.8, covered_subquestions=[sq1, sq2])
    a_only = [_make_candidate(f"a-{i}", rrf_score=0.7 - i * 0.05, covered_subquestions=[sq1]) for i in range(4)]
    b_only = [_make_candidate(f"b-{i}", rrf_score=0.3 - i * 0.05, covered_subquestions=[sq2]) for i in range(4)]

    selected = select_candidates_for_rerank(
        [shared, *a_only, *b_only],
        subquestions=[sq1, sq2, "unmatched subquestion"],
        max_candidates=4,
    )

    assert len(selected) == 4
    # Both sq1 and sq2 get fair representation inside budget=4.
    assert any(sq2 in c.covered_subquestions for c in selected)
    assert any(sq1 in c.covered_subquestions for c in selected)


# ---------------------------------------------------------------------------
# P08.S2.T2 — Batching, index mapping, score preservation, citation metadata
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reranker_batches_80_candidates_at_limit_40_and_maps_indices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "MAX_RERANK_CANDIDATES", 80)
    candidates = [
        _make_candidate(
            f"cand-{i:03d}",
            rrf_score=0.5 - (i * 0.001),
            best_rank=i + 1,
            retrieval_text=f"Contextual prefix {i}\nBody text {i}",
        )
        for i in range(80)
    ]

    # Give batch 2 candidate idx=39 (global cand-079) the highest score so index mapping is tested
    # across batches even when provider returns results in reversed order.
    def score_fn(call_num: int, idx: int, text: str) -> tuple[float, float, str]:
        if call_num == 2 and idx == 39:
            return 4.2, sigmoid(4.2), "logit"
        if call_num == 1 and idx == 10:
            return 2.5, sigmoid(2.5), "logit"
        return -2.0, sigmoid(-2.0), "logit"

    model = _RecordingRerankModel(score_fn=score_fn, reverse_order=True)
    reranker = V2Reranker(
        model,
        max_candidates=80,
        provider_batch_limit=40,
        relevance_threshold=0.5,
        threshold_source="calibrated_dev_v2",
    )

    result = await reranker.rerank(
        "Explain token rotation",
        candidates,
        subquestions=["Explain token rotation", "Verify expiry window"],
        exact_terms=["JWT_SECRET"],
    )

    assert isinstance(result, V2RerankResult)
    assert result.rerank_calls == 2
    assert result.selected_for_rerank_count == 80
    assert len(result.all_scored_candidates) == 80
    assert len(model.calls) == 2
    assert len(model.calls[0]["passages"]) == 40
    assert len(model.calls[1]["passages"]) == 40
    assert model.calls[0]["passages"][0] == candidates[0].chunk_text
    assert model.calls[1]["passages"][39] == candidates[79].chunk_text
    assert "Explain token rotation" in model.calls[0]["query"]
    assert "Verify expiry window" in model.calls[0]["query"]
    assert "JWT_SECRET" in model.calls[0]["query"]

    assert [c.chunk_id for c in result.passed_candidates] == [
        candidates[79].chunk_id,
        candidates[10].chunk_id,
    ]
    assert result.dropped_below_threshold_count == 78
    assert result.calibrated_threshold == pytest.approx(0.5)
    assert result.threshold_source == "calibrated_dev_v2"


@pytest.mark.asyncio
async def test_reranker_preserves_logit_and_probability_and_emits_safe_citation_metadata() -> None:
    c_logit = _make_candidate(
        "logit-cand",
        rrf_score=0.4,
        matched_routes=["dense_chunk", "fts"],
        route_ranks={"dense_chunk": 1, "fts": 3},
        covered_subquestions=["sq-1"],
        covered_variants=["v-1"],
    )
    c_prob = _make_candidate("prob-cand", rrf_score=0.3)

    logit_model = _RecordingRerankModel(
        score_fn=lambda _call, _idx, _text: (-0.85, sigmoid(-0.85), "logit")
    )
    logit_reranker = V2Reranker(logit_model, relevance_threshold=0.2)
    logit_res = await logit_reranker.rerank("query", [c_logit])

    scored_logit = logit_res.all_scored_candidates[0]
    assert isinstance(scored_logit, V2RerankedCandidate)
    assert scored_logit.raw_score_kind == "logit"
    assert scored_logit.raw_rerank_score == pytest.approx(-0.85)
    assert scored_logit.rerank_score == pytest.approx(sigmoid(-0.85))
    assert math.isfinite(scored_logit.raw_rerank_score)

    meta_logit = scored_logit.to_citation_metadata()
    assert meta_logit["chunk_id"] == c_logit.chunk_id
    assert meta_logit["build_id"] == c_logit.build_id
    assert meta_logit["item_id"] == c_logit.item_id
    assert meta_logit["item_version_id"] == c_logit.item_version_id
    assert meta_logit["source_revision_id"] == c_logit.source_revision_id
    assert meta_logit["matched_routes"] == ["dense_chunk", "fts"]
    assert meta_logit["route_ranks"] == {"dense_chunk": 1, "fts": 3}
    assert meta_logit["raw_score_kind"] == "logit"
    assert meta_logit["raw_rerank_score"] == pytest.approx(-0.85)
    assert all("confidence" not in k.lower() for k in meta_logit)
    assert all("pct" not in k.lower() for k in meta_logit)
    assert all("percent" not in k.lower() for k in meta_logit)

    prob_model = _RecordingRerankModel(
        score_fn=lambda _call, _idx, _text: (0.82, 0.82, "probability")
    )
    prob_reranker = V2Reranker(prob_model, relevance_threshold=0.5)
    prob_res = await prob_reranker.rerank("query", [c_prob])
    scored_prob = prob_res.all_scored_candidates[0]
    assert scored_prob.raw_score_kind == "probability"
    assert scored_prob.raw_rerank_score == pytest.approx(0.82)
    assert scored_prob.rerank_score == pytest.approx(0.82)
    assert math.isfinite(scored_prob.raw_rerank_score)
    meta_prob = scored_prob.to_citation_metadata()
    assert all("confidence" not in k.lower() for k in meta_prob)


# ---------------------------------------------------------------------------
# Deterministic tie-breaking
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reranker_deterministic_tie_breaking() -> None:
    # Identical rerank_score & raw_rerank_score -> break by -rrf_score, best_rank, canonical_identity.
    c_high_rrf = _make_candidate("tie-b", rrf_score=0.50, best_rank=5, chunk_index=2)
    c_low_rrf = _make_candidate("tie-a", rrf_score=0.20, best_rank=1, chunk_index=0)
    c_same_rrf_rank1 = _make_candidate(
        "tie-z", rrf_score=0.30, best_rank=1, chunk_index=1, rev_seed="rev-z"
    )
    c_same_rrf_rank2 = _make_candidate(
        "tie-c", rrf_score=0.30, best_rank=2, chunk_index=0, rev_seed="rev-a"
    )
    # Same rrf_score and same best_rank -> breaks by canonical_identity ascending
    c_same_rank_id_a = _make_candidate(
        "tie-id", rrf_score=0.30, best_rank=1, chunk_index=0, rev_seed="rev-000"
    )

    model = _RecordingRerankModel(
        score_fn=lambda _call, _idx, _text: (1.0, sigmoid(1.0), "logit")
    )
    reranker = V2Reranker(model, relevance_threshold=0.1)
    result = await reranker.rerank(
        "query",
        [c_low_rrf, c_same_rrf_rank2, c_same_rrf_rank1, c_high_rrf, c_same_rank_id_a],
    )

    expected_middle = sorted(
        [c_same_rrf_rank1, c_same_rank_id_a],
        key=lambda c: c.canonical_identity,
    )
    expected_order = [
        c_high_rrf.canonical_identity,
        expected_middle[0].canonical_identity,
        expected_middle[1].canonical_identity,
        c_same_rrf_rank2.canonical_identity,
        c_low_rrf.canonical_identity,
    ]
    assert [c.canonical_identity for c in result.passed_candidates] == expected_order


# ---------------------------------------------------------------------------
# Provider outages & malformed output handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: NvidiaUpstreamError("upstream 503", status_code=503),
        lambda: NvidiaRateLimitError("rate limited"),
        lambda: NvidiaAuthError("unauthorized", status_code=401),
        lambda: TimeoutError("request timed out"),
    ],
)
async def test_reranker_raises_reranker_provider_error_on_outages(exc_factory: Any) -> None:
    candidates = [_make_candidate(f"c-{i}") for i in range(5)]
    model = _RecordingRerankModel(fail_on_call=1, exc_factory=exc_factory)
    reranker = V2Reranker(model, relevance_threshold=0.5)

    with pytest.raises(RerankerProviderError) as exc_info:
        await reranker.rerank("query", candidates)

    assert exc_info.value.cause is not None


@pytest.mark.asyncio
async def test_reranker_rejects_out_of_bounds_or_non_finite_provider_results() -> None:
    candidates = [_make_candidate("a"), _make_candidate("b")]

    out_of_range_model = _RecordingRerankModel(
        override_results=[
            RerankResult(index=5, text="bad", raw_score=1.0, score=0.73, raw_score_kind="logit")
        ]
    )
    reranker = V2Reranker(out_of_range_model, relevance_threshold=0.5)
    with pytest.raises(RerankerValidationError, match="out of bounds"):
        await reranker.rerank("query", candidates)

    nan_model = _RecordingRerankModel(
        override_results=[
            SimpleNamespace(index=0, text="a", raw_score=float("nan"), score=0.5, raw_score_kind="logit")
        ]
    )
    reranker_nan = V2Reranker(nan_model, relevance_threshold=0.5)
    with pytest.raises(RerankerValidationError, match="finite"):
        await reranker_nan.rerank("query", candidates)


@pytest.mark.asyncio
async def test_reranker_drops_omitted_indices_without_fabricating_high_scores() -> None:
    candidates = [_make_candidate("kept"), _make_candidate("omitted")]
    model = _RecordingRerankModel(
        omit_indices={1},
        score_fn=lambda _c, _i, _t: (2.0, sigmoid(2.0), "logit"),
    )
    # Even with threshold=0.0, omitted candidate must remain passed_threshold=False.
    reranker = V2Reranker(model, relevance_threshold=0.0)
    result = await reranker.rerank("query", candidates)

    assert len(result.passed_candidates) == 1
    assert result.passed_candidates[0].chunk_id == candidates[0].chunk_id
    assert result.dropped_below_threshold_count == 1
    omitted_entry = result.all_scored_candidates[1]
    assert omitted_entry.chunk_id == candidates[1].chunk_id
    assert omitted_entry.rerank_score == 0.0
    assert math.isfinite(omitted_entry.raw_rerank_score)
    assert omitted_entry.passed_threshold is False


# ---------------------------------------------------------------------------
# Explicit threshold validation & filtering
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_threshold",
    [-0.01, 1.01, float("nan"), float("inf"), float("-inf"), True, "0.5"],
)
def test_reranker_rejects_invalid_thresholds(bad_threshold: Any) -> None:
    model = _RecordingRerankModel()
    with pytest.raises((ValueError, TypeError)):
        V2Reranker(model, relevance_threshold=bad_threshold)


@pytest.mark.asyncio
async def test_reranker_applies_exact_threshold_filtering_and_handles_empty_candidates() -> None:
    c_above = _make_candidate("above", rrf_score=0.3)
    c_exact = _make_candidate("exact", rrf_score=0.2)
    c_below = _make_candidate("below", rrf_score=0.1)

    scores = {0: 0.75, 1: 0.60, 2: 0.5999}
    model = _RecordingRerankModel(
        score_fn=lambda _call, idx, _text: (scores[idx], scores[idx], "probability")
    )
    reranker = V2Reranker(
        model,
        relevance_threshold=0.60,
        threshold_source="calibrated_eval_set",
    )

    empty_res = await reranker.rerank("query", [])
    assert empty_res.passed_candidates == []
    assert empty_res.all_scored_candidates == []
    assert empty_res.rerank_calls == 0
    assert empty_res.calibrated_threshold == pytest.approx(0.60)
    assert model.calls == []

    res = await reranker.rerank("query", [c_above, c_exact, c_below])
    assert [c.chunk_id for c in res.passed_candidates] == [c_above.chunk_id, c_exact.chunk_id]
    assert len(res.all_scored_candidates) == 3
    assert res.dropped_below_threshold_count == 1
    assert res.calibrated_threshold == pytest.approx(0.60)
    assert res.threshold_source == "calibrated_eval_set"


def test_build_rerank_query_preserves_original_and_deduplicates_context() -> None:
    q = build_rerank_query(
        "  How does   auth work? ",
        subquestions=["How does auth work?", "Check JWT_EXPIRY"],
        exact_terms=["JWT_EXPIRY", "jwt_expiry", "HS256"],
    )
    assert q.startswith("How does auth work?\n")
    assert "Subquestions: Check JWT_EXPIRY" in q
    assert "Key terms: JWT_EXPIRY, HS256" in q

    with pytest.raises(ValueError):
        build_rerank_query("   ")
