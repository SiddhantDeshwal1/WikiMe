"""Deterministic overlap threshold rules and content hashing for conflict detection."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum


class OverlapDecisionKind(StrEnum):
    """Deterministic classification produced by OverlapRuleEngine."""

    NONE = "NONE"
    EXACT_HASH_DUPLICATE = "EXACT_HASH_DUPLICATE"
    HIGH_SIMILARITY_OVERLAP = "HIGH_SIMILARITY_OVERLAP"
    MANDATORY_EVALUATION = "MANDATORY_EVALUATION"


class MandatoryConflictKind(StrEnum):
    """Canonical conflict classifications persisted in `conflicts.match_kind`."""

    EXACT_HASH_DUPLICATE = "EXACT_HASH_DUPLICATE"
    MANDATORY_SIMILARITY_DUPLICATE = "MANDATORY_SIMILARITY_DUPLICATE"
    MANDATORY_SIMILARITY_COMPLEMENTARY = "MANDATORY_SIMILARITY_COMPLEMENTARY"
    MANDATORY_SIMILARITY_CONTRADICTION = "MANDATORY_SIMILARITY_CONTRADICTION"


@dataclass(frozen=True, slots=True)
class OverlapRuleEvaluation:
    """Result of applying deterministic similarity and hash thresholds."""

    kind: OverlapDecisionKind
    similarity_score: float
    requires_resolution: bool
    should_warn: bool
    requires_claim_comparison: bool


def normalize_content_for_hash(text: str) -> str:
    """Normalize text by trimming, collapsing whitespace, and case-folding."""
    return " ".join((text or "").strip().split()).casefold()


def compute_normalized_content_hash(text: str) -> str:
    """Return deterministic SHA-256 hex digest of normalized document text."""
    normalized = normalize_content_for_hash(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class OverlapRuleEngine:
    """Pure deterministic RuleEngine separating thresholds from LLM claim evaluation."""

    def __init__(
        self,
        *,
        warning_threshold: float = 0.80,
        mandatory_threshold: float = 0.90,
    ) -> None:
        if not (0.0 <= warning_threshold < mandatory_threshold <= 1.0):
            raise ValueError(
                "Thresholds must satisfy 0.0 <= warning_threshold < mandatory_threshold <= 1.0."
            )
        self._warning_threshold = float(warning_threshold)
        self._mandatory_threshold = float(mandatory_threshold)

    @property
    def warning_threshold(self) -> float:
        return self._warning_threshold

    @property
    def mandatory_threshold(self) -> float:
        return self._mandatory_threshold

    def evaluate(
        self,
        *,
        similarity_score: float,
        incoming_hash: str | None = None,
        existing_hash: str | None = None,
    ) -> OverlapRuleEvaluation:
        """Evaluate overlap severity strictly from normalized hash and cosine score."""
        score = float(similarity_score)
        in_hash = (incoming_hash or "").strip()
        ex_hash = (existing_hash or "").strip()

        if in_hash and ex_hash and in_hash == ex_hash:
            return OverlapRuleEvaluation(
                kind=OverlapDecisionKind.EXACT_HASH_DUPLICATE,
                similarity_score=score,
                requires_resolution=True,
                should_warn=False,
                requires_claim_comparison=False,
            )

        if score >= self._mandatory_threshold:
            return OverlapRuleEvaluation(
                kind=OverlapDecisionKind.MANDATORY_EVALUATION,
                similarity_score=score,
                requires_resolution=True,
                should_warn=False,
                requires_claim_comparison=True,
            )

        if score >= self._warning_threshold:
            return OverlapRuleEvaluation(
                kind=OverlapDecisionKind.HIGH_SIMILARITY_OVERLAP,
                similarity_score=score,
                requires_resolution=False,
                should_warn=True,
                requires_claim_comparison=False,
            )

        return OverlapRuleEvaluation(
            kind=OverlapDecisionKind.NONE,
            similarity_score=score,
            requires_resolution=False,
            should_warn=False,
            requires_claim_comparison=False,
        )
