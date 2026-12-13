"""Unit and ASGI tests for Redis caching, fail-open fallback, ETag/304, single-query auth, and invalidation."""

from __future__ import annotations

import json
import sys
import uuid
import zlib
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

WIKIME_DB_DIR = BACKEND_DIR.parent / "wikime-db"
if str(WIKIME_DB_DIR) not in sys.path:
    sys.path.insert(0, str(WIKIME_DB_DIR))

from app.ai_client import get_ai_client
from app.auth import deps as auth_deps
from app.auth import repository as auth_repository
from app.auth.deps import ApiError, get_auth_context
from app.cache import (
    CACHE_CONTROL_PRIVATE,
    CACHE_VARY_HEADER,
    CacheService,
    close_cache,
    compute_etag,
    decode_cache_value,
    encode_cache_value,
    get_cache,
    init_cache,
    request_matches_etag,
)
from app.chat import router as chat_router
from app.config import Settings, get_settings, validate_runtime_settings
from app.db import get_conn
from app.main import app
from app.security import create_access_token


def _build_test_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "ENVIRONMENT": "production",
        "POSTGRES_URL": "postgresql://user:pass@localhost:5432/wikime",
        "JWT_SECRET": "wikime-pytest-jwt-signing-key-9f8e7d6c5b4a3210-fedcba9876543210",
        "JWT_ALGORITHM": "HS256",
        "PUBLIC_WEB_URL": "https://wikime.dev",
        "KNOWLEDGE_RAG_ENABLED": True,
        "KNOWLEDGE_RAG_ALLOWED_EMAILS": "",
        "REDIS_URL": "",
        "REDIS_ENABLED": True,
    }
    base.update(overrides)
    return Settings(**base)


def _make_request(headers: dict[str, str] | None = None) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/test",
        "headers": raw_headers,
    }
    return Request(scope)


