"""NVIDIA NIM Reranker adapter preserving raw logits and sigmoid [0, 1] scores."""

from __future__ import annotations

from collections.abc import Sequence

from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import NvidiaUpstreamError, RerankResult, sigmoid


class NvidiaRerankAdapter:
    """RerankModel adapter for NVIDIA NIM reranking endpoint."""

    def __init__(
        self,
        client: NvidiaHttpClient,
        *,
        rerank_url: str = "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-1b/reranking",
        default_model: str = "nvidia/nemotron-3.5-rerank-1b",
    ) -> None:
        self._client = client
        self._rerank_url = rerank_url
        self._default_model = default_model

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

        results: list[RerankResult] = []
        for item in rankings:
            if not isinstance(item, dict) or "index" not in item:
                raise NvidiaUpstreamError(
                    "NVIDIA rerank ranking entry missing 'index'.",
                    retryable=True,
                )
            idx = int(item["index"])
            if idx < 0 or idx >= len(passages):
                raise NvidiaUpstreamError(
                    f"NVIDIA rerank returned out-of-range passage index {idx}.",
                    retryable=True,
                )

            if "logit" in item:
                raw_score = float(item["logit"])
            elif "score" in item:
                raw_score = float(item["score"])
            else:
                raise NvidiaUpstreamError(
                    "NVIDIA rerank ranking entry missing 'logit'/'score'.",
                    retryable=True,
                )

            results.append(
                RerankResult(
                    index=idx,
                    text=passages[idx],
                    raw_score=raw_score,
                    score=sigmoid(raw_score),
                )
            )

        results.sort(key=lambda r: r.raw_score, reverse=True)
        if top_n is not None and top_n >= 0:
            return results[:top_n]
        return results
