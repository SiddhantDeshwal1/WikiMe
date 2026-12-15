"""Unit tests for Qdrant Cloud HTTPS configuration in wikime_db and wikime-db-migrate."""

from __future__ import annotations

import logging
import sys
import warnings
from pathlib import Path
from typing import Any

import pytest
from qdrant_client.async_qdrant_remote import AsyncQdrantRemote

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

import main as db_main
import wikime_db.vector_store as vs_mod
from wikime_db import (
    DEFAULT_QDRANT_COLLECTION_NAME,
    EMBEDDING_DIMENSION,
    PAYLOAD_INDEX_FIELDS,
    QdrantVectorStore,
)

QDRANT_CLOUD_URL = (
    "https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"
)


class _RecordingFakeAsyncQdrantClient:
    """Offline AsyncQdrantClient double for ensure-qdrant CLI verification."""

    def __init__(self) -> None:
        self.exists = False
        self.created_collection_args: dict[str, Any] | None = None
        self.payload_indexes: list[str] = []
        self.closed = False

    async def collection_exists(self, _name: str) -> bool:
        return self.exists

    async def create_collection(self, **kwargs: Any) -> bool:
        self.exists = True
        self.created_collection_args = kwargs
        return True

    async def create_payload_index(self, **kwargs: Any) -> None:
        self.payload_indexes.append(kwargs["field_name"])

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_qdrant_vector_store_cloud_https_initializes_tls_without_key_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QdrantVectorStore configures HTTPS remote client cleanly and never exposes API keys."""
    monkeypatch.setattr(
        AsyncQdrantRemote,
        "_check_compatibility",
        lambda *args, **kwargs: None,
    )

    synthetic_key = "synthetic-qdrant-cloud-test-token"
    store = QdrantVectorStore(
        url=QDRANT_CLOUD_URL,
        api_key=f"  {synthetic_key}  ",
        collection_name=DEFAULT_QDRANT_COLLECTION_NAME,
        dimension=EMBEDDING_DIMENSION,
    )
    try:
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
        assert store.collection_name == DEFAULT_QDRANT_COLLECTION_NAME
        assert store.dimension == EMBEDDING_DIMENSION
        assert synthetic_key not in repr(store)
        assert synthetic_key not in str(store)
        assert synthetic_key not in repr(store._client)
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_qdrant_vector_store_normalizes_whitespace_url_and_empty_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whitespace URLs are trimmed, empty/whitespace API keys become None, and explicit ports are kept."""
    monkeypatch.setattr(
        AsyncQdrantRemote,
        "_check_compatibility",
        lambda *args, **kwargs: None,
    )

    store_trimmed = QdrantVectorStore(
        url=f"  {QDRANT_CLOUD_URL}  ",
        api_key="   ",
    )
    try:
        remote = store_trimmed._client._client
        assert isinstance(remote, AsyncQdrantRemote)
        assert remote._scheme == "https"
        assert remote._https is True
        assert remote.rest_uri.startswith(QDRANT_CLOUD_URL)
        assert "api-key" not in remote._rest_headers
    finally:
        await store_trimmed.close()

    store_explicit_port = QdrantVectorStore(
        url=f"{QDRANT_CLOUD_URL}:443",
        api_key="",
    )
    try:
        remote = store_explicit_port._client._client
        assert isinstance(remote, AsyncQdrantRemote)
        assert remote._port == 443
        assert remote.rest_uri == f"{QDRANT_CLOUD_URL}:443"
        assert "api-key" not in remote._rest_headers
    finally:
        await store_explicit_port.close()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        monkeypatch.setenv("QDRANT_URL", "")
        monkeypatch.setenv("QDRANT_API_KEY", "   ")
        store_env_fallback = QdrantVectorStore()
        try:
            remote = store_env_fallback._client._client
            assert isinstance(remote, AsyncQdrantRemote)
            assert remote.rest_uri == "http://qdrant:6333"
            assert "api-key" not in remote._rest_headers
        finally:
            await store_env_fallback.close()
    assert not any("insecure connection" in str(item.message) for item in caught)


