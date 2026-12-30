"""NVIDIA NIM Reranker adapter preserving raw logits and sigmoid [0, 1] scores."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import NvidiaUpstreamError, RerankResult, sigmoid


def _parse_finite_float(raw_value: object) -> float:
    if isinstance(raw_value, bool):
        raise NvidiaUpstreamError(
            "NVIDIA rerank score must be numeric, not boolean.",
            retryable=False,
            code="RERANK_INVALID_SCORE",
        )
    try:
        value = float(raw_value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise NvidiaUpstreamError(
            "NVIDIA rerank returned non-numeric score.",
            retryable=False,
            code="RERANK_INVALID_SCORE",
        ) from exc
    if not math.isfinite(value):
        raise NvidiaUpstreamError(
            "NVIDIA rerank returned non-finite score (NaN or Inf).",
            retryable=False,
            code="RERANK_INVALID_SCORE",
        )
    return value


class NvidiaRerankAdapter:
    """RerankModel adapter for NVIDIA NIM reranking endpoint."""

    def __init__(
        self,
        client: NvidiaHttpClient,
        *,
        rerank_url: str = "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-1b/reranking",
        default_model: str = "nvidia/nemotron-3.5-rerank-1b",
        score_format: Literal["auto", "logit", "probability"] = "logit",
    ) -> None:
        if score_format not in ("auto", "logit", "probability"):
            raise ValueError(f"Unsupported rerank score_format: {score_format!r}")
        self._client = client
        self._rerank_url = rerank_url
        self._default_model = default_model
        self._score_format: Literal["auto", "logit", "probability"] = score_format

    @property
    def score_format(self) -> Literal["auto", "logit", "probability"]:
        return self._score_format

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        """Rerank passages against query, preserving raw logit and sigmoid normalized score."""
        if not passages:
            return []

        resolved_model = model or self._default_model
        payload = {
            "model": resolved_model,
            "query": {"text": query},
            "passages": [{"text": text} for text in passages],
            "truncate": "END",
        }
        response_data = await self._client.post_json(self._rerank_url, payload)
        rankings = response_data.get("rankings")
        if rankings is None:
            rankings = response_data.get("results")
        if not isinstance(rankings, list):
            raise NvidiaUpstreamError(
                "NVIDIA rerank response missing 'rankings' list.",
                retryable=True,
            )

        parsed_entries: list[tuple[int, float, bool]] = []
        seen_indices: set[int] = set()
        for item in rankings:
            if not isinstance(item, dict) or "index" not in item:
                raise NvidiaUpstreamError(
                    "NVIDIA rerank ranking entry missing 'index'.",
                    retryable=True,
                )
            raw_idx = item["index"]
            if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
                raise NvidiaUpstreamError(
                    f"NVIDIA rerank passage index must be an integer, got {raw_idx!r}.",
                    retryable=True,
                )
            idx = raw_idx
            if idx < 0 or idx >= len(passages):
                raise NvidiaUpstreamError(
                    f"NVIDIA rerank returned out-of-range passage index {idx}.",
                    retryable=True,
                )
            if idx in seen_indices:
                raise NvidiaUpstreamError(
                    f"NVIDIA rerank returned duplicate passage index {idx}.",
                    retryable=True,
                )
            seen_indices.add(idx)

            has_logit = "logit" in item and item["logit"] is not None
            has_score = "score" in item and item["score"] is not None
            if not has_logit and not has_score:
                raise NvidiaUpstreamError(
                    "NVIDIA rerank ranking entry missing 'logit'/'score'.",
                    retryable=True,
                )

            if self._score_format == "probability":
                raw_val = item["score"] if has_score else item["logit"]
                is_documented_logit = False
            else:
                raw_val = item["logit"] if has_logit else item["score"]
                is_documented_logit = has_logit

            raw_score = _parse_finite_float(raw_val)
            parsed_entries.append((idx, raw_score, is_documented_logit))

        any_logit_evidence = any(
            is_logit or raw_score < 0.0 or raw_score > 1.0
            for _, raw_score, is_logit in parsed_entries
        )
        if self._score_format == "probability":
            effective_kind: Literal["logit", "probability"] = "probability"
        elif self._score_format == "logit" and any_logit_evidence:
            effective_kind = "logit"
        elif self._score_format == "auto":
            effective_kind = "logit" if any_logit_evidence else "probability"
        else:
            # Avoid applying sigmoid() to bare probability "score" values in [0, 1]
            # (which would inflate 0.02 -> 0.505!).
            effective_kind = "probability"

        results: list[RerankResult] = []
        for idx, raw_score, _ in parsed_entries:
            if effective_kind == "probability":
                if raw_score < 0.0 or raw_score > 1.0:
                    raise NvidiaUpstreamError(
                        f"NVIDIA rerank probability score {raw_score} is outside [0.0, 1.0].",
                        retryable=False,
                        code="RERANK_INVALID_SCORE",
                    )
                normalized_score = raw_score
            else:
                normalized_score = sigmoid(raw_score)

            results.append(
                RerankResult(
                    index=idx,
                    text=passages[idx],
                    raw_score=raw_score,
                    score=normalized_score,
                    raw_score_kind=effective_kind,
                )
            )

        results.sort(key=lambda r: (-r.raw_score, r.index))
        if top_n is not None and top_n >= 0:
            return results[:top_n]
        return results