class FakeWorkingRedis:
    """In-memory async Redis double supporting bytes values and SCAN pattern delete."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.ttls: dict[str, int] = {}
        self.closed = False

    async def get(self, key: str) -> bytes | None:
        return self.store.get(key)

    async def set(self, key: str, value: bytes, ex: int | None = None) -> bool:
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            key_str = key.decode("utf-8") if isinstance(key, bytes) else key
            if key_str in self.store:
                del self.store[key_str]
                removed += 1
        return removed

    async def scan_iter(self, match: str = "*", count: int = 100) -> AsyncIterator[str]:
        import fnmatch

        for key in list(self.store.keys()):
            if fnmatch.fnmatchcase(key, match):
                yield key

    async def aclose(self) -> None:
        self.closed = True


class FakeBrokenRedis:
    """Async Redis double that raises ConnectionError on every operation."""

    async def get(self, key: str) -> bytes | None:
        raise RedisConnectionError("Simulated Redis GET failure")

    async def set(self, key: str, value: bytes, ex: int | None = None) -> bool:
        raise RedisConnectionError("Simulated Redis SET failure")

    async def delete(self, *keys: str) -> int:
        raise RedisConnectionError("Simulated Redis DEL failure")

    async def scan_iter(self, match: str = "*", count: int = 100) -> AsyncIterator[str]:
        raise RedisConnectionError("Simulated Redis SCAN failure")
        yield  # pragma: no cover

    async def aclose(self) -> None:
        raise RedisConnectionError("Simulated Redis CLOSE failure")


class FakeAuthConn:
    """Asyncpg connection double recording SQL statements for get_auth_context tests."""

    def __init__(self, rows: list[dict[str, Any] | None]) -> None:
        self._rows = list(rows)
        self.queries: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        self.queries.append((query, args))
        if not self._rows:
            return None
        return self._rows.pop(0)


# ---------------------------------------------------------------------------
# (a) Compressed + compact serialization & lifecycle tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_service_compact_and_compressed_serialization() -> None:
    """Small payloads use compact `j:` JSON; payloads > 1024 bytes use `z:` zlib compression."""
    small_payload = {"user": "alice", "flags": [1, 2, 3]}
    encoded_small = encode_cache_value(small_payload)
    assert encoded_small.startswith(b"j:")
    assert b" " not in encoded_small
    assert decode_cache_value(encoded_small) == small_payload

    large_payload = {
        "days": [
            {"date": f"2026-01-{(i % 28) + 1:02d}", "count": i * 10, "prompt": i * 7}
            for i in range(120)
        ]
    }
    raw_json = json.dumps(large_payload, separators=(",", ":")).encode("utf-8")
    assert len(raw_json) > 1024

    encoded_large = encode_cache_value(large_payload)
    assert encoded_large.startswith(b"z:")
    assert len(encoded_large) < len(raw_json)
    assert zlib.decompress(encoded_large[2:]) == raw_json
    assert decode_cache_value(encoded_large) == large_payload

    # Corrupt payloads degrade to None safely
    assert decode_cache_value(None) is None
    assert decode_cache_value(b"unknown:abc") is None
    assert decode_cache_value(b"z:not-valid-zlib") is None
    assert decode_cache_value(b"j:{broken-json") is None

    # FakeWorkingRedis stores prefixed bytes and supports pattern invalidation
    redis_double = FakeWorkingRedis()
    cache = CacheService(redis_client=redis_double, enabled=True)
    user_id = uuid.uuid4()
    usage_key = cache.token_usage_key(user_id, 365, date(2026, 12, 13))
    assert usage_key.startswith("wikime:v1:usage:")

    await cache.set_json(usage_key, large_payload, ttl_seconds=120)
    assert redis_double.store[usage_key].startswith(b"z:")
    assert redis_double.ttls[usage_key] == 120
    assert await cache.get_json(usage_key) == large_payload

    await cache.invalidate_token_usage(user_id)
    assert await cache.get_json(usage_key) is None
    await cache.close()
    assert redis_double.closed is True


def test_production_settings_do_not_require_redis_url() -> None:
    """Production runtime validation succeeds cleanly when REDIS_URL is empty."""
    cfg = _build_test_settings(REDIS_URL="", REDIS_ENABLED=True)
    validate_runtime_settings(cfg)


@pytest.mark.asyncio
async def test_cache_lifecycle_resets_local_fallback_and_respects_disabled() -> None:
    """init_cache/close_cache clear local entries; REDIS_ENABLED=False always misses."""
    cfg_enabled = _build_test_settings(REDIS_URL="", REDIS_ENABLED=True)
    c1 = init_cache(cfg_enabled)
    await c1.set_json("wikime:v1:k1", {"ok": True}, ttl_seconds=60)
    assert await c1.get_json("wikime:v1:k1") == {"ok": True}

    await close_cache()
    c2 = init_cache(cfg_enabled)
    assert await c2.get_json("wikime:v1:k1") is None

    # Bounded LRU eviction keeps at most max_local_entries
    bounded = CacheService(enabled=True, max_local_entries=3)
    for idx in range(5):
        await bounded.set_json(f"wikime:v1:item:{idx}", {"idx": idx}, ttl_seconds=60)
    assert await bounded.get_json("wikime:v1:item:0") is None
    assert await bounded.get_json("wikime:v1:item:1") is None
    assert await bounded.get_json("wikime:v1:item:4") == {"idx": 4}

    # Disabled cache returns miss and does not store
    disabled = CacheService(enabled=False)
    await disabled.set_json("wikime:v1:off", {"v": 1}, ttl_seconds=60)
    assert await disabled.get_json("wikime:v1:off") is None
    await close_cache()


# ---------------------------------------------------------------------------
# (b) Fail-open when fake Redis raises connection errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_service_fails_open_on_redis_errors() -> None:
    """Connection errors in Redis never raise and fail open to local TTL fallback."""
    cache = CacheService(redis_client=FakeBrokenRedis(), enabled=True)
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()

    key = cache.conversations_key(ws_id, user_id, 50, 0)
    payload = {"items": [{"id": str(uuid.uuid4()), "title": "Fail-open chat"}]}

    await cache.set_json(key, payload, ttl_seconds=60)
    assert await cache.get_json(key) == payload

    await cache.invalidate_conversations(ws_id, user_id)
    assert await cache.get_json(key) is None

    await cache.delete(key)
    await cache.close()


# ---------------------------------------------------------------------------
# (c) Single-query get_auth_context preserving 401/400/403 codes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_query_get_auth_context_and_error_codes() -> None:
    """get_auth_context executes 1 SQL query on miss, 0 on cache hit, and preserves 401/400/403."""
    cfg = _build_test_settings()
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    org_id = uuid.uuid4()
    token, _ = create_access_token(
        user_id=user_id,
        email="alice@wikime.dev",
        org_id=org_id,
        workspace_id=ws_id,
        role="owner",
        settings=cfg,
    )
    creds = auth_deps.HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    # 1. Valid default request -> exactly 1 SQL query, then 0 SQL queries on cache hit
    cache = CacheService(enabled=True)
    conn_ok = FakeAuthConn(
        [
            {
                "user_id": user_id,
                "email": "alice@wikime.dev",
                "display_name": "Alice",
                "is_active": True,
                "workspace_id": ws_id,
                "org_id": org_id,
                "workspace_name": "Personal",
                "role": "OWNER",
            }
        ]
    )
    ctx1 = await get_auth_context(
        request=_make_request(),
        credentials=creds,
        conn=conn_ok,  # type: ignore[arg-type]
        cfg=cfg,
        cache=cache,
    )
    assert ctx1.user_id == user_id
    assert ctx1.workspace_id == ws_id
    assert ctx1.role == "owner"
    assert len(conn_ok.queries) == 1

    ctx2 = await get_auth_context(
        request=_make_request(),
        credentials=creds,
        conn=conn_ok,  # type: ignore[arg-type]
        cfg=cfg,
        cache=cache,
    )
    assert ctx2 == ctx1
    assert len(conn_ok.queries) == 1  # Served from cache!

    # 2. Explicit X-Workspace-Id -> 1 SQL query on miss, 0 on hit
    ws2_id = uuid.uuid4()
    conn_ws2 = FakeAuthConn(
        [
            {
                "user_id": user_id,
                "email": "alice@wikime.dev",
                "display_name": "Alice",
                "is_active": True,
                "workspace_id": ws2_id,
                "org_id": org_id,
                "workspace_name": "Team",
                "role": "ADMIN",
            }
        ]
    )
    ctx_ws2 = await get_auth_context(
        request=_make_request({"X-Workspace-Id": str(ws2_id)}),
        credentials=creds,
        conn=conn_ws2,  # type: ignore[arg-type]
        cfg=cfg,
        cache=cache,
    )
    assert ctx_ws2.workspace_id == ws2_id
    assert ctx_ws2.role == "admin"
    assert len(conn_ws2.queries) == 1

    # 3. Missing / inactive user -> 401
    nocache = CacheService(enabled=False)
    conn_missing = FakeAuthConn([None])
    with pytest.raises(HTTPException) as exc_missing:
        await get_auth_context(
            request=_make_request(),
            credentials=creds,
            conn=conn_missing,  # type: ignore[arg-type]
            cfg=cfg,
            cache=nocache,
        )
    assert exc_missing.value.status_code == 401

    conn_inactive = FakeAuthConn(
        [
            {
                "user_id": user_id,
                "email": "alice@wikime.dev",
                "display_name": "Alice",
                "is_active": False,
                "workspace_id": ws_id,
                "org_id": org_id,
                "workspace_name": "Personal",
                "role": "owner",
            }
        ]
    )
    with pytest.raises(HTTPException) as exc_inactive:
        await get_auth_context(
            request=_make_request(),
            credentials=creds,
            conn=conn_inactive,  # type: ignore[arg-type]
            cfg=cfg,
            cache=nocache,
        )
    assert exc_inactive.value.status_code == 401

    # 4. Invalid X-Workspace-Id UUID -> 400 INVALID_WORKSPACE_ID (active user)
    conn_bad_ws = FakeAuthConn([{"is_active": True}])
    with pytest.raises(ApiError) as exc_bad_ws:
        await get_auth_context(
            request=_make_request({"X-Workspace-Id": "not-a-uuid"}),
            credentials=creds,
            conn=conn_bad_ws,  # type: ignore[arg-type]
            cfg=cfg,
            cache=nocache,
        )
    assert exc_bad_ws.value.status_code == 400
    assert exc_bad_ws.value.code == "INVALID_WORKSPACE_ID"

    # 5. Active user without requested workspace membership -> 403 WORKSPACE_ACCESS_DENIED in 1 query
    conn_denied = FakeAuthConn(
        [
            {
                "user_id": user_id,
                "email": "alice@wikime.dev",
                "display_name": "Alice",
                "is_active": True,
                "workspace_id": None,
                "org_id": None,
                "workspace_name": None,
                "role": None,
            }
        ]
    )
    with pytest.raises(ApiError) as exc_denied:
        await get_auth_context(
            request=_make_request({"X-Workspace-Id": str(uuid.uuid4())}),
            credentials=creds,
            conn=conn_denied,  # type: ignore[arg-type]
            cfg=cfg,
            cache=nocache,
        )
    assert exc_denied.value.status_code == 403
    assert exc_denied.value.code == "WORKSPACE_ACCESS_DENIED"
    assert len(conn_denied.queries) == 1

    # 6. Active user with zero workspace memberships -> 403 WORKSPACE_MEMBERSHIP_REQUIRED in 1 query
    conn_no_ws = FakeAuthConn(
        [
            {
                "user_id": user_id,
                "email": "alice@wikime.dev",
                "display_name": "Alice",
                "is_active": True,
                "workspace_id": None,
                "org_id": None,
                "workspace_name": None,
                "role": None,
            }
        ]
    )
    with pytest.raises(ApiError) as exc_no_ws:
        await get_auth_context(
            request=_make_request(),
            credentials=creds,
            conn=conn_no_ws,  # type: ignore[arg-type]
            cfg=cfg,
            cache=nocache,
        )
    assert exc_no_ws.value.status_code == 403
    assert exc_no_ws.value.code == "WORKSPACE_MEMBERSHIP_REQUIRED"
    assert len(conn_no_ws.queries) == 1


def test_etag_matching_helper() -> None:
    """compute_etag emits weak W/\"...\" tags and request_matches_etag parses If-None-Match."""
    etag = compute_etag(b'{"hello":"world"}')
    assert etag.startswith('W/"') and etag.endswith('"')

    assert request_matches_etag(_make_request({"If-None-Match": etag}), etag) is True
    assert (
        request_matches_etag(_make_request({"If-None-Match": f'"other", {etag}'}), etag)
        is True
    )
    assert request_matches_etag(_make_request({"If-None-Match": "*"}), etag) is True
    assert request_matches_etag(_make_request({"If-None-Match": 'W/"nope"'}), etag) is False
    assert request_matches_etag(_make_request(), etag) is False


