"""Stage 8.2 (`P08.S2.T1`–`P08.S2.T2`) bounded candidate selection and cross-encoder reranking.

Implements:
- `P08.S2.T1`: Bounded subquestion-preserving candidate selection (`select_candidates_for_rerank`)
  capped at `<= settings.MAX_RERANK_CANDIDATES` (default 80) so one dominant topic/subquestion
  cannot crowd out lower-RRF candidates covering other subquestions.
- `P08.S2.T2`: Batched cross-encoder reranking (`V2Reranker`) preserving raw logits/probabilities,
  full v2 source provenance (`V2RerankedCandidate`), calibrated explicit threshold filtering,
  deterministic tie-breaking, and fail-loud provider outage handling (`RerankerProviderError`).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.config import settings
from app.nvidia.protocols import RerankModel
from app.nvidia.schemas import NvidiaProviderError, RerankResult
from app.rag.v2_retriever import V2RetrievedCandidate

_VALID_RAW_SCORE_KINDS = frozenset({"logit", "probability"})
_OMITTED_LOGIT_FLOOR = -1_000_000.0


class RerankerProviderError(RuntimeError):
    """Raised when the reranker hits an upstream provider outage, rate limit, or timeout."""

    def __init__(self, message: str, *, cause: BaseException | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class RerankerValidationError(ValueError):
    """Raised when the reranker receives invalid configuration or malformed provider outputs."""


def _validate_positive_int(value: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer, got {type(value).__name__}.")
    if value < 1:
        raise ValueError(f"{name} must be >= 1, got {value}.")
    return value


def _validate_threshold(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"relevance_threshold must be numeric, got {type(value).__name__}.")
    threshold = float(value)
    if not math.isfinite(threshold) or threshold < 0.0 or threshold > 1.0:
        raise ValueError(
            f"relevance_threshold must be finite and within [0.0, 1.0], got {value!r}."
        )
    return threshold


def _candidate_sort_key(cand: V2RetrievedCandidate) -> tuple[float, int, tuple[str, ...]]:
    return (-cand.rrf_score, cand.best_rank, cand.canonical_identity)


def _reranked_sort_key(
    cand: V2RerankedCandidate,
) -> tuple[float, float, float, int, tuple[str, ...]]:
    return (
        -cand.rerank_score,
        -cand.raw_rerank_score,
        -cand.candidate.rrf_score,
        cand.candidate.best_rank,
        cand.candidate.canonical_identity,
    )


@dataclass(slots=True, frozen=True)
class V2RerankedCandidate:
    """Cross-encoder reranked v2 candidate preserving full PG-verified provenance."""

    candidate: V2RetrievedCandidate
    rerank_score: float
    raw_rerank_score: float
    raw_score_kind: str
    passed_threshold: bool

    @property
    def chunk_id(self) -> str:
        return self.candidate.chunk_id

    @property
    def build_id(self) -> str | None:
        return self.candidate.build_id

    @property
    def item_id(self) -> str:
        return self.candidate.item_id

    @property
    def item_version_id(self) -> str:
        return self.candidate.item_version_id

    @property
    def source_revision_id(self) -> str | None:
        return self.candidate.source_revision_id

    @property
    def chunk_index(self) -> int:
        return self.candidate.chunk_index

    @property
    def title(self) -> str:
        return self.candidate.title

    @property
    def filename(self) -> str | None:
        return self.candidate.filename

    @property
    def source_url(self) -> str | None:
        return self.candidate.source_url

    @property
    def section_heading_path(self) -> list[str]:
        return self.candidate.section_heading_path

    @property
    def source_spans(self) -> list[dict[str, Any]]:
        return self.candidate.source_spans

    @property
    def exact_text(self) -> str:
        return self.candidate.exact_text

    @property
    def contextual_prefix(self) -> str:
        return self.candidate.contextual_prefix

    @property
    def retrieval_text(self) -> str:
        return self.candidate.retrieval_text

    @property
    def chunk_text(self) -> str:
        return self.candidate.chunk_text

    @property
    def exact_token_count(self) -> int:
        return self.candidate.exact_token_count

    @property
    def retrieval_token_count(self) -> int:
        return self.candidate.retrieval_token_count

    @property
    def parent_block_id(self) -> str | None:
        return self.candidate.parent_block_id

    @property
    def upload_source_id(self) -> str | None:
        return self.candidate.upload_source_id

    @property
    def manifest_fingerprint(self) -> str | None:
        return self.candidate.manifest_fingerprint

    @property
    def route_ranks(self) -> dict[str, int]:
        return self.candidate.route_ranks

    @property
    def matched_routes(self) -> list[str]:
        return self.candidate.matched_routes

    @property
    def covered_subquestions(self) -> list[str]:
        return self.candidate.covered_subquestions

    @property
    def covered_variants(self) -> list[str]:
        return self.candidate.covered_variants

    @property
    def rrf_score(self) -> float:
        return self.candidate.rrf_score

    @property
    def best_rank(self) -> int:
        return self.candidate.best_rank

    @property
    def canonical_identity(self) -> tuple[str, ...]:
        return self.candidate.canonical_identity

    def to_citation_metadata(self) -> dict[str, Any]:
        """Return source provenance and internal numeric scores without confidence percentages."""
        return {
            "chunk_id": self.candidate.chunk_id,
            "build_id": self.candidate.build_id,
            "item_id": self.candidate.item_id,
            "item_version_id": self.candidate.item_version_id,
            "source_revision_id": self.candidate.source_revision_id,
            "chunk_index": self.candidate.chunk_index,
            "title": self.candidate.title,
            "filename": self.candidate.filename,
            "source_url": self.candidate.source_url,
            "section_heading_path": list(self.candidate.section_heading_path),
            "source_spans": [dict(span) for span in self.candidate.source_spans],
            "matched_routes": list(self.candidate.matched_routes),
            "route_ranks": dict(self.candidate.route_ranks),
            "covered_subquestions": list(self.candidate.covered_subquestions),
            "covered_variants": list(self.candidate.covered_variants),
            "rrf_score": self.candidate.rrf_score,
            "best_rank": self.candidate.best_rank,
            "rerank_score": self.rerank_score,
            "raw_rerank_score": self.raw_rerank_score,
            "raw_score_kind": self.raw_score_kind,
            "passed_threshold": self.passed_threshold,
        }


@dataclass(slots=True)
class V2RerankResult:
    """Cross-encoder reranking output with calibrated threshold telemetry."""

    passed_candidates: list[V2RerankedCandidate] = field(default_factory=list)
    all_scored_candidates: list[V2RerankedCandidate] = field(default_factory=list)
    selected_for_rerank_count: int = 0
    rerank_calls: int = 0
    calibrated_threshold: float = 0.0
    threshold_source: str = "calibrated_dev"
    dropped_below_threshold_count: int = 0


def select_candidates_for_rerank(
    candidates: Sequence[V2RetrievedCandidate],
    subquestions: Sequence[str] = (),
    max_candidates: int = settings.MAX_RERANK_CANDIDATES,
) -> list[V2RetrievedCandidate]:
    """Select up to `max_candidates` unique candidates while preserving subquestion coverage.

    Deduplicates by `canonical_identity` in canonical fused RRF order, reserves fair
    round-robin slots across non-empty subquestion buckets first so one dominant topic
    cannot crowd out other subquestions, and fills any remaining budget by global RRF rank.
    """
    validated_max = _validate_positive_int(max_candidates, name="max_candidates")
    effective_max = min(validated_max, int(settings.MAX_RERANK_CANDIDATES))
    if not candidates:
        return []

    ordered: list[V2RetrievedCandidate] = []
    seen_identities: set[tuple[str, ...]] = set()
    for cand in sorted(candidates, key=_candidate_sort_key):
        identity = cand.canonical_identity
        if identity in seen_identities:
            continue
        seen_identities.add(identity)
        ordered.append(cand)

    normalized_subquestions = list(
        dict.fromkeys(sq for sq in subquestions if isinstance(sq, str) and sq.strip())
    )

    if not normalized_subquestions:
        return ordered[:effective_max]

    buckets: list[list[V2RetrievedCandidate]] = []
    for sq in normalized_subquestions:
        bucket = [cand for cand in ordered if sq in cand.covered_subquestions]
        if bucket:
            buckets.append(bucket)

    if not buckets:
        return ordered[:effective_max]

    per_sq_quota = max(1, effective_max // len(buckets))
    cursors = [0] * len(buckets)
    picked_per_bucket = [0] * len(buckets)
    selected_ids: set[tuple[str, ...]] = set()
    selected: list[V2RetrievedCandidate] = []

    while len(selected) < effective_max:
        progressed = False
        for b_idx, bucket in enumerate(buckets):
            if len(selected) >= effective_max:
                break
            if picked_per_bucket[b_idx] >= per_sq_quota:
                continue
            while cursors[b_idx] < len(bucket):
                cand = bucket[cursors[b_idx]]
                cursors[b_idx] += 1
                if cand.canonical_identity in selected_ids:
                    continue
                selected_ids.add(cand.canonical_identity)
                selected.append(cand)
                picked_per_bucket[b_idx] += 1
                progressed = True
                break
        if not progressed:
            break

    for cand in ordered:
        if len(selected) >= effective_max:
            break
        if cand.canonical_identity in selected_ids:
            continue
        selected_ids.add(cand.canonical_identity)
        selected.append(cand)

    selected.sort(key=_candidate_sort_key)
    return selected


def build_rerank_query(
    query: str,
    *,
    subquestions: Sequence[str] = (),
    exact_terms: Sequence[str] = (),
) -> str:
    """Build reranker query preserving the original query plus subquestion/term context."""
    base_query = " ".join(str(query).split()).strip()
    if not base_query:
        raise ValueError("Rerank query must not be empty.")

    parts: list[str] = [base_query]
    seen_lower = {base_query.lower()}

    extra_subquestions: list[str] = []
    for sq in subquestions:
        cleaned = " ".join(str(sq).split()).strip()
        if cleaned and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            extra_subquestions.append(cleaned)
    if extra_subquestions:
        parts.append("Subquestions: " + " | ".join(extra_subquestions))

    extra_terms: list[str] = []
    for term in exact_terms:
        cleaned = " ".join(str(term).split()).strip()
        if cleaned and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            extra_terms.append(cleaned)
    if extra_terms:
        parts.append("Key terms: " + ", ".join(extra_terms))

    return "\n".join(parts)


def _validate_batch_results(
    results: Sequence[RerankResult],
    *,
    batch_size: int,
) -> dict[int, RerankResult]:
    by_index: dict[int, RerankResult] = {}
    for res in results:
        idx = res.index
        if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0 or idx >= batch_size:
            raise RerankerValidationError(
                f"Rerank result index {idx!r} is out of bounds for batch size {batch_size}."
            )
        if idx in by_index:
            raise RerankerValidationError(
                f"Reranker returned duplicate index {idx} within the same batch."
            )
        if isinstance(res.score, bool) or not isinstance(res.score, (int, float)):
            raise RerankerValidationError(f"Rerank score for index {idx} is not numeric.")
        score = float(res.score)
        if not math.isfinite(score) or score < 0.0 or score > 1.0:
            raise RerankerValidationError(
                f"Rerank score {res.score!r} for index {idx} must be finite within [0.0, 1.0]."
            )
        if isinstance(res.raw_score, bool) or not isinstance(res.raw_score, (int, float)):
            raise RerankerValidationError(f"Rerank raw_score for index {idx} is not numeric.")
        raw_score = float(res.raw_score)
        if not math.isfinite(raw_score):
            raise RerankerValidationError(
                f"Rerank raw_score {res.raw_score!r} for index {idx} must be finite."
            )
        if res.raw_score_kind not in _VALID_RAW_SCORE_KINDS:
            raise RerankerValidationError(
                f"Unsupported raw_score_kind {res.raw_score_kind!r} for index {idx}."
            )
        by_index[idx] = res
    return by_index


class V2Reranker:
    """Bounded, batched cross-encoder reranker for v2 PG-verified retrieval candidates."""

    def __init__(
        self,
        rerank_model: RerankModel,
        *,
        model: str | None = None,
        max_candidates: int = settings.MAX_RERANK_CANDIDATES,
        provider_batch_limit: int = 40,
        relevance_threshold: float,
        threshold_source: str = "calibrated_dev",
    ) -> None:
        validated_max = _validate_positive_int(max_candidates, name="max_candidates")
        validated_batch_limit = _validate_positive_int(
            provider_batch_limit, name="provider_batch_limit"
        )
        validated_threshold = _validate_threshold(relevance_threshold)
        cleaned_source = (threshold_source or "").strip()
        if not cleaned_source:
            raise ValueError("threshold_source must be a non-empty string.")

        self._rerank_model = rerank_model
        self._model = model or settings.RERANK_MODEL
        self._max_candidates = min(validated_max, int(settings.MAX_RERANK_CANDIDATES))
        self._provider_batch_limit = validated_batch_limit
        self._relevance_threshold = validated_threshold
        self._threshold_source = cleaned_source

    @property
    def model(self) -> str:
        return self._model

    @property
    def max_candidates(self) -> int:
        return self._max_candidates

    @property
    def provider_batch_limit(self) -> int:
        return self._provider_batch_limit

    @property
    def relevance_threshold(self) -> float:
        return self._relevance_threshold

    @property
    def threshold_source(self) -> str:
        return self._threshold_source

    async def rerank(
        self,
        query: str,
        candidates: Sequence[V2RetrievedCandidate],
        subquestions: Sequence[str] = (),
        *,
        exact_terms: Sequence[str] = (),
        max_candidates: int | None = None,
    ) -> V2RerankResult:
        """Select bounded candidates, batch cross-encoder calls, and filter by threshold."""
        if max_candidates is not None:
            validated_override = _validate_positive_int(max_candidates, name="max_candidates")
            effective_max = min(validated_override, int(settings.MAX_RERANK_CANDIDATES))
        else:
            effective_max = self._max_candidates

        selected = select_candidates_for_rerank(
            candidates,
            subquestions=subquestions,
            max_candidates=effective_max,
        )
        if not selected:
            return V2RerankResult(
                passed_candidates=[],
                all_scored_candidates=[],
                selected_for_rerank_count=0,
                rerank_calls=0,
                calibrated_threshold=self._relevance_threshold,
                threshold_source=self._threshold_source,
                dropped_below_threshold_count=0,
            )

        rerank_query = build_rerank_query(
            query,
            subquestions=subquestions,
            exact_terms=exact_terms,
        )

        batches = [
            selected[start : start + self._provider_batch_limit]
            for start in range(0, len(selected), self._provider_batch_limit)
        ]

        all_scored: list[V2RerankedCandidate] = []
        rerank_calls = 0

        for batch_idx, batch in enumerate(batches):
            passages = [cand.chunk_text for cand in batch]
            try:
                batch_results = await self._rerank_model.rerank_passages(
                    rerank_query,
                    passages,
                    model=self._model,
                    top_n=len(passages),
                )
            except (NvidiaProviderError, TimeoutError, ConnectionError, OSError) as exc:
                raise RerankerProviderError(
                    f"Cross-encoder reranker failed on batch {batch_idx + 1}/{len(batches)}: {exc}",
                    cause=exc,
                ) from exc

            rerank_calls += 1
            by_index = _validate_batch_results(batch_results, batch_size=len(batch))

            default_kind = batch_results[0].raw_score_kind if batch_results else "logit"
            min_batch_raw = min(
                (float(r.raw_score) for r in batch_results),
                default=0.0,
            )
            omitted_raw = (
                0.0
                if default_kind == "probability"
                else min(_OMITTED_LOGIT_FLOOR, min_batch_raw - 1.0)
            )

            for idx, cand in enumerate(batch):
                res = by_index.get(idx)
                if res is None:
                    all_scored.append(
                        V2RerankedCandidate(
                            candidate=cand,
                            rerank_score=0.0,
                            raw_rerank_score=omitted_raw,
                            raw_score_kind=default_kind,
                            passed_threshold=False,
                        )
                    )
                    continue

                score = float(res.score)
                raw_score = float(res.raw_score)
                all_scored.append(
                    V2RerankedCandidate(
                        candidate=cand,
                        rerank_score=score,
                        raw_rerank_score=raw_score,
                        raw_score_kind=res.raw_score_kind,
                        passed_threshold=score >= self._relevance_threshold,
                    )
                )

        all_scored.sort(key=_reranked_sort_key)
        passed_candidates = [cand for cand in all_scored if cand.passed_threshold]
        dropped_count = len(all_scored) - len(passed_candidates)

        return V2RerankResult(
            passed_candidates=passed_candidates,
            all_scored_candidates=all_scored,
            selected_for_rerank_count=len(selected),
            rerank_calls=rerank_calls,
            calibrated_threshold=self._relevance_threshold,
            threshold_source=self._threshold_source,
            dropped_below_threshold_count=dropped_count,
        )
