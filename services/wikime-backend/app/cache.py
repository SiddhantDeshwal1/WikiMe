"""Async Redis cache layer with compression, fail-open TTL fallback, and HTTP ETag helpers."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import time
import uuid
import zlib
from collections import OrderedDict
from datetime import date, datetime
from typing import Annotated, Any

import redis.asyncio as redis_async
from fastapi import Depends, Request, Response, status
from redis.exceptions import RedisError

from app.config import Settings, get_settings
from app.wake import (
    WAKE_CHANNEL_KNOWLEDGE,
    WAKE_CHANNEL_OUTBOX,
    publish_wake_signal,
)

logger = logging.getLogger(__name__)

CACHE_KEY_PREFIX = "wikime:v1:"
COMPRESS_THRESHOLD_BYTES = 1024
DEFAULT_MAX_LOCAL_ENTRIES = 1024
CACHE_CONTROL_PRIVATE = "private, max-age=30, stale-while-revalidate=60"
CACHE_VARY_HEADER = "Authorization, X-Workspace-Id"


def _json_default(obj: Any) -> Any:
    if isinstance(obj, uuid.UUID):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def encode_cache_value(value: Any) -> bytes:
    """Serialize value as compact JSON (`j:`) or zlib-compressed JSON (`z:`) when > 1024 bytes."""
    raw = json.dumps(value, separators=(",", ":"), default=_json_default).encode("utf-8")
    if len(raw) > COMPRESS_THRESHOLD_BYTES:
        return b"z:" + zlib.compress(raw, level=6)
    return b"j:" + raw


def decode_cache_value(raw: bytes | bytearray | memoryview | str | None) -> Any | None:
    """Decode `j:` or `z:` cache payload; returns None on miss or corrupt payload."""
    if raw is None:
        return None
    try:
        data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        if data.startswith(b"z:"):
            return json.loads(zlib.decompress(data[2:]).decode("utf-8"))
        if data.startswith(b"j:"):
            return json.loads(data[2:].decode("utf-8"))
        return None
    except (zlib.error, json.JSONDecodeError, UnicodeDecodeError, ValueError):
        logger.warning("Ignoring corrupt cache payload", exc_info=True)
        return None


def compute_etag(payload_bytes: bytes) -> str:
    """Compute a weak HTTP ETag (`W/"..."`) for a response payload."""
    digest = hashlib.blake2b(payload_bytes, digest_size=16).hexdigest()
    return f'W/"{digest}"'


def _strip_weak_prefix(etag_value: str) -> str:
    cleaned = etag_value.strip()
    if cleaned.startswith("W/"):
        return cleaned[2:].strip()
    return cleaned


def request_matches_etag(request: Request, etag: str) -> bool:
    """Return True if the request's `If-None-Match` header matches `etag`."""
    header = request.headers.get("if-none-match")
    if not header:
        return False
    target = _strip_weak_prefix(etag)
    for raw_part in header.split(","):
        candidate = raw_part.strip()
        if not candidate:
            continue
        if candidate == "*" or _strip_weak_prefix(candidate) == target:
            return True
    return False


