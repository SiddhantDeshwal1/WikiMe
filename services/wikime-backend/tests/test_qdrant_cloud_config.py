"""Unit tests for wikime-backend Qdrant Cloud HTTPS configuration and store initialization."""

from __future__ import annotations

import pytest
from app import main as app_main
from app.config import Settings, get_settings, validate_runtime_settings
from app.knowledge import service as knowledge_service
from app.knowledge.service import close_qdrant_store, get_qdrant_store
from fastapi.testclient import TestClient
from qdrant_client.async_qdrant_remote import AsyncQdrantRemote
from wikime_db import (
    DEFAULT_QDRANT_COLLECTION_NAME,
    EMBEDDING_DIMENSION,
    QdrantVectorStore,
)

QDRANT_CLOUD_URL = (
    "https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"
)


@pytest.mark.asyncio
async def test_backend_get_qdrant_store_honors_cloud_https_url_and_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_qdrant_store initializes QdrantVectorStore with HTTPS TLS client and strips whitespace."""
    monkeypatch.setattr(
        AsyncQdrantRemote,
        "_check_compatibility",
        lambda *args, **kwargs: None,
    )

    synthetic_key = "synthetic-backend-qdrant-cloud-token"
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "POSTGRES_URL",
        "postgresql://wikime_app:secret@ep-test.neon.tech/wikime?sslmode=verify-full",
    )
    monkeypatch.setenv(
        "JWT_SECRET",
        "wikime-test-production-jwt-secret-key-at-least-32-chars",
    )
    monkeypatch.setenv("QDRANT_PROVIDER", "cloud")
    monkeypatch.setenv("QDRANT_ENABLED", "true")
    monkeypatch.setenv("QDRANT_URL", f"  {QDRANT_CLOUD_URL}  ")
    monkeypatch.setenv("QDRANT_API_KEY", f"  {synthetic_key}  ")
    monkeypatch.setenv("QDRANT_COLLECTION_NAME", DEFAULT_QDRANT_COLLECTION_NAME)
    monkeypatch.setenv("EMBEDDING_DIMENSION", str(EMBEDDING_DIMENSION))

    await close_qdrant_store()
    get_settings.cache_clear()
    try:
        cfg = get_settings()
        assert isinstance(cfg, Settings)
        validate_runtime_settings(cfg)

        store = get_qdrant_store()
        assert isinstance(store, QdrantVectorStore)
        assert store.collection_name == DEFAULT_QDRANT_COLLECTION_NAME
        assert store.dimension == EMBEDDING_DIMENSION

        remote = store._client._client
        assert isinstance(remote, AsyncQdrantRemote)
        assert remote._scheme == "https"
        assert remote._https is True
        assert (
            remote._host
            == "80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"
        )
        assert remote.rest_uri.startswith(QDRANT_CLOUD_URL)
        assert remote._rest_headers["api-key"] == synthetic_key
        assert synthetic_key not in repr(store)
        assert synthetic_key not in str(store)
    finally:
        await close_qdrant_store()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_backend_get_qdrant_store_handles_whitespace_api_key_and_explicit_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_qdrant_store converts whitespace API keys to None and preserves explicit HTTPS ports."""
    monkeypatch.setattr(
        AsyncQdrantRemote,
        "_check_compatibility",
        lambda *args, **kwargs: None,
    )

    monkeypatch.setenv("QDRANT_URL", f"{QDRANT_CLOUD_URL}:443")
    monkeypatch.setenv("QDRANT_API_KEY", "   ")

    await close_qdrant_store()
    get_settings.cache_clear()
    try:
        store = get_qdrant_store()
        assert isinstance(store, QdrantVectorStore)
        remote = store._client._client
        assert isinstance(remote, AsyncQdrantRemote)
        assert remote._port == 443
        assert remote.rest_uri == f"{QDRANT_CLOUD_URL}:443"
        assert "api-key" not in remote._rest_headers
    finally:
        await close_qdrant_store()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_backend_startup_and_healthz_do_not_eagerly_connect_to_qdrant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Backend lifespan startup and /healthz succeed without eager Qdrant network calls."""
    await close_qdrant_store()

    async def _noop_init_db_pool(*_args: object, **_kwargs: object) -> None:
        return None

    async def _noop_close_db_pool() -> None:
        return None

    async def _healthy_db() -> bool:
        return True

    async def _noop_close_ai() -> None:
        return None

    async def _noop_close_cache() -> None:
        return None

    monkeypatch.setattr(app_main, "validate_runtime_settings", lambda _cfg: None)
    monkeypatch.setattr(app_main, "init_db_pool", _noop_init_db_pool)
    monkeypatch.setattr(app_main, "close_db_pool", _noop_close_db_pool)
    monkeypatch.setattr(app_main, "check_db_health", _healthy_db)
    monkeypatch.setattr(app_main, "init_ai_client", lambda _cfg: None)
    monkeypatch.setattr(app_main, "close_ai_client", _noop_close_ai)
    monkeypatch.setattr(app_main, "init_cache", lambda _cfg: None)
    monkeypatch.setattr(app_main, "close_cache", _noop_close_cache)

    with TestClient(app_main.app) as client:
        assert knowledge_service._QDRANT_SINGLETON is None
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
        assert knowledge_service._QDRANT_SINGLETON is None
