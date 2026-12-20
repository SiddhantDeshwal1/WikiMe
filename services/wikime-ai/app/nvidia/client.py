"""Pooled async HTTP client with bounded concurrency and retry/Retry-After handling."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Any, Self

import httpx

from app.nvidia.lanes import (
    ProviderLane,
    ProviderLaneLimiter,
    get_active_provider_lane,
    use_provider_lane,
)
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
        if math.isnan(numeric):  # NaN guard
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
        worker_max_concurrent_requests: int | None = None,
        max_retries: int = 3,
        timeout_seconds: float = 60.0,
        base_retry_delay_seconds: float = 0.5,
        max_retry_delay_seconds: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: SleepFn | None = None,
        now_fn: NowFn | None = None,
        jitter_fn: JitterFn | None = None,
        lane_limiter: ProviderLaneLimiter | None = None,
    ) -> None:
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be >= 1")
        if worker_max_concurrent_requests is not None and worker_max_concurrent_requests < 1:
            raise ValueError("worker_max_concurrent_requests must be >= 1")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")

        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._max_concurrent = max_concurrent_requests
        self._worker_max_concurrent = (
            worker_max_concurrent_requests
            if worker_max_concurrent_requests is not None
            else 1
        )
        self._max_retries = max_retries
        self._timeout_seconds = timeout_seconds
        self._base_retry_delay_seconds = base_retry_delay_seconds
        self._max_retry_delay_seconds = max_retry_delay_seconds
        self._lane_limiter = lane_limiter or ProviderLaneLimiter(
            chat_max_concurrent=max_concurrent_requests,
            worker_max_concurrent=self._worker_max_concurrent,
        )
        self._semaphore = self._lane_limiter.semaphore_for("chat")

        self._client = http_client
        self._owns_client = http_client is None
        self._sleep_fn: SleepFn = sleep_fn or asyncio.sleep
        self._now_fn: NowFn = now_fn or _utc_now
        self._jitter_fn: JitterFn = jitter_fn or _default_jitter

    @property
    def lane_limiter(self) -> ProviderLaneLimiter:
        return self._lane_limiter

    async def __aenter__(self) -> Self:
        self._ensure_client()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            total_slots = self._max_concurrent + self._worker_max_concurrent
            pool_max = max(10, total_slots * 4)
            keepalive_max = max(5, total_slots * 2)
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
        if url_or_path.startswith(("http://", "https://")):
            return url_or_path
        return f"{self._base_url}/{url_or_path.lstrip('/')}"

    def _build_headers(self, *, include_content_type: bool = True) -> dict[str, str]:
        if not self._api_key:
            raise NvidiaAuthError("NVIDIA_API_KEY is not configured.")
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        if include_content_type:
            headers["Content-Type"] = "application/json"
        return headers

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

    async def _post_with_retries(
        self,
        url_or_path: str,
        *,
        headers: dict[str, str],
        lane: ProviderLane | None = None,
        json_payload: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a POST request with lane-isolated concurrency and retry/Retry-After."""
        url = self._resolve_url(url_or_path)
        client = self._ensure_client()
        resolved_lane = lane if lane is not None else get_active_provider_lane()

        for attempt in range(self._max_retries + 1):
            try:
                async with self._lane_limiter.acquire_provider_slot(resolved_lane):
                    if json_payload is not None:
                        response = await client.post(url, headers=headers, json=json_payload)
                    else:
                        response = await client.post(url, headers=headers, files=files, data=data)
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

            if status_code == 429:
                self._lane_limiter.observe_throttle(resolved_lane, status_code=status_code)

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

            if status_code == 400:
                lower_body = (response.text or "").lower()
                if "degraded function" in lower_body or "cannot be invoked" in lower_body:
                    raise NvidiaUpstreamError(
                        "NVIDIA API model is currently degraded and unavailable.",
                        status_code=400,
                        retryable=True,
                        code="NVIDIA_MODEL_DEGRADED",
                    )

            if status_code >= 400:
                self._raise_for_status_error(status_code, retry_after_header)

            try:
                parsed = response.json()
            except ValueError as exc:
                raise NvidiaUpstreamError(
                    "NVIDIA API returned invalid JSON payload.",
                    status_code=status_code,
                    retryable=True,
                ) from exc

            if not isinstance(parsed, dict):
                raise NvidiaUpstreamError(
                    "NVIDIA API returned unexpected non-object JSON.",
                    status_code=status_code,
                    retryable=True,
                )
            return parsed

        raise NvidiaUpstreamError("NVIDIA API retry loop exhausted unexpectedly.")

    async def post_json(
        self,
        url_or_path: str,
        payload: dict[str, Any],
        *,
        lane: ProviderLane | None = None,
    ) -> dict[str, Any]:
        """Execute a JSON POST request with lane-isolated concurrency and retry/Retry-After."""
        return await self._post_with_retries(
            url_or_path,
            headers=self._build_headers(include_content_type=True),
            lane=lane,
            json_payload=payload,
        )

    async def post_multipart(
        self,
        url: str,
        *,
        files: dict[str, Any],
        data: dict[str, Any],
        lane: ProviderLane | None = None,
    ) -> dict[str, Any]:
        """Execute a multipart/form-data POST request with lane-isolated concurrency and retry/Retry-After."""
        return await self._post_with_retries(
            url,
            headers=self._build_headers(include_content_type=False),
            lane=lane,
            files=files,
            data=data,
        )

    async def stream_sse_events(
        self,
        url_or_path: str,
        payload: dict[str, Any],
        *,
        lane: ProviderLane | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream SSE JSON events with lane-isolated concurrency and cancellation-safe cleanup."""
        url = self._resolve_url(url_or_path)
        headers = self._build_headers()
        headers["Accept"] = "text/event-stream"
        client = self._ensure_client()
        resolved_lane = lane if lane is not None else get_active_provider_lane()
        lane_sem = self._lane_limiter.semaphore_for(resolved_lane)

        for attempt in range(self._max_retries + 1):
            await lane_sem.acquire()
            self._lane_limiter.record_enter(resolved_lane)
            acquired = True
            response_ctx = client.stream("POST", url, headers=headers, json=payload)
            entered = False

            def _release_semaphore() -> None:
                nonlocal acquired
                if acquired:
                    self._lane_limiter.record_exit(resolved_lane)
                    lane_sem.release()
                    acquired = False

            try:
                response = await response_ctx.__aenter__()
                entered = True
                status_code = response.status_code
                retry_after_header = response.headers.get("Retry-After")

                if status_code == 429:
                    self._lane_limiter.observe_throttle(resolved_lane, status_code=status_code)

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


__all__ = [
    "NvidiaHttpClient",
    "ProviderLane",
    "ProviderLaneLimiter",
    "parse_retry_after",
    "use_provider_lane",
]