# ---------------------------------------------------------------------------
# (d) ETag 304 Not Modified & Cache-Control on /usage/tokens, /identities, /conversations
# (e) Invalidation after /chat & /preferences
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_etag_cache_control_and_invalidations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ETag/304/Cache-Control headers and invalidation across /usage/tokens, /identities, /conversations, /me, /preferences, and /chat."""
    cfg = _build_test_settings()
    cache = CacheService(enabled=True)
    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    token, _ = create_access_token(
        user_id=user_id,
        email="alice@wikime.dev",
        org_id=org_id,
        workspace_id=ws_id,
        role="owner",
        settings=cfg,
    )
    headers = {"Authorization": f"Bearer {token}"}

    # Shared fake DB state
    state: dict[str, Any] = {
        "display_name": "Alice Initial",
        "share_testing_data": False,
        "privacy_ack_at": None,
        "identities": [
            {
                "provider": "google",
                "provider_email": "alice@gmail.com",
                "created_at": datetime.now(UTC),
            }
        ],
        "usage_rows": [
            {
                "usage_date": datetime.now(UTC).date(),
                "prompt_tokens": 80,
                "completion_tokens": 20,
                "total_tokens": 100,
                "request_count": 1,
            }
        ],
        "usage_events": [
            {
                "created_at": datetime.now(UTC),
                "total_tokens": 100,
            }
        ],
        "conversations": [
            {
                "id": uuid.uuid4(),
                "title": "First chat",
                "last_message_at": datetime.now(UTC),
                "created_at": datetime.now(UTC),
                "updated_at": datetime.now(UTC),
            }
        ],
        "usage_query_count": 0,
        "identities_query_count": 0,
        "conversations_query_count": 0,
        "me_query_count": 0,
    }

    class DummyTx:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *args: object) -> None:
            return None

    class DummyConn:
        def transaction(self) -> DummyTx:
            return DummyTx()

        async def fetchrow(self, query: str, *args: Any) -> dict[str, Any]:
            return {
                "user_id": user_id,
                "email": "alice@wikime.dev",
                "display_name": state["display_name"],
                "is_active": True,
                "workspace_id": ws_id,
                "org_id": org_id,
                "workspace_name": "Personal",
                "role": "owner",
            }

    class DummyAcquire:
        async def __aenter__(self) -> DummyConn:
            return DummyConn()

        async def __aexit__(self, *args: object) -> None:
            return None

    class DummyPool:
        def acquire(self) -> DummyAcquire:
            return DummyAcquire()

    async def fake_get_conn() -> AsyncIterator[DummyConn]:
        yield DummyConn()

    async def fake_get_user_with_workspace_by_id(
        conn: Any, uid: uuid.UUID, preferred_ws: uuid.UUID | None = None
    ) -> dict[str, Any]:
        state["me_query_count"] += 1
        return {
            "user_id": user_id,
            "email": "alice@wikime.dev",
            "display_name": state["display_name"],
            "is_active": True,
            "share_testing_data": state["share_testing_data"],
            "privacy_notice_acknowledged_at": state["privacy_ack_at"],
            "workspace_id": ws_id,
            "org_id": org_id,
            "workspace_name": "Personal",
            "workspace_role": "owner",
        }

    async def fake_update_user_preferences(
        conn: Any,
        *,
        user_id: uuid.UUID,
        display_name: str | None,
        share_testing_data: bool | None,
        acknowledge_privacy_notice: bool,
    ) -> None:
        if display_name is not None:
            state["display_name"] = display_name
        if share_testing_data is not None:
            state["share_testing_data"] = share_testing_data
        if acknowledge_privacy_notice and state["privacy_ack_at"] is None:
            state["privacy_ack_at"] = datetime.now(UTC)

    async def fake_get_user_identities_state(
        conn: Any, uid: uuid.UUID
    ) -> tuple[bool, list[dict[str, Any]]]:
        state["identities_query_count"] += 1
        return True, list(state["identities"])

    class FakeTokenUsageRepo:
        async def get_daily_usage(self, **kwargs: Any) -> list[dict[str, Any]]:
            state["usage_query_count"] += 1
            return list(state["usage_rows"])

        async def get_window_usage(
            self,
            *,
            user_id: uuid.UUID,
            window_start: datetime,
            now: datetime | None = None,
            **kwargs: Any,
        ) -> dict[str, Any]:
            end = now or datetime.now(UTC)
            in_win = [
                ev
                for ev in state["usage_events"]
                if window_start <= ev["created_at"] <= end
            ]
            return {
                "used_tokens": sum(ev["total_tokens"] for ev in in_win),
                "oldest_event_at": min((ev["created_at"] for ev in in_win), default=None),
                "request_count": len(in_win),
            }

        async def record_daily_usage(
            self,
            *,
            user_id: uuid.UUID,
            usage_date: date,
            prompt_tokens: int,
            completion_tokens: int,
            total_tokens: int,
            request_increment: int = 1,
            now: datetime | None = None,
            **kwargs: Any,
        ) -> dict[str, Any]:
            row = state["usage_rows"][0]
            row["prompt_tokens"] += prompt_tokens
            row["completion_tokens"] += completion_tokens
            row["total_tokens"] += total_tokens
            row["request_count"] += request_increment
            if request_increment > 0 or total_tokens > 0:
                state["usage_events"].append(
                    {"created_at": now or datetime.now(UTC), "total_tokens": total_tokens}
                )
            return row

    class FakeConvRepo:
        async def list_conversations(self, **kwargs: Any) -> list[dict[str, Any]]:
            state["conversations_query_count"] += 1
            return list(state["conversations"])

        async def create_conversation(
            self, *, title: str, **kwargs: Any
        ) -> dict[str, Any]:
            now = datetime.now(UTC)
            conv = {
                "id": uuid.uuid4(),
                "title": title,
                "last_message_at": now,
                "created_at": now,
                "updated_at": now,
            }
            state["conversations"].insert(0, conv)
            return conv

        async def append_message(self, **kwargs: Any) -> dict[str, Any]:
            return {"id": uuid.uuid4()}

        async def update_message_completion(self, **kwargs: Any) -> None:
            return None

        async def soft_delete_conversation(
            self, *, conversation_id: uuid.UUID, **kwargs: Any
        ) -> bool:
            before = len(state["conversations"])
            state["conversations"] = [
                c for c in state["conversations"] if c["id"] != conversation_id
            ]
            return len(state["conversations"]) < before

    async def fake_unlink_oauth_identity(
        conn: Any, *, user_id: uuid.UUID, provider: str
    ) -> dict[str, Any]:
        state["identities"] = [
            item for item in state["identities"] if item["provider"] != provider
        ]
        return {
            "status": "ok",
            "email": "alice@wikime.dev",
            "has_password": True,
            "identities": list(state["identities"]),
        }

    class FakeStreamingAiClient:
        async def stream_rag_chat(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
            yield {"event": "token", "data": {"token": "Cached answer"}}
            yield {
                "event": "done",
                "data": {
                    "finish_reason": "stop",
                    "usage": {
                        "prompt_tokens": 40,
                        "completion_tokens": 10,
                        "total_tokens": 50,
                    },
                },
            }

    monkeypatch.setattr(
        auth_repository, "get_user_with_workspace_by_id", fake_get_user_with_workspace_by_id
    )
    monkeypatch.setattr(
        auth_repository, "update_user_preferences", fake_update_user_preferences
    )
    monkeypatch.setattr(
        auth_repository, "get_user_identities_state", fake_get_user_identities_state
    )
    monkeypatch.setattr(
        auth_repository, "unlink_oauth_identity", fake_unlink_oauth_identity
    )
    monkeypatch.setattr(chat_router, "TokenUsageRepository", FakeTokenUsageRepo)
    monkeypatch.setattr(chat_router, "ConversationRepository", FakeConvRepo)
    monkeypatch.setattr(chat_router, "get_db_pool", lambda: DummyPool())

    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_conn] = fake_get_conn
    app.dependency_overrides[get_cache] = lambda: cache
    app.dependency_overrides[get_ai_client] = lambda: FakeStreamingAiClient()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://testserver",
        ) as client:
            # 1. GET /api/v1/usage/tokens -> 200 with Cache-Control, Vary, ETag; then 304
            u1 = await client.get("/api/v1/usage/tokens?days=7", headers=headers)
            assert u1.status_code == 200
            assert u1.headers["cache-control"] == CACHE_CONTROL_PRIVATE
            assert CACHE_VARY_HEADER in u1.headers["vary"]
            etag_u1 = u1.headers["etag"]
            assert etag_u1.startswith('W/"')
            assert u1.json()["total_tokens"] == 100
            assert u1.json()["five_hour_limit"]["used"] == 100
            assert u1.json()["weekly_limit"]["used"] == 100
            assert state["usage_query_count"] == 1

            u2 = await client.get("/api/v1/usage/tokens?days=7", headers=headers)
            assert u2.status_code == 200
            assert u2.headers["etag"] == etag_u1
            assert state["usage_query_count"] == 1  # Cache hit!

            u3 = await client.get(
                "/api/v1/usage/tokens?days=7",
                headers={**headers, "If-None-Match": etag_u1},
            )
            assert u3.status_code == 304
            assert u3.headers["etag"] == etag_u1
            assert u3.headers["cache-control"] == CACHE_CONTROL_PRIVATE
            assert u3.content == b""
            assert state["usage_query_count"] == 1

            # 2. GET /api/v1/auth/identities -> 200 with Cache-Control, Vary, ETag; then 304
            i1 = await client.get("/api/v1/auth/identities", headers=headers)
            assert i1.status_code == 200
            assert i1.headers["cache-control"] == CACHE_CONTROL_PRIVATE
            assert CACHE_VARY_HEADER in i1.headers["vary"]
            etag_i1 = i1.headers["etag"]
            assert etag_i1.startswith('W/"')
            assert state["identities_query_count"] == 1

            i2 = await client.get(
                "/api/v1/auth/identities",
                headers={**headers, "If-None-Match": etag_i1},
            )
            assert i2.status_code == 304
            assert i2.headers["etag"] == etag_i1
            assert i2.content == b""
            assert state["identities_query_count"] == 1  # Cache hit!

            # 3. GET /api/v1/conversations -> cached + ETag/304
            c1 = await client.get("/api/v1/conversations", headers=headers)
            assert c1.status_code == 200
            assert c1.headers["cache-control"] == CACHE_CONTROL_PRIVATE
            assert CACHE_VARY_HEADER in c1.headers["vary"]
            etag_c1 = c1.headers["etag"]
            assert len(c1.json()["items"]) == 1
            assert state["conversations_query_count"] == 1

            c2 = await client.get(
                "/api/v1/conversations",
                headers={**headers, "If-None-Match": etag_c1},
            )
            assert c2.status_code == 304
            assert state["conversations_query_count"] == 1

            # 4. GET /api/v1/auth/me cached, then invalidated on PATCH /api/v1/auth/preferences
            m1 = await client.get("/api/v1/auth/me", headers=headers)
            assert m1.status_code == 200
            assert m1.json()["user"]["display_name"] == "Alice Initial"
            me_queries_after_m1 = state["me_query_count"]

            m2 = await client.get("/api/v1/auth/me", headers=headers)
            assert m2.status_code == 200
            assert state["me_query_count"] == me_queries_after_m1  # Cache hit!

            patch_resp = await client.patch(
                "/api/v1/auth/preferences",
                headers=headers,
                json={"display_name": "Alice Updated", "acknowledge_privacy_notice": True},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["user"]["display_name"] == "Alice Updated"

            m3 = await client.get("/api/v1/auth/me", headers=headers)
            assert m3.status_code == 200
            assert m3.json()["user"]["display_name"] == "Alice Updated"
            assert m3.json()["user"]["privacy_notice_acknowledged"] is True

            # 5. POST /api/v1/chat invalidates both token_usage and conversations
            chat_resp = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={"query": "Second chat question"},
            )
            assert chat_resp.status_code == 200

            # Old ETag no longer returns 304 because usage changed (100 -> 150)
            u4 = await client.get(
                "/api/v1/usage/tokens?days=7",
                headers={**headers, "If-None-Match": etag_u1},
            )
            assert u4.status_code == 200
            assert u4.json()["total_tokens"] == 150
            assert u4.json()["five_hour_limit"]["used"] == 150
            assert u4.json()["weekly_limit"]["used"] == 150
            assert u4.headers["etag"] != etag_u1
            assert state["usage_query_count"] == 2

            c3 = await client.get(
                "/api/v1/conversations",
                headers={**headers, "If-None-Match": etag_c1},
            )
            assert c3.status_code == 200
            assert len(c3.json()["items"]) == 2
            assert c3.headers["etag"] != etag_c1
            assert state["conversations_query_count"] == 2

            # 6. DELETE /api/v1/conversations/{id} invalidates conversations cache
            del_conv_id = c3.json()["items"][0]["id"]
            del_conv_resp = await client.delete(
                f"/api/v1/conversations/{del_conv_id}",
                headers=headers,
            )
            assert del_conv_resp.status_code == 200
            c4 = await client.get("/api/v1/conversations", headers=headers)
            assert c4.status_code == 200
            assert len(c4.json()["items"]) == 1
            assert state["conversations_query_count"] == 3

            # 7. DELETE /api/v1/auth/identities/{provider} invalidates identities cache
            del_ident_resp = await client.delete(
                "/api/v1/auth/identities/google",
                headers=headers,
            )
            assert del_ident_resp.status_code == 200
            i3 = await client.get(
                "/api/v1/auth/identities",
                headers={**headers, "If-None-Match": etag_i1},
            )
            assert i3.status_code == 200
            assert i3.json()["identities"] == []
            assert i3.headers["etag"] != etag_i1
            assert state["identities_query_count"] == 2
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_auth_router_logout_invalidates_auth_and_me_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/v1/auth/logout invalidates cached AuthContext and /me entries."""
    cfg = _build_test_settings()
    cache = CacheService(enabled=True)
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    token, _ = create_access_token(
        user_id=user_id,
        email="alice@wikime.dev",
        org_id=uuid.uuid4(),
        workspace_id=ws_id,
        role="owner",
        settings=cfg,
    )

    await cache.set_json(
        cache.auth_context_key(user_id, f"default:{ws_id}"),
        {"user_id": str(user_id)},
        ttl_seconds=60,
    )
    await cache.set_json(
        cache.me_key(user_id, ws_id),
        {"user": {"id": str(user_id)}},
        ttl_seconds=60,
    )

    async def fake_get_conn() -> AsyncIterator[Any]:
        yield object()

    async def fake_revoke(conn: Any, token_hash: str) -> None:
        return None

    monkeypatch.setattr(auth_repository, "revoke_refresh_session_by_hash", fake_revoke)
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_conn] = fake_get_conn
    app.dependency_overrides[get_cache] = lambda: cache

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://testserver",
        ) as client:
            resp = await client.post(
                "/api/v1/auth/logout",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200
            assert await cache.get_json(cache.auth_context_key(user_id, f"default:{ws_id}")) is None
            assert await cache.get_json(cache.me_key(user_id, ws_id)) is None
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_token_usage_endpoint_handles_stub_repo_without_get_window_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/v1/usage/tokens handles legacy stub TokenUsageRepository lacking get_window_usage."""
    cfg = _build_test_settings()
    cache = CacheService(enabled=False)
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    org_id = uuid.uuid4()
    token, _ = create_access_token(
        user_id=user_id,
        email="stub@wikime.dev",
        org_id=org_id,
        workspace_id=ws_id,
        role="owner",
        settings=cfg,
    )

    class LegacyStubUsageRepo:
        async def get_daily_usage(self, **kwargs: Any) -> list[dict[str, Any]]:
            return []

    class DummyConn:
        async def fetchrow(self, query: str, *args: Any) -> dict[str, Any]:
            return {
                "user_id": user_id,
                "email": "stub@wikime.dev",
                "display_name": "Stub",
                "is_active": True,
                "workspace_id": ws_id,
                "org_id": org_id,
                "workspace_name": "Personal",
                "role": "owner",
            }

    async def fake_get_conn() -> AsyncIterator[DummyConn]:
        yield DummyConn()

    monkeypatch.setattr(chat_router, "TokenUsageRepository", LegacyStubUsageRepo)
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_conn] = fake_get_conn
    app.dependency_overrides[get_cache] = lambda: cache

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://testserver",
        ) as client:
            resp = await client.get(
                "/api/v1/usage/tokens?days=7",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["five_hour_limit"]["used"] == 0
            assert body["five_hour_limit"]["remaining"] == cfg.TOKEN_LIMIT_5H
            assert body["five_hour_limit"]["percent_remaining"] == 100.0
            assert body["weekly_limit"]["used"] == 0
            assert body["weekly_limit"]["remaining"] == cfg.TOKEN_LIMIT_WEEKLY
            assert body["weekly_limit"]["percent_remaining"] == 100.0
    finally:
        app.dependency_overrides.clear()
