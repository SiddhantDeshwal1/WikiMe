"""Cloudflare Workers AI adapters for embeddings and passage reranking."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from types import TracebackType
from typing import Any, Literal, Self

import httpx

from app.nvidia.schemas import (
    NvidiaAuthError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
    RerankResult,
)


def _parse_finite_float(raw_value: object, *, label: str, code: str) -> float:
    if isinstance(raw_value, bool):
        raise NvidiaUpstreamError(
            f"Cloudflare {label} must be numeric, not boolean.",
            retryable=False,
            code=code,
        )
    try:
        value = float(raw_value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise NvidiaUpstreamError(
            f"Cloudflare {label} returned non-numeric value.",
            retryable=False,
            code=code,
        ) from exc
    if not math.isfinite(value):
        raise NvidiaUpstreamError(
            f"Cloudflare {label} returned non-finite float (NaN or Inf).",
            retryable=False,
            code=code,
        )
    return value


class CloudflareHttpClient:
    """Pooled async client for Cloudflare Workers AI REST inference."""

    def __init__(
        self,
        *,
        account_id: str,
        api_token: str,
        base_url: str = "https://api.cloudflare.com/client/v4",
        timeout_seconds: float = 30.0,
        max_concurrent_requests: int = 4,
        max_retries: int = 2,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not account_id.strip():
            raise ValueError("CLOUDFLARE_ACCOUNT_ID must be non-empty when using Cloudflare provider.")
        if not api_token.strip():
            raise ValueError("CLOUDFLARE_API_TOKEN must be non-empty when using Cloudflare provider.")
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be >= 1")

        self._account_id = account_id.strip()
        self._api_token = api_token.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, int(max_retries))
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    async def run_model(self, model: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST JSON to /accounts/{account_id}/ai/run/{model} with error taxonomy mapping."""
        cleaned_model = model.strip()
        if not cleaned_model:
            raise ValueError("Cloudflare model ID must be non-empty.")
        url = f"{self._base_url}/accounts/{self._account_id}/ai/run/{cleaned_model}"
        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }
        last_error: NvidiaUpstreamError | None = None
        for attempt in range(self._max_retries + 1):
            async with self._semaphore:
                try:
                    response = await self._client.post(url, headers=headers, json=payload)
                except httpx.HTTPError as exc:
                    last_error = NvidiaUpstreamError(
                        f"Cloudflare transport error: {exc.__class__.__name__}",
                        retryable=True,
                        code="CLOUDFLARE_TRANSPORT_ERROR",
                    )
                    if attempt < self._max_retries:
                        await asyncio.sleep(min(2.0, 0.35 * (2**attempt)))
                        continue
                    raise last_error from exc

            status = response.status_code
            if status in (401, 403):
                raise NvidiaAuthError(
                    f"Cloudflare authentication/authorization failed (HTTP {status}).",
                    status_code=status,
                )
            if status == 429:
                last_error = NvidiaRateLimitError(
                    "Cloudflare Workers AI rate limit or daily neuron quota reached (HTTP 429).",
                    status_code=429,
                )
                if attempt < self._max_retries:
                    raw_retry = response.headers.get("retry-after", "")
                    delay = 0.5 * (2**attempt)
                    try:
                        delay = min(5.0, max(0.1, float(raw_retry)))
                    except ValueError:
                        pass
                    await asyncio.sleep(delay)
                    continue
                raise last_error
            if status >= 400:
                retryable = status >= 500 or status == 408
                last_error = NvidiaUpstreamError(
                    f"Cloudflare Workers AI returned HTTP {status}.",
                    status_code=status,
                    retryable=retryable,
                    code="CLOUDFLARE_UPSTREAM_ERROR",
                )
                if retryable and attempt < self._max_retries:
                    await asyncio.sleep(min(2.0, 0.35 * (2**attempt)))
                    continue
                raise last_error
            break

        try:
            body = response.json()
        except ValueError as exc:
            raise NvidiaUpstreamError(
                "Cloudflare Workers AI returned invalid JSON.",
                retryable=True,
                code="CLOUDFLARE_INVALID_JSON",
            ) from exc

        if not isinstance(body, dict) or not body.get("success", False):
            raise NvidiaUpstreamError(
                "Cloudflare Workers AI response indicated failure.",
                retryable=True,
                code="CLOUDFLARE_RESPONSE_FAILURE",
            )
        result = body.get("result")
        if not isinstance(result, dict):
            raise NvidiaUpstreamError(
                "Cloudflare Workers AI response missing 'result' object.",
                retryable=True,
                code="CLOUDFLARE_INVALID_RESPONSE",
            )
        return result


