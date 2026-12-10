"""Pooled async HTTP client with bounded concurrency and retry/Retry-After handling."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from app.nvidia.protocols import JitterFn, NowFn, SleepFn
from app.nvidia.schemas import (
    NvidiaAuthError,
    NvidiaProviderError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
)

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _default_jitter(delay: float) -> float:
    return random.uniform(0.0, min(0.25 * delay, 1.0))


def parse_retry_after(
    header_value: str | None,
    *,
    now: datetime | None = None,
    max_delay_seconds: float = 60.0,
) -> float | None:
    """Parse numeric or HTTP-date Retry-After headers into bounded delay seconds."""
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw:
        return None

    try:
        numeric = float(raw)
        if numeric != numeric:  # NaN guard
            return None
        return min(max(0.0, numeric), max_delay_seconds)
    except ValueError:
        pass

    try:
        parsed_dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None

    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=UTC)
    ref_now = now or _utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=UTC)

    delta = (parsed_dt - ref_now).total_seconds()
    return min(max(0.0, delta), max_delay_seconds)


class NvidiaHttpClient:
    """Pooled httpx.AsyncClient wrapper with semaphore concurrency caps and jittered retries."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://integrate.api.nvidia.com/v1",
        max_concurrent_requests: int = 2,
        max_retries: int = 3,
        timeout_seconds: float = 60.0,
        base_retry_delay_seconds: float = 0.5,
        max_retry_delay_seconds: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: SleepFn | None = None,
        now_fn: NowFn | None = None,
        jitter_fn: JitterFn | None = None,
    ) -> None:
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be >= 1")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")

        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._max_concurrent = max_concurrent_requests
        self._max_retries = max_retries
        self._timeout_seconds = timeout_seconds
        self._base_retry_delay_seconds = base_retry_delay_seconds
        self._max_retry_delay_seconds = max_retry_delay_seconds
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)

        self._client = http_client
        self._owns_client = http_client is None
        self._sleep_fn: SleepFn = sleep_fn or asyncio.sleep
        self._now_fn: NowFn = now_fn or _utc_now
        self._jitter_fn: JitterFn = jitter_fn or _default_jitter

    async def __aenter__(self) -> NvidiaHttpClient:
        self._ensure_client()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            pool_max = max(10, self._max_concurrent * 4)
            keepalive_max = max(5, self._max_concurrent * 2)
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout_seconds),
                limits=httpx.Limits(
                    max_connections=pool_max,
                    max_keepalive_connections=keepalive_max,
                ),
            )
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def _resolve_url(self, url_or_path: str) -> str:
        if url_or_path.startswith("http://") or url_or_path.startswith("https://"):
            return url_or_path
        return f"{self._base_url}/{url_or_path.lstrip('/')}"

    def _build_headers(self) -> dict[str, str]:
        if not self._api_key:
            raise NvidiaAuthError("NVIDIA_API_KEY is not configured.")
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _compute_backoff(self, attempt: int, retry_after_header: str | None = None) -> float:
        parsed_retry_after = parse_retry_after(
            retry_after_header,
            now=self._now_fn(),
            max_delay_seconds=self._max_retry_delay_seconds,
        )
        if parsed_retry_after is not None:
            return min(parsed_retry_after + max(0.0, self._jitter_fn(parsed_retry_after)), self._max_retry_delay_seconds)

        exp_delay = min(
            self._base_retry_delay_seconds * (2**attempt),
            self._max_retry_delay_seconds,
        )
        jitter = max(0.0, self._jitter_fn(exp_delay))
        return min(exp_delay + jitter, self._max_retry_delay_seconds)

    def _raise_for_status_error(self, status_code: int, retry_after: str | None) -> None:
        if status_code in (401, 403):
            raise NvidiaAuthError(
                f"NVIDIA API authentication failed (HTTP {status_code}).",
                status_code=status_code,
            )
        if status_code == 429:
            raise NvidiaRateLimitError(
                "NVIDIA API rate limit exceeded (HTTP 429).",
                status_code=429,
                retry_after_seconds=parse_retry_after(
                    retry_after,
                    now=self._now_fn(),
                    max_delay_seconds=self._max_retry_delay_seconds,
                ),
            )
        if status_code >= 500:
            raise NvidiaUpstreamError(
                f"NVIDIA API upstream error (HTTP {status_code}).",
                status_code=status_code,
                retryable=True,
            )
        raise NvidiaProviderError(
            f"NVIDIA API request rejected (HTTP {status_code}).",
            status_code=status_code,
            retryable=False,
        )

    async def post_json(
        self,
        url_or_path: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute a JSON POST request with bounded concurrency and retry/Retry-After."""
        url = self._resolve_url(url_or_path)
        headers = self._build_headers()
        client = self._ensure_client()

        for attempt in range(self._max_retries + 1):
            try:
                async with self._semaphore:
                    response = await client.post(url, headers=headers, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < self._max_retries:
                    delay = self._compute_backoff(attempt)
                    logger.warning(
                        "NVIDIA transport/timeout on %s (attempt %d/%d); retrying in %.2fs (%s)",
                        url,
                        attempt + 1,
                        self._max_retries + 1,
                        delay,
                        type(exc).__name__,
                    )
                    await self._sleep_fn(delay)
                    continue
                raise NvidiaUpstreamError(
                    f"NVIDIA API transport error after {self._max_retries + 1} attempts: {type(exc).__name__}",
                    retryable=True,
                ) from exc

            status_code = response.status_code
            retry_after_header = response.headers.get("Retry-After")

            if status_code == 429 or status_code >= 500:
                if attempt < self._max_retries:
                    delay = self._compute_backoff(attempt, retry_after_header)
                    logger.warning(
                        "NVIDIA HTTP %d on %s (attempt %d/%d); retrying in %.2fs",
                        status_code,
                        url,
                        attempt + 1,
                        self._max_retries + 1,
                        delay,
                    )
                    await self._sleep_fn(delay)
                    continue
                self._raise_for_status_error(status_code, retry_after_header)

            if status_code >= 400:
                self._raise_for_status_error(status_code, retry_after_header)

            try:
                data = response.json()
            except ValueError as exc:
                raise NvidiaUpstreamError(
                    "NVIDIA API returned invalid JSON payload.",
                    status_code=status_code,
                    retryable=True,
                ) from exc

            if not isinstance(data, dict):
                raise NvidiaUpstreamError(
                    "NVIDIA API returned unexpected non-object JSON.",
                    status_code=status_code,
                    retryable=True,
                )
            return data

        raise NvidiaUpstreamError("NVIDIA API retry loop exhausted unexpectedly.")

    async def stream_sse_events(
        self,
        url_or_path: str,
        payload: dict[str, Any],
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream SSE JSON events with pre-stream retries and cancellation-safe cleanup."""
        url = self._resolve_url(url_or_path)
        headers = self._build_headers()
        headers["Accept"] = "text/event-stream"
        client = self._ensure_client()

        for attempt in range(self._max_retries + 1):
            await self._semaphore.acquire()
            acquired = True
            response_ctx = client.stream("POST", url, headers=headers, json=payload)
            entered = False

            def _release_semaphore() -> None:
                nonlocal acquired
                if acquired:
                    self._semaphore.release()
                    acquired = False

            try:
                response = await response_ctx.__aenter__()
                entered = True
                status_code = response.status_code
                retry_after_header = response.headers.get("Retry-After")

                if status_code == 429 or status_code >= 500:
                    await response_ctx.__aexit__(None, None, None)
                    entered = False
                    _release_semaphore()

                    if attempt < self._max_retries:
                        delay = self._compute_backoff(attempt, retry_after_header)
                        logger.warning(
                            "NVIDIA stream HTTP %d on %s (attempt %d/%d); retrying in %.2fs",
                            status_code,
                            url,
                            attempt + 1,
                            self._max_retries + 1,
                            delay,
                        )
                        await self._sleep_fn(delay)
                        continue
                    self._raise_for_status_error(status_code, retry_after_header)

                if status_code >= 400:
                    await response_ctx.__aexit__(None, None, None)
                    entered = False
                    _release_semaphore()
                    self._raise_for_status_error(status_code, retry_after_header)

                async for raw_line in response.aiter_lines():
                    line = raw_line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_part = line[5:].strip()
                    if data_part == "[DONE]":
                        return
                    try:
                        event = json.loads(data_part)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(event, dict):
                        yield event
                return

            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if entered:
                    await response_ctx.__aexit__(type(exc), exc, exc.__traceback__)
                    entered = False
                _release_semaphore()
                if attempt < self._max_retries:
                    delay = self._compute_backoff(attempt)
                    logger.warning(
                        "NVIDIA stream transport error on %s (attempt %d/%d); retrying in %.2fs (%s)",
                        url,
                        attempt + 1,
                        self._max_retries + 1,
                        delay,
                        type(exc).__name__,
                    )
                    await self._sleep_fn(delay)
                    continue
                raise NvidiaUpstreamError(
                    f"NVIDIA stream error after {self._max_retries + 1} attempts: {type(exc).__name__}",
                    retryable=True,
                ) from exc
            finally:
                if entered:
                    await response_ctx.__aexit__(None, None, None)
                    entered = False
                _release_semaphore()
