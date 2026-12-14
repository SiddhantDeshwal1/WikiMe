"""NVIDIA NIM Embedding adapter with batching (<=32) and 2048-dim validation."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import NvidiaUpstreamError


class NvidiaEmbeddingAdapter:
    """EmbeddingModel adapter for NVIDIA NIM /v1/embeddings."""

    MAX_BATCH_SIZE = 32

    def __init__(
        self,
        client: NvidiaHttpClient,
        *,
        default_model: str = "nvidia/nemotron-3.5-embed-1b",
        expected_dimension: int = 2048,
        batch_size: int = 32,
    ) -> None:
        if batch_size < 1 or batch_size > self.MAX_BATCH_SIZE:
            raise ValueError(f"batch_size must be between 1 and {self.MAX_BATCH_SIZE}")
        if expected_dimension < 1:
            raise ValueError("expected_dimension must be >= 1")

        self._client = client
        self._default_model = default_model
        self._expected_dimension = expected_dimension
        self._batch_size = batch_size

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        """Embed texts in batches <= 32, verifying exact vector dimensionality."""
        if input_type not in ("passage", "query"):
            raise ValueError("input_type must be 'passage' or 'query'")
        if not texts:
            return []

        resolved_model = model or self._default_model
        all_vectors: list[list[float]] = []

        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            payload = {
                "model": resolved_model,
                "input": batch,
                "input_type": input_type,
                "encoding_format": "float",
                "truncate": "END",
            }
            response_data = await self._client.post_json("embeddings", payload)
            items = response_data.get("data")
            if not isinstance(items, list) or len(items) != len(batch):
                raise NvidiaUpstreamError(
                    f"NVIDIA embeddings returned {len(items) if isinstance(items, list) else 'invalid'} "
                    f"vectors for batch size {len(batch)}.",
                    retryable=True,
                )

            ordered_items = sorted(
                items,
                key=lambda item: int(item.get("index", 0)) if isinstance(item, dict) else 0,
            )
            for item in ordered_items:
                if not isinstance(item, dict) or not isinstance(item.get("embedding"), list):
                    raise NvidiaUpstreamError(
                        "NVIDIA embeddings item missing 'embedding' list.",
                        retryable=True,
                    )
                raw_embedding = item["embedding"]
                if len(raw_embedding) != self._expected_dimension:
                    raise NvidiaUpstreamError(
                        f"NVIDIA embedding dimension mismatch: expected {self._expected_dimension}, got {len(raw_embedding)}.",
                        retryable=False,
                        code="EMBEDDING_DIMENSION_MISMATCH",
                    )
                vec: list[float] = []
                for raw_val in raw_embedding:
                    if isinstance(raw_val, bool):
                        raise NvidiaUpstreamError(
                            "NVIDIA embedding vector contains non-numeric boolean value.",
                            retryable=False,
                            code="EMBEDDING_INVALID_FLOAT",
                        )
                    try:
                        val = float(raw_val)
                    except (TypeError, ValueError) as exc:
                        raise NvidiaUpstreamError(
                            "NVIDIA embedding vector contains non-numeric value.",
                            retryable=False,
                            code="EMBEDDING_INVALID_FLOAT",
                        ) from exc
                    if not math.isfinite(val):
                        raise NvidiaUpstreamError(
                            "NVIDIA embedding vector contains non-finite float (NaN or Inf).",
                            retryable=False,
                            code="EMBEDDING_INVALID_FLOAT",
                        )
                    vec.append(val)
                all_vectors.append(vec)

        return all_vectors
