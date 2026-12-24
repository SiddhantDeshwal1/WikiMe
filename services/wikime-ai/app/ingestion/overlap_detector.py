"""Deterministic duplicate/overlap detector and non-destructive supersession planner (V1_053).

Invariants:
- Exact hash/fingerprint match -> ``EXACT_DUPLICATE`` (never auto-merged, zero duplicate vectors).
- Cosine similarity in ``[0.80, 0.90)`` -> ``SIMILARITY_WARNING``.
- Cosine similarity ``>= 0.90`` -> ``NEAR_DUPLICATE``.
- ``auto_merge_allowed`` is ALWAYS ``False`` across every overlap class.
- Supersession plans are strictly non-destructive (``HISTORICAL``, ``valid_to=now``,
  ``superseded_by_unit_id=new_unit_id``, zero deletions).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

OverlapKind = Literal["EXACT_DUPLICATE", "NEAR_DUPLICATE", "SIMILARITY_WARNING"]

DEFAULT_NEAR_DUP_THRESHOLD = 0.80
DEFAULT_HIGH_SIM_THRESHOLD = 0.90


@dataclass(frozen=True, slots=True)
class OverlapFinding:
    """One deterministic overlap finding against an existing item."""

    existing_id: str
    kind: OverlapKind
    similarity_score: float
    exact_hash_match: bool
    auto_merge_allowed: bool
    allow_duplicate_vectors: bool
    reason: str


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute exact cosine similarity between two numeric vectors."""
    if len(vec_a) != len(vec_b):
        raise ValueError(
            f"Embedding dimension mismatch: {len(vec_a)} vs {len(vec_b)}."
        )
    if not vec_a:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a_raw, b_raw in zip(vec_a, vec_b, strict=True):
        a = float(a_raw)
        b = float(b_raw)
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    score = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    return max(-1.0, min(1.0, score))


def _get_field(item: Mapping[str, Any] | Any, *names: str) -> Any:
    if isinstance(item, Mapping):
        for name in names:
            if name in item and item[name] is not None:
                return item[name]
        return None
    for name in names:
        val = getattr(item, name, None)
        if val is not None:
            return val
    return None


def detect_overlaps(
    candidate_fingerprint: str | None,
    candidate_embedding: Sequence[float] | None,
    existing_items: Iterable[Mapping[str, Any] | Any],
    *,
    near_dup_threshold: float = DEFAULT_NEAR_DUP_THRESHOLD,
    high_sim_threshold: float = DEFAULT_HIGH_SIM_THRESHOLD,
) -> list[OverlapFinding]:
    """Compare a candidate source/unit against existing items deterministically."""
    if not (0.0 <= near_dup_threshold < high_sim_threshold <= 1.0):
        raise ValueError(
            "Thresholds must satisfy 0.0 <= near_dup_threshold < high_sim_threshold <= 1.0."
        )

    findings: list[OverlapFinding] = []
    cand_fp = (candidate_fingerprint or "").strip() or None

    for item in existing_items:
        existing_id = str(_get_field(item, "id", "item_id", "source_id", "unit_id") or "")
        existing_fp_raw = _get_field(
            item,
            "fingerprint",
            "approx_fingerprint",
            "normalized_content_hash",
            "exact_sha256",
        )
        existing_fp = str(existing_fp_raw).strip() if existing_fp_raw is not None else None
        existing_emb = _get_field(item, "embedding")

        if cand_fp and existing_fp and cand_fp == existing_fp:
            findings.append(
                OverlapFinding(
                    existing_id=existing_id,
                    kind="EXACT_DUPLICATE",
                    similarity_score=1.0,
                    exact_hash_match=True,
                    auto_merge_allowed=False,
                    allow_duplicate_vectors=False,
                    reason="Exact content hash/fingerprint match; zero duplicate vectors permitted.",
                )
            )
            continue

        if candidate_embedding is not None and existing_emb is not None:
            score = cosine_similarity(candidate_embedding, existing_emb)
            if score >= high_sim_threshold:
                findings.append(
                    OverlapFinding(
                        existing_id=existing_id,
                        kind="NEAR_DUPLICATE",
                        similarity_score=score,
                        exact_hash_match=False,
                        auto_merge_allowed=False,
                        allow_duplicate_vectors=True,
                        reason=(
                            f"Cosine similarity {score:.4f} >= {high_sim_threshold:.2f}; "
                            "flagged for user review (never auto-merged)."
                        ),
                    )
                )
            elif score >= near_dup_threshold:
                findings.append(
                    OverlapFinding(
                        existing_id=existing_id,
                        kind="SIMILARITY_WARNING",
                        similarity_score=score,
                        exact_hash_match=False,
                        auto_merge_allowed=False,
                        allow_duplicate_vectors=True,
                        reason=(
                            f"Cosine similarity {score:.4f} in "
                            f"[{near_dup_threshold:.2f}, {high_sim_threshold:.2f})."
                        ),
                    )
                )

    priority = {"EXACT_DUPLICATE": 0, "NEAR_DUPLICATE": 1, "SIMILARITY_WARNING": 2}
    findings.sort(key=lambda f: (priority[f.kind], -f.similarity_score, f.existing_id))
    return findings


def build_non_destructive_supersession_plan(
    old_unit_ids: Iterable[str],
    new_unit_id: str,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Build a strictly non-destructive supersession plan (zero deletion)."""
    if not new_unit_id or not str(new_unit_id).strip():
        raise ValueError("new_unit_id must be a non-empty identifier.")
    deduped_old: list[str] = []
    seen: set[str] = set()
    for uid in old_unit_ids:
        uid_str = str(uid).strip()
        if not uid_str or uid_str == new_unit_id or uid_str in seen:
            continue
        seen.add(uid_str)
        deduped_old.append(uid_str)

    return {
        "new_state": "HISTORICAL",
        "valid_to": now,
        "superseded_by_unit_id": new_unit_id,
        "delete_count": 0,
        "updates": [
            {
                "unit_id": uid,
                "new_state": "HISTORICAL",
                "valid_to": now,
                "superseded_by_unit_id": new_unit_id,
            }
            for uid in deduped_old
        ],
    }


__all__ = [
    "DEFAULT_HIGH_SIM_THRESHOLD",
    "DEFAULT_NEAR_DUP_THRESHOLD",
    "OverlapFinding",
    "OverlapKind",
    "build_non_destructive_supersession_plan",
    "cosine_similarity",
    "detect_overlaps",
]