class CloudflareEmbeddingAdapter:
    """EmbeddingModel adapter for Cloudflare Workers AI (@cf/baai/bge-m3)."""

    MAX_BATCH_SIZE = 32

    def __init__(
        self,
        client: CloudflareHttpClient,
        *,
        default_model: str = "@cf/baai/bge-m3",
        expected_dimension: int = 1024,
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
        """Embed texts in batches <= 32, validating exact dimension and finite floats."""
        if input_type not in ("passage", "query"):
            raise ValueError("input_type must be 'passage' or 'query'")
        if not texts:
            return []

        resolved_model = model or self._default_model
        all_vectors: list[list[float]] = []

        for start in range(0, len(texts), self._batch_size):
            batch = [str(t) for t in texts[start : start + self._batch_size]]
            if any(not item.strip() for item in batch):
                raise ValueError("Cannot embed empty or whitespace-only text.")
            result = await self._client.run_model(resolved_model, {"text": batch})
            data = result.get("data")
            if not isinstance(data, list) or len(data) != len(batch):
                raise NvidiaUpstreamError(
                    f"Cloudflare embeddings returned {len(data) if isinstance(data, list) else 'invalid'} "
                    f"vectors for batch size {len(batch)}.",
                    retryable=True,
                    code="CLOUDFLARE_EMBEDDING_COUNT_MISMATCH",
                )
            for raw_vec in data:
                if not isinstance(raw_vec, list):
                    raise NvidiaUpstreamError(
                        "Cloudflare embedding entry is not a list.",
                        retryable=True,
                        code="CLOUDFLARE_INVALID_EMBEDDING",
                    )
                if len(raw_vec) != self._expected_dimension:
                    raise NvidiaUpstreamError(
                        f"Cloudflare embedding dimension mismatch: expected {self._expected_dimension}, "
                        f"got {len(raw_vec)}.",
                        retryable=False,
                        code="EMBEDDING_DIMENSION_MISMATCH",
                    )
                vec = [
                    _parse_finite_float(v, label="embedding value", code="EMBEDDING_INVALID_FLOAT")
                    for v in raw_vec
                ]
                if not any(v != 0.0 for v in vec):
                    raise NvidiaUpstreamError(
                        "Cloudflare embeddings returned an all-zero vector.",
                        retryable=True,
                        code="EMBEDDING_ZERO_VECTOR",
                    )
                all_vectors.append(vec)

        return all_vectors


def _parse_passage_index(raw_id: object, passage_count: int) -> int:
    if isinstance(raw_id, bool):
        raise NvidiaUpstreamError(
            "Cloudflare rerank passage id must be an integer, not boolean.",
            retryable=True,
            code="CLOUDFLARE_RERANK_INVALID_ID",
        )
    if isinstance(raw_id, int):
        idx = raw_id
    elif isinstance(raw_id, str) and raw_id.isascii() and raw_id.isdigit():
        idx = int(raw_id)
    else:
        raise NvidiaUpstreamError(
            f"Cloudflare rerank passage id is not a valid non-negative integer: {raw_id!r}.",
            retryable=True,
            code="CLOUDFLARE_RERANK_INVALID_ID",
        )
    if idx < 0 or idx >= passage_count:
        raise NvidiaUpstreamError(
            f"Cloudflare rerank returned out-of-range passage index {idx}.",
            retryable=True,
            code="CLOUDFLARE_RERANK_INDEX_OUT_OF_RANGE",
        )
    return idx


class CloudflareRerankAdapter:
    """RerankModel adapter for Cloudflare Workers AI (@cf/baai/bge-reranker-base)."""

    MAX_BATCH_SIZE = 40
    MAX_CONTEXT_CHARS = 1800

    def __init__(
        self,
        client: CloudflareHttpClient,
        *,
        default_model: str = "@cf/baai/bge-reranker-base",
        batch_size: int = 40,
        score_format: Literal["auto", "probability", "logit"] = "probability",
    ) -> None:
        if batch_size < 1 or batch_size > self.MAX_BATCH_SIZE:
            raise ValueError(f"batch_size must be between 1 and {self.MAX_BATCH_SIZE}")
        self._client = client
        self._default_model = default_model
        self._batch_size = batch_size
        self._score_format = score_format

    @property
    def score_format(self) -> Literal["probability"]:
        return "probability"

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        """Rerank passages in bounded batches via Cloudflare Workers AI returning [0, 1] scores."""
        if not passages:
            return []

        resolved_model = model or self._default_model
        ranked: list[RerankResult] = []
        for start in range(0, len(passages), self._batch_size):
            batch = list(passages[start : start + self._batch_size])
            payload = {
                "query": query,
                "contexts": [{"text": str(text)[: self.MAX_CONTEXT_CHARS]} for text in batch],
            }
            result = await self._client.run_model(resolved_model, payload)
            entries = result.get("response")
            if not isinstance(entries, list):
                raise NvidiaUpstreamError(
                    "Cloudflare rerank response missing 'response' list.",
                    retryable=True,
                    code="CLOUDFLARE_RERANK_INVALID_RESPONSE",
                )

            seen_ids: set[int] = set()
            parsed_batch: list[tuple[int, float]] = []
            for item in entries:
                if not isinstance(item, dict) or "id" not in item or "score" not in item:
                    raise NvidiaUpstreamError(
                        "Cloudflare rerank entry missing 'id' or 'score'.",
                        retryable=True,
                        code="CLOUDFLARE_RERANK_INVALID_ENTRY",
                    )
                local_idx = _parse_passage_index(item["id"], len(batch))
                if local_idx in seen_ids:
                    raise NvidiaUpstreamError(
                        f"Cloudflare rerank returned duplicate passage id {local_idx}.",
                        retryable=True,
                        code="CLOUDFLARE_RERANK_DUPLICATE_ID",
                    )
                seen_ids.add(local_idx)
                raw_score = _parse_finite_float(
                    item["score"],
                    label="rerank score",
                    code="RERANK_INVALID_SCORE",
                )
                parsed_batch.append((local_idx, raw_score))

            if len(seen_ids) != len(batch):
                raise NvidiaUpstreamError(
                    f"Cloudflare rerank returned {len(seen_ids)} unique ids for {len(batch)} passages.",
                    retryable=True,
                    code="CLOUDFLARE_RERANK_INCOMPLETE_RESPONSE",
                )

            has_out_of_unit = any(sc < 0.0 or sc > 1.0 for _, sc in parsed_batch)
            if self._score_format == "probability" and has_out_of_unit:
                bad_score = next(sc for _, sc in parsed_batch if sc < 0.0 or sc > 1.0)
                raise NvidiaUpstreamError(
                    f"Cloudflare rerank score {bad_score} outside expected [0.0, 1.0] probability range.",
                    retryable=True,
                    code="RERANK_SCORE_OUT_OF_RANGE",
                )
            use_sigmoid = self._score_format == "logit" or (
                self._score_format == "auto" and has_out_of_unit
            )
            for local_idx, raw_score in parsed_batch:
                global_idx = start + local_idx
                if use_sigmoid:
                    clamped = max(-60.0, min(60.0, raw_score))
                    norm_score = 1.0 / (1.0 + math.exp(-clamped))
                    kind: Literal["logit", "probability"] = "logit"
                else:
                    norm_score = raw_score
                    kind = "probability"
                ranked.append(
                    RerankResult(
                        index=global_idx,
                        text=passages[global_idx],
                        raw_score=raw_score,
                        score=norm_score,
                        raw_score_kind=kind,
                    )
                )

        ranked.sort(key=lambda r: (-r.score, r.index))
        if top_n is not None:
            ranked = ranked[: max(0, top_n)]
        return ranked
