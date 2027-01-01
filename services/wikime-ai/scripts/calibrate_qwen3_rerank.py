#!/usr/bin/env python3
"""Calibrate Qwen3 reranker probability and raw-logit thresholds.

Supports two mutually exclusive modes:
  1. Offline (--input-scores): deterministic, no network, no API keys required.
  2. Live (--input-queries): calls POST {RERANK_API_BASE_URL}/v1/rerank using
     RERANK_API_BASE_URL and RERANK_API_KEY from environment variables only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

DEFAULT_RERANKER_MODEL = "Qwen/Qwen3-Reranker-4B"
DEFAULT_RERANKER_VERSION = "qwen3-reranker-4b-v1"
DEFAULT_SCORING_METHOD = "yes_no_logit_diff_v1"
DEFAULT_THRESHOLD_VERSION = "qwen3-rerank-4b-cal-v1"
DEFAULT_QUERY_INSTRUCTION = (
    "Given a web search query, retrieve relevant passages that answer the query"
)
DEFAULT_MAX_CANDIDATES = 50
MAX_BATCH_SIZE = 50
SIGMOID_CLAMP = 60.0

DEFAULT_PROBABILITY_GRID: tuple[float, ...] = tuple(
    round(0.05 * i, 4) for i in range(1, 20)
)
DEFAULT_RAW_SCORE_GRID: tuple[float, ...] = tuple(
    round(-4.0 + 0.5 * i, 4) for i in range(21)
)


class CalibrationError(ValueError):
    """Raised on invalid input data, configuration, or live rerank errors."""


@dataclass(frozen=True)
class CandidateRecord:
    """Labeled candidate document with optional pre-computed rerank scores."""

    document_id: str
    text: str
    relevant: bool
    pre_rerank_rank: int
    raw_score: float | None = None
    probability: float | None = None


@dataclass(frozen=True)
class QueryRecord:
    """Labeled query with candidate documents."""

    query_id: str
    query: str
    candidates: tuple[CandidateRecord, ...]


@dataclass(frozen=True)
class CalibrationDataset:
    """Validated calibration dataset."""

    dataset_name: str
    queries: tuple[QueryRecord, ...]


def sigmoid(raw_score: float) -> float:
    """Compute numerically stable sigmoid with input clamped to [-60, 60]."""
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
        raise CalibrationError(f"Expected numeric raw_score, got {type(raw_score).__name__}.")
    value = float(raw_score)
    if not math.isfinite(value):
        raise CalibrationError(f"Expected finite raw_score, got {raw_score!r}.")
    clamped = max(-SIGMOID_CLAMP, min(SIGMOID_CLAMP, value))
    return 1.0 / (1.0 + math.exp(-clamped))


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CalibrationError(f"{label} must be a non-empty string.")
    return value


def _require_finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CalibrationError(f"{label} must be a finite number.")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise CalibrationError(f"{label} must be finite.")
    return parsed


def _parse_pre_rerank_rank(value: Any, default_rank: int, label: str) -> int:
    if value is None:
        return default_rank
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CalibrationError(f"{label} must be an integer >= 1.")
    return value


def load_dataset(path: Path, *, require_scores: bool) -> CalibrationDataset:
    """Load and validate a labeled calibration dataset JSON file."""
    if not path.is_file():
        raise CalibrationError(f"Input file not found: {path}")
    try:
        raw_payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CalibrationError(f"Failed to read {path}: {exc.strerror or exc}") from exc
    except json.JSONDecodeError as exc:
        raise CalibrationError(f"Invalid JSON in {path}: line {exc.lineno}, column {exc.colno}.") from exc

    return parse_dataset(raw_payload, require_scores=require_scores)


def parse_dataset(payload: Any, *, require_scores: bool) -> CalibrationDataset:
    """Validate an in-memory dataset dictionary."""
    if not isinstance(payload, dict):
        raise CalibrationError("Dataset root must be a JSON object.")

    dataset_name = payload.get("dataset_name", "unnamed")
    if not isinstance(dataset_name, str) or not dataset_name.strip():
        raise CalibrationError("dataset_name must be a non-empty string when provided.")

    raw_queries = payload.get("queries")
    if not isinstance(raw_queries, list) or not raw_queries:
        raise CalibrationError("Dataset must contain a non-empty 'queries' list.")

    queries: list[QueryRecord] = []
    total_relevant = 0

    for q_idx, raw_query in enumerate(raw_queries):
        q_label = f"queries[{q_idx}]"
        if not isinstance(raw_query, dict):
            raise CalibrationError(f"{q_label} must be an object.")
        query_id = _require_non_empty_str(raw_query.get("query_id"), f"{q_label}.query_id")
        query_text = _require_non_empty_str(raw_query.get("query"), f"{q_label}.query")
        raw_candidates = raw_query.get("candidates")
        if not isinstance(raw_candidates, list) or not raw_candidates:
            raise CalibrationError(f"{q_label}.candidates must be a non-empty list.")

        candidates: list[CandidateRecord] = []
        for c_idx, raw_cand in enumerate(raw_candidates):
            c_label = f"{q_label}.candidates[{c_idx}]"
            if not isinstance(raw_cand, dict):
                raise CalibrationError(f"{c_label} must be an object.")
            doc_id = _require_non_empty_str(raw_cand.get("document_id"), f"{c_label}.document_id")

            raw_text = raw_cand.get("text", "")
            if not isinstance(raw_text, str):
                raise CalibrationError(f"{c_label}.text must be a string.")
            if not require_scores and not raw_text.strip():
                raise CalibrationError(f"{c_label}.text must be non-empty in live mode.")

            relevant = raw_cand.get("relevant")
            if not isinstance(relevant, bool):
                raise CalibrationError(f"{c_label}.relevant must be a boolean.")
            if relevant:
                total_relevant += 1

            pre_rank = _parse_pre_rerank_rank(
                raw_cand.get("pre_rerank_rank"),
                c_idx + 1,
                f"{c_label}.pre_rerank_rank",
            )

            raw_score: float | None = None
            probability: float | None = None
            if require_scores:
                raw_score = _require_finite_float(raw_cand.get("raw_score"), f"{c_label}.raw_score")
                raw_prob = raw_cand.get("probability")
                if raw_prob is None:
                    probability = sigmoid(raw_score)
                else:
                    probability = _require_finite_float(raw_prob, f"{c_label}.probability")
                    if probability < 0.0 or probability > 1.0:
                        raise CalibrationError(f"{c_label}.probability must be in [0.0, 1.0].")

            candidates.append(
                CandidateRecord(
                    document_id=doc_id,
                    text=raw_text,
                    relevant=relevant,
                    pre_rerank_rank=pre_rank,
                    raw_score=raw_score,
                    probability=probability,
                )
            )

        queries.append(QueryRecord(query_id=query_id, query=query_text, candidates=tuple(candidates)))

    if total_relevant == 0:
        raise CalibrationError("Dataset contains no relevant candidates; cannot calibrate metrics.")

    return CalibrationDataset(dataset_name=dataset_name.strip(), queries=tuple(queries))


def _resolve_live_credentials(environ: dict[str, str] | os._Environ[str]) -> tuple[str, str]:
    base_url = environ.get("RERANK_API_BASE_URL", "").strip().rstrip("/")
    api_key = environ.get("RERANK_API_KEY", "").strip()
    missing: list[str] = []
    if not base_url:
        missing.append("RERANK_API_BASE_URL")
    if not api_key:
        missing.append("RERANK_API_KEY")
    if missing:
        raise CalibrationError(
            f"Live mode requires environment variable(s): {', '.join(missing)}."
        )
    if not (base_url.startswith("https://") or base_url.startswith("http://")):
        raise CalibrationError("RERANK_API_BASE_URL must start with http:// or https://.")
    return base_url, api_key


def _post_rerank_batch(
    *,
    base_url: str,
    api_key: str,
    model: str,
    query: str,
    texts: Sequence[str],
    instruction: str,
    timeout_seconds: float,
) -> list[tuple[float, float]]:
    """Call POST {base_url}/v1/rerank for <=50 texts; return (raw_score, probability) per index."""
    if not texts:
        return []
    if len(texts) > MAX_BATCH_SIZE:
        raise CalibrationError(
            f"Rerank batch size {len(texts)} exceeds maximum allowed {MAX_BATCH_SIZE}."
        )

    payload: dict[str, Any] = {
        "model": model,
        "query": query,
        "documents": [{"id": str(i), "text": text} for i, text in enumerate(texts)],
        "truncate": True,
    }
    if instruction.strip():
        payload["instruction"] = instruction.strip()

    body_bytes = json.dumps(payload).encode("utf-8")
    url = f"{base_url}/v1/rerank"
    request = urllib.request.Request(
        url,
        data=body_bytes,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            raw_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise CalibrationError(f"Rerank API returned HTTP {exc.code}.") from None
    except urllib.error.URLError as exc:
        reason = type(exc.reason).__name__ if exc.reason is not None else "URLError"
        raise CalibrationError(f"Rerank API connection failed ({reason}).") from None
    except TimeoutError:
        raise CalibrationError("Rerank API request timed out.") from None

    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError:
        raise CalibrationError("Rerank API returned invalid JSON.") from None

    entries = parsed.get("results") if isinstance(parsed, dict) else None
    if not isinstance(entries, list):
        raise CalibrationError("Rerank API response missing 'results' list.")

    scores_by_idx: dict[int, tuple[float, float]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or "index" not in entry or "raw_score" not in entry:
            raise CalibrationError("Rerank API entry missing 'index' or 'raw_score'.")
        idx = entry["index"]
        if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0 or idx >= len(texts):
            raise CalibrationError("Rerank API returned out-of-range index.")
        if idx in scores_by_idx:
            raise CalibrationError(f"Rerank API returned duplicate index {idx}.")
        raw_score = _require_finite_float(entry["raw_score"], "result.raw_score")
        raw_prob = entry.get("probability")
        if raw_prob is None:
            prob = sigmoid(raw_score)
        else:
            prob = _require_finite_float(raw_prob, "result.probability")
            if prob < 0.0 or prob > 1.0:
                raise CalibrationError("Rerank API returned probability outside [0.0, 1.0].")
        scores_by_idx[idx] = (raw_score, prob)

    if len(scores_by_idx) != len(texts):
        raise CalibrationError(
            f"Rerank API returned {len(scores_by_idx)} scores for {len(texts)} documents."
        )

    return [scores_by_idx[i] for i in range(len(texts))]


BatchScorer = Callable[[str, Sequence[str]], list[tuple[float, float]]]


def score_dataset_live(
    dataset: CalibrationDataset,
    *,
    scorer: BatchScorer,
    max_candidates: int,
    batch_size: int = MAX_BATCH_SIZE,
) -> CalibrationDataset:
    """Score up to max_candidates per query in batches <= 50.

    Candidates beyond max_candidates are preserved with raw_score=None so
    pre-rerank recall@50 and recall@80 remain accurate when cached.
    """
    if max_candidates < 1:
        raise CalibrationError("max_candidates must be >= 1.")
    if batch_size < 1 or batch_size > MAX_BATCH_SIZE:
        raise CalibrationError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}.")

    scored_queries: list[QueryRecord] = []
    for query in dataset.queries:
        ordered = sorted(
            enumerate(query.candidates),
            key=lambda pair: (pair[1].pre_rerank_rank, pair[0]),
        )
        selected_indices = {orig_idx for orig_idx, _ in ordered[:max_candidates]}
        to_score = [(orig_idx, cand) for orig_idx, cand in ordered[:max_candidates]]

        scored_map: dict[int, tuple[float, float]] = {}
        for start in range(0, len(to_score), batch_size):
            batch = to_score[start : start + batch_size]
            batch_scores = scorer(query.query, [cand.text for _, cand in batch])
            if len(batch_scores) != len(batch):
                raise CalibrationError("Batch scorer returned unexpected number of scores.")
            for (orig_idx, _), score_pair in zip(batch, batch_scores):
                scored_map[orig_idx] = score_pair

        updated_candidates: list[CandidateRecord] = []
        for orig_idx, cand in enumerate(query.candidates):
            if orig_idx in selected_indices:
                raw_score, prob = scored_map[orig_idx]
                updated_candidates.append(
                    CandidateRecord(
                        document_id=cand.document_id,
                        text=cand.text,
                        relevant=cand.relevant,
                        pre_rerank_rank=cand.pre_rerank_rank,
                        raw_score=raw_score,
                        probability=prob,
                    )
                )
            else:
                updated_candidates.append(cand)

        scored_queries.append(
            QueryRecord(
                query_id=query.query_id,
                query=query.query,
                candidates=tuple(updated_candidates),
            )
        )

    return CalibrationDataset(dataset_name=dataset.dataset_name, queries=tuple(scored_queries))


def serialize_scored_dataset(dataset: CalibrationDataset) -> dict[str, Any]:
    """Serialize scored records into the offline --input-scores schema."""
    return {
        "dataset_name": dataset.dataset_name,
        "queries": [
            {
                "query_id": query.query_id,
                "query": query.query,
                "candidates": [
                    {
                        "document_id": cand.document_id,
                        "text": cand.text,
                        "relevant": cand.relevant,
                        "raw_score": cand.raw_score,
                        "probability": cand.probability,
                        "pre_rerank_rank": cand.pre_rerank_rank,
                    }
                    for cand in query.candidates
                    if cand.raw_score is not None and cand.probability is not None
                ],
            }
            for query in dataset.queries
        ],
    }


def compute_pre_rerank_recall(dataset: CalibrationDataset, cutoff: int) -> float:
    """Fraction of all relevant documents with pre_rerank_rank <= cutoff."""
    if cutoff < 1:
        raise CalibrationError("Pre-rerank cutoff must be >= 1.")
    total_relevant = 0
    retained_relevant = 0
    for query in dataset.queries:
        for cand in query.candidates:
            if cand.relevant:
                total_relevant += 1
                if cand.pre_rerank_rank <= cutoff:
                    retained_relevant += 1
    return retained_relevant / total_relevant if total_relevant > 0 else 0.0


def rank_candidates(candidates: Sequence[CandidateRecord]) -> list[CandidateRecord]:
    """Rank candidates strictly by (-raw_score, index) for deterministic tie-breaking."""
    for idx, cand in enumerate(candidates):
        if cand.raw_score is None:
            raise CalibrationError(f"Candidate index {idx} ({cand.document_id}) missing raw_score.")
    indexed = list(enumerate(candidates))
    indexed.sort(key=lambda pair: (-float(pair[1].raw_score), pair[0]))  # type: ignore[arg-type]
    return [cand for _, cand in indexed]


def _select_capped_scored_candidates(
    query: QueryRecord,
    max_candidates: int,
) -> list[CandidateRecord]:
    """Select up to max_candidates with pre_rerank_rank <= max_candidates and raw_score."""
    ordered = sorted(
        (
            (idx, cand)
            for idx, cand in enumerate(query.candidates)
            if cand.pre_rerank_rank <= max_candidates
        ),
        key=lambda pair: (pair[1].pre_rerank_rank, pair[0]),
    )
    return [cand for _, cand in ordered[:max_candidates] if cand.raw_score is not None]


def compute_ranking_metrics(
    dataset: CalibrationDataset,
    *,
    max_candidates: int,
) -> tuple[float, float, float]:
    """Return (mrr, recall_at_5, recall_at_10) averaged over queries with >=1 relevant doc."""
    mrr_values: list[float] = []
    r5_values: list[float] = []
    r10_values: list[float] = []

    for query in dataset.queries:
        total_rel = sum(1 for cand in query.candidates if cand.relevant)
        if total_rel == 0:
            continue
        capped = _select_capped_scored_candidates(query, max_candidates)
        ranked = rank_candidates(capped)

        reciprocal_rank = 0.0
        for rank_idx, cand in enumerate(ranked, start=1):
            if cand.relevant:
                reciprocal_rank = 1.0 / rank_idx
                break

        hits_5 = sum(1 for cand in ranked[:5] if cand.relevant)
        hits_10 = sum(1 for cand in ranked[:10] if cand.relevant)

        mrr_values.append(reciprocal_rank)
        r5_values.append(hits_5 / total_rel)
        r10_values.append(hits_10 / total_rel)

    if not mrr_values:
        raise CalibrationError("Dataset contains no queries with relevant candidates.")

    n = len(mrr_values)
    return (sum(mrr_values) / n, sum(r5_values) / n, sum(r10_values) / n)


def compute_threshold_metrics(
    scored_pairs: Sequence[tuple[float, bool]],
    threshold: float,
) -> dict[str, Any]:
    """Compute TP/FP/TN/FN, precision, recall, F1, and FPR at score >= threshold."""
    tp = fp = tn = fn = 0
    for score, relevant in scored_pairs:
        predicted_positive = score >= threshold
        if relevant and predicted_positive:
            tp += 1
        elif not relevant and predicted_positive:
            fp += 1
        elif relevant and not predicted_positive:
            fn += 1
        else:
            tn += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0

    return {
        "threshold": round(float(threshold), 6),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(f1, 6),
        "fpr": round(fpr, 6),
    }


def select_best_threshold(
    sweep: Sequence[dict[str, Any]],
    *,
    center: float,
) -> dict[str, Any]:
    """Pick threshold maximizing F1; tie-break: higher recall, lower FPR, closer to center."""
    if not sweep:
        raise CalibrationError("Threshold sweep cannot be empty.")

    def _sort_key(entry: dict[str, Any]) -> tuple[float, float, float, float, float]:
        return (
            round(float(entry["f1"]), 12),
            round(float(entry["recall"]), 12),
            -round(float(entry["fpr"]), 12),
            -round(abs(float(entry["threshold"]) - center), 12),
            -float(entry["threshold"]),
        )

    return max(sweep, key=_sort_key)


def calibrate(
    dataset: CalibrationDataset,
    *,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    reranker_model: str = DEFAULT_RERANKER_MODEL,
    reranker_version: str = DEFAULT_RERANKER_VERSION,
    scoring_method: str = DEFAULT_SCORING_METHOD,
    threshold_version: str = DEFAULT_THRESHOLD_VERSION,
    probability_grid: Sequence[float] = DEFAULT_PROBABILITY_GRID,
    raw_score_grid: Sequence[float] = DEFAULT_RAW_SCORE_GRID,
) -> dict[str, Any]:
    """Run full calibration report on a scored dataset."""
    if max_candidates < 1:
        raise CalibrationError("max_candidates must be >= 1.")

    recall_50_pre = compute_pre_rerank_recall(dataset, 50)
    recall_80_pre = compute_pre_rerank_recall(dataset, 80)
    mrr, recall_5, recall_10 = compute_ranking_metrics(dataset, max_candidates=max_candidates)

    prob_pairs: list[tuple[float, bool]] = []
    raw_pairs: list[tuple[float, bool]] = []
    for query in dataset.queries:
        capped = _select_capped_scored_candidates(query, max_candidates)
        for cand in capped:
            assert cand.raw_score is not None
            prob = cand.probability if cand.probability is not None else sigmoid(cand.raw_score)
            prob_pairs.append((prob, cand.relevant))
            raw_pairs.append((cand.raw_score, cand.relevant))

    if not prob_pairs:
        raise CalibrationError(
            f"Dataset contains no scored candidates within max_candidates={max_candidates}."
        )

    prob_sweep = [compute_threshold_metrics(prob_pairs, t) for t in probability_grid]
    raw_sweep = [compute_threshold_metrics(raw_pairs, t) for t in raw_score_grid]

    best_prob = select_best_threshold(prob_sweep, center=0.5)
    best_raw = select_best_threshold(raw_sweep, center=0.0)

    return {
        "reranker_model": reranker_model,
        "reranker_version": reranker_version,
        "scoring_method": scoring_method,
        "threshold_version": threshold_version,
        "recommended_probability_threshold": best_prob["threshold"],
        "recommended_raw_score_threshold": best_raw["threshold"],
        "candidate_cap": max_candidates,
        "recall_at_50_pre_rerank": round(recall_50_pre, 6),
        "recall_at_80_pre_rerank": round(recall_80_pre, 6),
        "mrr": round(mrr, 6),
        "recall_at_5": round(recall_5, 6),
        "recall_at_10": round(recall_10, 6),
        "probability_sweep": prob_sweep,
        "raw_score_sweep": raw_sweep,
    }


def format_markdown_summary(report: dict[str, Any]) -> str:
    """Format a concise Markdown summary table for stdout."""
    lines = [
        "### Qwen3 Reranker Calibration Summary",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| `reranker_model` | `{report['reranker_model']}` |",
        f"| `reranker_version` | `{report['reranker_version']}` |",
        f"| `scoring_method` | `{report['scoring_method']}` |",
        f"| `threshold_version` | `{report['threshold_version']}` |",
        f"| `candidate_cap` | {report['candidate_cap']} |",
        f"| `recall_at_50_pre_rerank` | {report['recall_at_50_pre_rerank']:.4f} |",
        f"| `recall_at_80_pre_rerank` | {report['recall_at_80_pre_rerank']:.4f} |",
        f"| `mrr` | {report['mrr']:.4f} |",
        f"| `recall_at_5` | {report['recall_at_5']:.4f} |",
        f"| `recall_at_10` | {report['recall_at_10']:.4f} |",
        f"| `recommended_probability_threshold` | {report['recommended_probability_threshold']:.2f} |",
        f"| `recommended_raw_score_threshold` | {report['recommended_raw_score_threshold']:.2f} |",
        "",
        "#### Probability Threshold Sweep",
        "",
        "| Threshold | Precision | Recall | F1 | FPR | TP | FP | TN | FN |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["probability_sweep"]:
        lines.append(
            f"| {row['threshold']:.2f} | {row['precision']:.4f} | {row['recall']:.4f} | "
            f"{row['f1']:.4f} | {row['fpr']:.4f} | {row['tp']} | {row['fp']} | "
            f"{row['tn']} | {row['fn']} |"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Calibrate Qwen3 reranker probability and raw-logit thresholds."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--input-scores",
        type=Path,
        help="Offline mode: path to labeled JSON with pre-scored raw_score values.",
    )
    mode.add_argument(
        "--input-queries",
        type=Path,
        help=(
            "Live mode: path to labeled JSON to score via POST "
            "{RERANK_API_BASE_URL}/v1/rerank (env vars only)."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write the versioned JSON calibration report.",
    )
    parser.add_argument(
        "--output-scores",
        type=Path,
        default=None,
        help="Optional path to cache scored records from live mode as offline JSON.",
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=DEFAULT_MAX_CANDIDATES,
        help="Candidate cap per query (e.g. 50 or 80).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=MAX_BATCH_SIZE,
        help="Live mode batch size per HTTP call (1..50).",
    )
    parser.add_argument(
        "--reranker-model",
        default=DEFAULT_RERANKER_MODEL,
        help="Reranker model identifier recorded in report and sent in live mode.",
    )
    parser.add_argument(
        "--reranker-version",
        default=DEFAULT_RERANKER_VERSION,
        help="Reranker version recorded in the calibration report.",
    )
    parser.add_argument(
        "--scoring-method",
        default=DEFAULT_SCORING_METHOD,
        help="Scoring method identifier recorded in the calibration report.",
    )
    parser.add_argument(
        "--threshold-version",
        default=DEFAULT_THRESHOLD_VERSION,
        help="Threshold config version recorded in the calibration report.",
    )
    parser.add_argument(
        "--instruction",
        default=DEFAULT_QUERY_INSTRUCTION,
        help="Query instruction sent to /v1/rerank in live mode.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=60.0,
        help="HTTP timeout in seconds for live mode.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.max_candidates < 1:
            raise CalibrationError("--max-candidates must be >= 1.")
        if args.batch_size < 1 or args.batch_size > MAX_BATCH_SIZE:
            raise CalibrationError(f"--batch-size must be between 1 and {MAX_BATCH_SIZE}.")
        if args.timeout_seconds <= 0.0 or not math.isfinite(args.timeout_seconds):
            raise CalibrationError("--timeout-seconds must be a positive finite number.")

        if args.input_scores is not None:
            dataset = load_dataset(args.input_scores, require_scores=True)
        else:
            base_url, api_key = _resolve_live_credentials(os.environ)
            raw_dataset = load_dataset(args.input_queries, require_scores=False)

            def _score_batch(query: str, texts: Sequence[str]) -> list[tuple[float, float]]:
                return _post_rerank_batch(
                    base_url=base_url,
                    api_key=api_key,
                    model=args.reranker_model,
                    query=query,
                    texts=texts,
                    instruction=args.instruction,
                    timeout_seconds=args.timeout_seconds,
                )

            dataset = score_dataset_live(
                raw_dataset,
                scorer=_score_batch,
                max_candidates=args.max_candidates,
                batch_size=args.batch_size,
            )
            if args.output_scores is not None:
                args.output_scores.parent.mkdir(parents=True, exist_ok=True)
                args.output_scores.write_text(
                    json.dumps(serialize_scored_dataset(dataset), indent=2) + "\n",
                    encoding="utf-8",
                )

        report = calibrate(
            dataset,
            max_candidates=args.max_candidates,
            reranker_model=args.reranker_model,
            reranker_version=args.reranker_version,
            scoring_method=args.scoring_method,
            threshold_version=args.threshold_version,
        )

        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

        print(format_markdown_summary(report))
        return 0
    except CalibrationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