def build_cached_json_response(request: Request, data: Any) -> Response:
    """Render deterministic JSON with private Cache-Control, Vary, ETag, and 304 support."""
    payload_bytes = json.dumps(
        data,
        separators=(",", ":"),
        sort_keys=True,
        default=_json_default,
    ).encode("utf-8")
    etag = compute_etag(payload_bytes)
    headers = {
        "Cache-Control": CACHE_CONTROL_PRIVATE,
        "Vary": CACHE_VARY_HEADER,
        "ETag": etag,
    }
    if request_matches_etag(request, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(
        content=payload_bytes,
        status_code=status.HTTP_200_OK,
        media_type="application/json",
        headers=headers,
    )


class CacheService:
    """Fail-open async Redis cache with compact/compressed storage and bounded local TTL fallback."""

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        enabled: bool = True,
        max_local_entries: int = DEFAULT_MAX_LOCAL_ENTRIES,
    ) -> None:
        self._redis = redis_client
        self._enabled = enabled
        self._max_local_entries = max(1, max_local_entries)
        self._local_cache: OrderedDict[str, tuple[float, bytes]] = OrderedDict()

    @classmethod
    def from_settings(cls, cfg: Settings) -> CacheService:
        """Build a CacheService configured from application Settings."""
        if not cfg.REDIS_ENABLED:
            return cls(redis_client=None, enabled=False)
        redis_url = cfg.REDIS_URL.strip()
        if not redis_url:
            return cls(redis_client=None, enabled=True)
        try:
            client = redis_async.from_url(
                redis_url,
                encoding="utf-8",
                decode_responses=False,
                socket_connect_timeout=cfg.REDIS_SOCKET_TIMEOUT_SECONDS,
                socket_timeout=cfg.REDIS_SOCKET_TIMEOUT_SECONDS,
            )
            return cls(redis_client=client, enabled=True)
        except (RedisError, OSError, ValueError):
            logger.warning(
                "Failed to configure Redis client; using bounded local fallback.",
                exc_info=True,
            )
            return cls(redis_client=None, enabled=True)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def reset_local(self) -> None:
        """Clear all entries from the bounded in-process fallback cache."""
        self._local_cache.clear()

    async def close(self) -> None:
        """Clear local state and close any underlying Redis connection pool."""
        self.reset_local()
        if self._redis is not None:
            client = self._redis
            self._redis = None
            try:
                if hasattr(client, "aclose"):
                    await client.aclose()
                elif hasattr(client, "close"):
                    await client.close()
            except (RedisError, OSError):
                logger.debug("Ignoring Redis close error", exc_info=True)

    def _local_get(self, key: str) -> bytes | None:
        entry = self._local_cache.get(key)
        if entry is None:
            return None
        expires_at, payload = entry
        if time.monotonic() >= expires_at:
            self._local_cache.pop(key, None)
            return None
        self._local_cache.move_to_end(key)
        return payload

    def _local_set(self, key: str, payload: bytes, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        now = time.monotonic()
        expires_at = now + ttl_seconds
        if key in self._local_cache:
            self._local_cache.move_to_end(key)
        self._local_cache[key] = (expires_at, payload)

        if len(self._local_cache) > self._max_local_entries:
            expired_keys = [
                k for k, (exp, _) in self._local_cache.items() if now >= exp
            ]
            for k in expired_keys:
                self._local_cache.pop(k, None)
            while len(self._local_cache) > self._max_local_entries:
                self._local_cache.popitem(last=False)

    def _local_delete(self, *keys: str) -> None:
        for key in keys:
            self._local_cache.pop(key, None)

    def _local_delete_pattern(self, pattern: str) -> None:
        matched = [
            k for k in self._local_cache if fnmatch.fnmatchcase(k, pattern)
        ]
        for key in matched:
            self._local_cache.pop(key, None)

    async def get_json(self, key: str) -> Any | None:
        """Fetch and decode a cached JSON payload, failing open on Redis errors."""
        if not self._enabled:
            return None
        if self._redis is not None:
            try:
                raw = await self._redis.get(key)
                return decode_cache_value(raw)
            except (RedisError, OSError):
                logger.warning(
                    "Redis GET failed for key '%s'; falling back to local cache.",
                    key,
                    exc_info=True,
                )
        return decode_cache_value(self._local_get(key))

    async def set_json(self, key: str, value: Any, *, ttl_seconds: int) -> None:
        """Encode and store a JSON payload with TTL, failing open on Redis errors."""
        if not self._enabled or ttl_seconds <= 0:
            return
        try:
            encoded = encode_cache_value(value)
        except (TypeError, ValueError):
            logger.warning("Skipping cache write for unserializable key '%s'", key)
            return

        if self._redis is not None:
            try:
                await self._redis.set(key, encoded, ex=int(ttl_seconds))
                return
            except (RedisError, OSError):
                logger.warning(
                    "Redis SET failed for key '%s'; storing in local fallback.",
                    key,
                    exc_info=True,
                )
        self._local_set(key, encoded, ttl_seconds)

    async def delete(self, *keys: str) -> None:
        """Delete exact cache keys from both local fallback and Redis."""
        clean_keys = [k for k in keys if k]
        if not clean_keys:
            return
        self._local_delete(*clean_keys)
        if not self._enabled or self._redis is None:
            return
        try:
            await self._redis.delete(*clean_keys)
        except (RedisError, OSError):
            logger.warning(
                "Redis DEL failed for %d keys; continuing fail-open.",
                len(clean_keys),
                exc_info=True,
            )

    async def delete_pattern(self, pattern: str) -> None:
        """Delete all cache keys matching `pattern` using non-blocking SCAN."""
        self._local_delete_pattern(pattern)
        if not self._enabled or self._redis is None:
            return
        try:
            batch: list[Any] = []
            async for key in self._redis.scan_iter(match=pattern, count=100):
                batch.append(key)
                if len(batch) >= 200:
                    await self._redis.delete(*batch)
                    batch.clear()
            if batch:
                await self._redis.delete(*batch)
        except (RedisError, OSError):
            logger.warning(
                "Redis pattern invalidation failed for '%s'; continuing fail-open.",
                pattern,
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # Domain Key Builders & Invalidation Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def auth_context_key(user_id: uuid.UUID | str, workspace_scope: str) -> str:
        return f"{CACHE_KEY_PREFIX}auth:{user_id}:{workspace_scope}"

    @staticmethod
    def me_key(
        user_id: uuid.UUID | str, workspace_id: uuid.UUID | str | None
    ) -> str:
        scope = str(workspace_id) if workspace_id is not None else "default"
        return f"{CACHE_KEY_PREFIX}me:{user_id}:{scope}"

    @staticmethod
    def identities_key(user_id: uuid.UUID | str) -> str:
        return f"{CACHE_KEY_PREFIX}identities:{user_id}"

    @staticmethod
    def token_usage_key(
        user_id: uuid.UUID | str, days: int, end_date: date
    ) -> str:
        return f"{CACHE_KEY_PREFIX}usage:{user_id}:{days}:{end_date.isoformat()}"

    @staticmethod
    def conversations_key(
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int,
        offset: int,
    ) -> str:
        return (
            f"{CACHE_KEY_PREFIX}conversations:{workspace_id}:{user_id}:{limit}:{offset}"
        )

    async def invalidate_auth_context(self, user_id: uuid.UUID | str) -> None:
        """Invalidate all cached AuthContext scopes for `user_id`."""
        await self.delete_pattern(f"{CACHE_KEY_PREFIX}auth:{user_id}:*")

    async def invalidate_me(self, user_id: uuid.UUID | str) -> None:
        """Invalidate all cached `/auth/me` entries for `user_id`."""
        await self.delete_pattern(f"{CACHE_KEY_PREFIX}me:{user_id}:*")

    async def invalidate_identities(self, user_id: uuid.UUID | str) -> None:
        """Invalidate cached `/auth/identities` payload for `user_id`."""
        await self.delete(self.identities_key(user_id))

    async def invalidate_token_usage(self, user_id: uuid.UUID | str) -> None:
        """Invalidate all cached `/usage/tokens` windows for `user_id`."""
        await self.delete_pattern(f"{CACHE_KEY_PREFIX}usage:{user_id}:*")

    async def invalidate_conversations(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> None:
        """Invalidate all cached `/conversations` pages for `(workspace_id, user_id)`."""
        await self.delete_pattern(
            f"{CACHE_KEY_PREFIX}conversations:{workspace_id}:{user_id}:*"
        )


_cache_service: CacheService | None = None


def init_cache(cfg: Settings) -> CacheService:
    """Initialize the shared CacheService and reset any prior local fallback state."""
    global _cache_service
    if _cache_service is not None:
        _cache_service.reset_local()
    _cache_service = CacheService.from_settings(cfg)
    return _cache_service


async def close_cache() -> None:
    """Close the shared CacheService on shutdown and clear local fallback state."""
    global _cache_service
    if _cache_service is not None:
        await _cache_service.close()
        _cache_service = None


def get_cache() -> CacheService:
    """FastAPI dependency returning the active CacheService instance."""
    global _cache_service
    if _cache_service is None:
        _cache_service = CacheService.from_settings(get_settings())
    return _cache_service


CacheDep = Annotated[CacheService, Depends(get_cache)]

__all__ = [
    "WAKE_CHANNEL_KNOWLEDGE",
    "WAKE_CHANNEL_OUTBOX",
    "CacheDep",
    "CacheService",
    "build_cached_json_response",
    "close_cache",
    "get_cache",
    "init_cache",
    "publish_wake_signal",
]
