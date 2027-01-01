"""Modal self-hosted Qwen3 adapters for embeddings and passage reranking."""

from __future__ import annotations

import asyncio
import logging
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

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = frozenset({408, 500, 502, 503, 504})


def _parse_finite_float(raw_value: object, *, label: str, code: str) -> float:
    if isinstance(raw_value, bool):
        raise NvidiaUpstreamError(
            f"Modal Qwen3 {label} must be numeric, not boolean.",
            retryable=False,
            code=code,
        )
    try:
        value = float(raw_value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise NvidiaUpstreamError(
            f"Modal Qwen3 {label} returned non-numeric value.",
            retryable=False,
            code=code,
        ) from exc
    if not math.isfinite(value):
        raise NvidiaUpstreamError(
            f"Modal Qwen3 {label} returned non-finite float (NaN or Inf).",
            retryable=False,
            code=code,
        )
    return value


def _parse_index(raw_index: object, count: int, *, code: str) -> int:
    if isinstance(raw_index, bool) or not isinstance(raw_index, int):
        raise NvidiaUpstreamError(
            f"Modal Qwen3 index must be an integer, got {raw_index!r}.",
            retryable=True,
            code=code,
        )
    if raw_index < 0 or raw_index >= count:
        raise NvidiaUpstreamError(
            f"Modal Qwen3 returned out-of-range index {raw_index}.",
            retryable=True,
            code=code,
        )
    return raw_index


def _parse_retry_after(raw_value: str | None, fallback: float) -> float:
    if not raw_value:
        return fallback
    try:
        return min(5.0, max(0.1, float(raw_value)))
    except ValueError:
        return fallback


class ModalQwen3HttpClient:
    """Pooled async HTTP client for Modal self-hosted Qwen3 REST endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_seconds: float = 150.0,
        max_concurrent_requests: int = 4,
        max_retries: int = 2,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned_url = base_url.strip().rstrip("/")
        cleaned_key = api_key.strip()
        if not cleaned_url:
            raise ValueError("Modal Qwen3 base_url must be non-empty when using modal-qwen3 provider.")
        if not cleaned_key:
            raise ValueError("Modal Qwen3 api_key must be non-empty when using modal-qwen3 provider.")
        if timeout_seconds <= 0.0:
            raise ValueError("timeout_seconds must be > 0.")
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be >= 1.")

        self._base_url = cleaned_url
        self._api_key = cleaned_key
        self._timeout_seconds = float(timeout_seconds)
        self._max_retries = max(0, int(max_retries))
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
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

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    async def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        """POST JSON payload to a Modal Qwen3 endpoint with bounded retries and error taxonomy."""
        url = f"{self._base_url}/{path.lstrip('/')}"
        headers = self._headers()
        effective_retries = self._max_retries if max_retries is None else max(0, int(max_retries))
        request_timeout = (
            httpx.Timeout(float(timeout_seconds))
            if timeout_seconds is not None
            else httpx.Timeout(self._timeout_seconds)
        )

        response: httpx.Response | None = None
        for attempt in range(effective_retries + 1):
            async with self._semaphore:
                try:
                    response = await self._client.post(
                        url,
                        headers=headers,
                        json=payload,
                        timeout=request_timeout,
                    )
                except httpx.HTTPError as exc:
                    err = NvidiaUpstreamError(
                        f"Modal Qwen3 transport error: {exc.__class__.__name__}",
                        retryable=True,
                        code="MODAL_TRANSPORT_ERROR",
                    )
                    if attempt < effective_retries:
                        await asyncio.sleep(min(2.0, 0.35 * (2**attempt)))
                        continue
                    raise err from exc

            status = response.status_code
            if status in (401, 403):
                raise NvidiaAuthError(
                    f"Modal Qwen3 authentication/authorization failed (HTTP {status}).",
                    status_code=status,
                )
            if status == 429:
                delay = _parse_retry_after(
                    response.headers.get("retry-after"),
                    fallback=0.5 * (2**attempt),
                )
                err_429 = NvidiaRateLimitError(
                    "Modal Qwen3 rate limit reached (HTTP 429).",
                    status_code=429,
                    retry_after_seconds=delay,
                )
                if attempt < effective_retries:
                    await asyncio.sleep(delay)
                    continue
                raise err_429
            if status >= 400:
                retryable = status in _RETRYABLE_STATUS_CODES
                err_http = NvidiaUpstreamError(
                    f"Modal Qwen3 returned HTTP {status}.",
                    status_code=status,
                    retryable=retryable,
                    code="MODAL_UPSTREAM_ERROR",
                )
                if retryable and attempt < effective_retries:
                    await asyncio.sleep(min(2.0, 0.35 * (2**attempt)))
                    continue
                raise err_http
            break

        assert response is not None
        try:
            body = response.json()
        except ValueError as exc:
            raise NvidiaUpstreamError(
                "Modal Qwen3 returned invalid JSON.",
                retryable=True,
                code="MODAL_INVALID_JSON",
            ) from exc
        if not isinstance(body, dict):
            raise NvidiaUpstreamError(
                "Modal Qwen3 response body must be a JSON object.",
                retryable=True,
                code="MODAL_INVALID_RESPONSE",
            )
        return body

    async def post_warm(
        self,
        path: str = "/warm",
        *,
        timeout_seconds: float = 90.0,
    ) -> bool:
        """Send a lightweight POST /warm request accepting any 2xx response."""
        url = f"{self._base_url}/{path.lstrip('/')}"
        async with self._semaphore:
            response = await self._client.post(
                url,
                headers=self._headers(),
                json={},
                timeout=httpx.Timeout(float(timeout_seconds)),
            )
        return 200 <= response.status_code < 300


class ModalEmbeddingAdapter:
    """EmbeddingModel adapter for Modal self-hosted Qwen3 embedding service."""

    MAX_BATCH_SIZE = 100

    def __init__(
        self,
        client: ModalQwen3HttpClient,
        *,
        default_model: str = "Qwen/Qwen3-Embedding-4B",
        expected_dimension: int = 1024,
        batch_size: int = 32,
        query_instruction: str = (
            "Given a search query, retrieve relevant passages that answer the query"
        ),
    ) -> None:
        if batch_size < 1 or batch_size > self.MAX_BATCH_SIZE:
            raise ValueError(f"batch_size must be between 1 and {self.MAX_BATCH_SIZE}.")
        if expected_dimension < 1:
            raise ValueError("expected_dimension must be >= 1.")

        self._client = client
        self._default_model = default_model
        self._expected_dimension = int(expected_dimension)
        self._batch_size = int(batch_size)
        self._query_instruction = query_instruction.strip()

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        """Embed texts in bounded batches, sorting by index and validating every vector."""
        if input_type not in ("passage", "query"):
            raise ValueError("input_type must be 'passage' or 'query'.")
        if not texts:
            return []

        resolved_model = (model or self._default_model).strip()
        all_vectors: list[list[float]] = []

        for start in range(0, len(texts), self._batch_size):
            batch = [str(t) for t in texts[start : start + self._batch_size]]
            if any(not item.strip() for item in batch):
                raise ValueError("Cannot embed empty or whitespace-only text.")

            payload: dict[str, Any] = {
                "model": resolved_model,
                "input": batch,
                "input_type": input_type,
                "dimensions": self._expected_dimension,
                "encoding_format": "float",
                "truncate": True,
            }
            if input_type == "query" and self._query_instruction:
                payload["instruction"] = self._query_instruction

            body = await self._client.post_json("/v1/embeddings", payload)
            data = body.get("data")
            if not isinstance(data, list) or len(data) != len(batch):
                raise NvidiaUpstreamError(
                    f"Modal Qwen3 embeddings returned {len(data) if isinstance(data, list) else 'invalid'} "
                    f"vectors for batch size {len(batch)}.",
                    retryable=True,
                    code="MODAL_EMBEDDING_COUNT_MISMATCH",
                )

            ordered_by_index: dict[int, list[float]] = {}
            for item in data:
                if not isinstance(item, dict) or "index" not in item or "embedding" not in item:
                    raise NvidiaUpstreamError(
                        "Modal Qwen3 embedding entry missing 'index' or 'embedding'.",
                        retryable=True,
                        code="MODAL_INVALID_EMBEDDING",
                    )
                idx = _parse_index(
                    item["index"],
                    len(batch),
                    code="MODAL_EMBEDDING_INVALID_INDEX",
                )
                if idx in ordered_by_index:
                    raise NvidiaUpstreamError(
                        f"Modal Qwen3 embeddings returned duplicate index {idx}.",
                        retryable=True,
                        code="MODAL_EMBEDDING_DUPLICATE_INDEX",
                    )
                raw_vec = item["embedding"]
                if not isinstance(raw_vec, list):
                    raise NvidiaUpstreamError(
                        "Modal Qwen3 embedding vector is not a list.",
                        retryable=True,
                        code="MODAL_INVALID_EMBEDDING",
                    )
                if len(raw_vec) != self._expected_dimension:
                    raise NvidiaUpstreamError(
                        f"Modal Qwen3 embedding dimension mismatch: expected {self._expected_dimension}, "
                        f"got {len(raw_vec)}.",
                        retryable=False,
                        code="EMBEDDING_DIMENSION_MISMATCH",
                    )
                vec = [
                    _parse_finite_float(
                        value,
                        label="embedding value",
                        code="EMBEDDING_INVALID_FLOAT",
                    )
                    for value in raw_vec
                ]
                if not any(value != 0.0 for value in vec):
                    raise NvidiaUpstreamError(
                        "Modal Qwen3 embeddings returned an all-zero vector.",
                        retryable=True,
                        code="EMBEDDING_ZERO_VECTOR",
                    )
                ordered_by_index[idx] = vec

            if len(ordered_by_index) != len(batch):
                raise NvidiaUpstreamError(
                    f"Modal Qwen3 embeddings returned {len(ordered_by_index)} unique indices "
                    f"for batch size {len(batch)}.",
                    retryable=True,
                    code="MODAL_EMBEDDING_INCOMPLETE_RESPONSE",
                )
            for idx in range(len(batch)):
                all_vectors.append(ordered_by_index[idx])

        return all_vectors


class ModalRerankAdapter:
    """RerankModel adapter for Modal self-hosted Qwen3 yes/no logit-diff reranker."""

    DEFAULT_MAX_CANDIDATES = 50

    def __init__(
        self,
        client: ModalQwen3HttpClient,
        *,
        default_model: str = "Qwen/Qwen3-Reranker-0.6B",
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
        query_instruction: str = (
            "Given a web search query, retrieve relevant passages that answer the query"
        ),
        prewarm_timeout_seconds: float = 90.0,
    ) -> None:
        if max_candidates < 1:
            raise ValueError("max_candidates must be >= 1.")
        if prewarm_timeout_seconds <= 0.0:
            raise ValueError("prewarm_timeout_seconds must be > 0.")

        self._client = client
        self._default_model = default_model
        self._max_candidates = int(max_candidates)
        self._query_instruction = query_instruction.strip()
        self._prewarm_timeout_seconds = float(prewarm_timeout_seconds)

    @property
    def score_format(self) -> Literal["logit"]:
        return "logit"

    @property
    def max_candidates(self) -> int:
        return self._max_candidates

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        """Rerank <= max_candidates passages, ranking strictly by (-raw_score, index)."""
        if not passages:
            return []
        if len(passages) > self._max_candidates:
            raise ValueError(
                f"Modal Qwen3 rerank received {len(passages)} passages, "
                f"exceeding max_candidates={self._max_candidates}."
            )

        resolved_model = (model or self._default_model).strip()
        # Omit top_n from HTTP payload so we always receive and validate complete 0..N-1 scores,
        # rank strictly by (-raw_score, index), and apply top_n locally.
        payload: dict[str, Any] = {
            "model": resolved_model,
            "query": query,
            "documents": [{"id": str(i), "text": str(text)} for i, text in enumerate(passages)],
            "truncate": True,
        }
        if self._query_instruction:
            payload["instruction"] = self._query_instruction

        body = await self._client.post_json("/v1/rerank", payload)
        entries = body.get("results")
        if not isinstance(entries, list):
            raise NvidiaUpstreamError(
                "Modal Qwen3 rerank response missing 'results' list.",
                retryable=True,
                code="MODAL_RERANK_INVALID_RESPONSE",
            )

        seen_indices: set[int] = set()
        ranked: list[RerankResult] = []
        for item in entries:
            if (
                not isinstance(item, dict)
                or "index" not in item
                or "raw_score" not in item
                or "probability" not in item
            ):
                raise NvidiaUpstreamError(
                    "Modal Qwen3 rerank entry missing 'index', 'raw_score', or 'probability'.",
                    retryable=True,
                    code="MODAL_RERANK_INVALID_ENTRY",
                )
            idx = _parse_index(
                item["index"],
                len(passages),
                code="MODAL_RERANK_INVALID_INDEX",
            )
            if idx in seen_indices:
                raise NvidiaUpstreamError(
                    f"Modal Qwen3 rerank returned duplicate index {idx}.",
                    retryable=True,
                    code="MODAL_RERANK_DUPLICATE_INDEX",
                )
            seen_indices.add(idx)

            raw_score = _parse_finite_float(
                item["raw_score"],
                label="rerank raw_score",
                code="MODAL_RERANK_INVALID_RAW_SCORE",
            )
            probability = _parse_finite_float(
                item["probability"],
                label="rerank probability",
                code="MODAL_RERANK_INVALID_PROBABILITY",
            )
            if probability < 0.0 or probability > 1.0:
                raise NvidiaUpstreamError(
                    f"Modal Qwen3 rerank probability {probability} outside [0.0, 1.0].",
                    retryable=False,
                    code="MODAL_RERANK_PROBABILITY_OUT_OF_RANGE",
                )
            ranked.append(
                RerankResult(
                    index=idx,
                    text=passages[idx],
                    raw_score=raw_score,
                    score=probability,
                    raw_score_kind="logit",
                )
            )

        if len(seen_indices) != len(passages):
            raise NvidiaUpstreamError(
                f"Modal Qwen3 rerank returned {len(seen_indices)} unique indices "
                f"for {len(passages)} passages.",
                retryable=True,
                code="MODAL_RERANK_INCOMPLETE_RESPONSE",
            )

        ranked.sort(key=lambda r: (-r.raw_score, r.index))
        if top_n is not None:
            ranked = ranked[: max(0, int(top_n))]
        return ranked

    async def prewarm(self, *, timeout_seconds: float | None = None) -> bool:
        """Send POST /warm without fabricated documents; returns False on any failure."""
        resolved_timeout = (
            self._prewarm_timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        )
        if resolved_timeout <= 0.0:
            return False
        try:
            ok = await self._client.post_warm("/warm", timeout_seconds=resolved_timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Modal Qwen3 reranker prewarm failed (%s).", exc.__class__.__name__)
            return False
        if not ok:
            logger.warning("Modal Qwen3 reranker prewarm returned non-2xx status.")
            return False
        return True