@pytest.mark.asyncio
async def test_wikime_db_main_settings_and_ensure_qdrant_with_cloud_https(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """wikime-db main.py loads QDRANT_URL/QDRANT_API_KEY with QDRANT_ENABLED=true without logging keys."""
    synthetic_key = "synthetic-qdrant-cloud-test-token"
    monkeypatch.setenv("QDRANT_PROVIDER", "cloud")
    monkeypatch.setenv("QDRANT_ENABLED", "true")
    monkeypatch.setenv("QDRANT_URL", QDRANT_CLOUD_URL)
    monkeypatch.setenv("QDRANT_API_KEY", f"  {synthetic_key}  ")
    monkeypatch.setenv("QDRANT_COLLECTION_NAME", DEFAULT_QDRANT_COLLECTION_NAME)
    monkeypatch.setenv("EMBEDDING_DIMENSION", str(EMBEDDING_DIMENSION))

    cfg = db_main.Settings()
    assert cfg.qdrant_url == QDRANT_CLOUD_URL
    assert cfg.qdrant_collection_name == DEFAULT_QDRANT_COLLECTION_NAME
    assert cfg.embedding_dimension == EMBEDDING_DIMENSION

    fake_client = _RecordingFakeAsyncQdrantClient()
    captured_kwargs: list[dict[str, Any]] = []
    store_closed = False

    def _build_fake_store(**kwargs: Any) -> QdrantVectorStore:
        captured_kwargs.append(kwargs)
        store = QdrantVectorStore(client=fake_client, **kwargs)
        orig_close = store.close

        async def _tracked_close() -> None:
            nonlocal store_closed
            store_closed = True
            await orig_close()

        monkeypatch.setattr(store, "close", _tracked_close)
        return store

    monkeypatch.setattr(vs_mod, "QdrantVectorStore", _build_fake_store)

    with caplog.at_level(logging.INFO, logger=db_main.logger.name):
        exit_code = await db_main.async_main(["ensure-qdrant"])

    assert exit_code == 0
    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["url"] == QDRANT_CLOUD_URL
    assert captured_kwargs[0]["api_key"] == synthetic_key
    assert captured_kwargs[0]["collection_name"] == DEFAULT_QDRANT_COLLECTION_NAME
    assert captured_kwargs[0]["dimension"] == EMBEDDING_DIMENSION
    assert fake_client.exists is True
    assert fake_client.created_collection_args is not None
    assert fake_client.created_collection_args["vectors_config"].size == EMBEDDING_DIMENSION
    assert tuple(fake_client.payload_indexes) == PAYLOAD_INDEX_FIELDS
    assert store_closed is True
    assert synthetic_key not in caplog.text
    assert QDRANT_CLOUD_URL in caplog.text


@pytest.mark.asyncio
async def test_wikime_db_run_ensure_qdrant_preserves_explicit_port_and_empty_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_ensure_qdrant trims URLs, avoids hardcoding :6333, and normalizes whitespace API keys."""
    fake_client = _RecordingFakeAsyncQdrantClient()
    captured_kwargs: list[dict[str, Any]] = []
    store_closed = False

    def _build_fake_store(**kwargs: Any) -> QdrantVectorStore:
        captured_kwargs.append(kwargs)
        store = QdrantVectorStore(client=fake_client, **kwargs)
        orig_close = store.close

        async def _tracked_close() -> None:
            nonlocal store_closed
            store_closed = True
            await orig_close()

        monkeypatch.setattr(store, "close", _tracked_close)
        return store

    monkeypatch.setattr(vs_mod, "QdrantVectorStore", _build_fake_store)

    await db_main.run_ensure_qdrant(
        qdrant_url=f"  {QDRANT_CLOUD_URL}:443  ",
        qdrant_api_key="   ",
        collection_name=DEFAULT_QDRANT_COLLECTION_NAME,
        dimension=EMBEDDING_DIMENSION,
        max_retries=1,
        retry_delay_seconds=0.01,
    )

    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["url"] == f"{QDRANT_CLOUD_URL}:443"
    assert captured_kwargs[0]["api_key"] is None
    assert store_closed is True
