"""Unit tests for Cloudflare Workers AI adapters and CompositeModelProvider (V1_053)."""

from __future__ import annotations

import json
import math
from typing import Any

import httpx
import pytest
from app.config import Settings, embedding_fingerprint_from_settings
from app.nvidia.schemas import (
    NvidiaAuthError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
)
from app.providers import (
    CloudflareEmbeddingAdapter,
    CloudflareHttpClient,
    CloudflareRerankAdapter,
    CompositeModelProvider,
    build_model_provider,
)


def _make_mock_client(handler: Any) -> CloudflareHttpClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport)
    return CloudflareHttpClient(
        account_id="a" * 32,
        api_token="test-token",
        base_url="https://api.cloudflare.com/client/v4",
        http_client=http_client,
    )


@pytest.mark.asyncio
async def test_cloudflare_embed_batches_and_validates_dim() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append({"url": str(request.url), "text_len": len(body["text"])})
        vecs = [[0.25] * 4 for _ in body["text"]]
        return httpx.Response(200, json={"success": True, "result": {"data": vecs}})

    client = _make_mock_client(handler)
    adapter = CloudflareEmbeddingAdapter(
        client,
        default_model="@cf/baai/bge-m3",
        expected_dimension=4,
        batch_size=2,
    )
    out = await adapter.embed_texts(["a", "b", "c"], input_type="passage")
    assert len(out) == 3
    assert all(len(v) == 4 for v in out)
    assert len(calls) == 2
    assert calls[0]["url"].endswith("/accounts/" + "a" * 32 + "/ai/run/@cf/baai/bge-m3")
    assert await adapter.embed_texts([], input_type="query") == []


@pytest.mark.asyncio
async def test_cloudflare_embed_rejects_mismatch_and_non_finite() -> None:
    def mismatch_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "result": {"data": [[0.1, 0.2]]}})

    adapter = CloudflareEmbeddingAdapter(_make_mock_client(mismatch_handler), expected_dimension=4)
    with pytest.raises(NvidiaUpstreamError, match="dimension mismatch"):
        await adapter.embed_texts(["hello"], input_type="query")

    def nan_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content='{"success": true, "result": {"data": [[0.1, NaN, 0.2, 0.3]]}}',
            headers={"content-type": "application/json"},
        )

    adapter_nan = CloudflareEmbeddingAdapter(_make_mock_client(nan_handler), expected_dimension=4)
    with pytest.raises(NvidiaUpstreamError, match="non-finite"):
        await adapter_nan.embed_texts(["hello"], input_type="query")

    def bool_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "result": {"data": [[True, 0.1, 0.2, 0.3]]}})

    adapter_bool = CloudflareEmbeddingAdapter(_make_mock_client(bool_handler), expected_dimension=4)
    with pytest.raises(NvidiaUpstreamError, match="boolean"):
        await adapter_bool.embed_texts(["hello"], input_type="query")


@pytest.mark.asyncio
async def test_cloudflare_rerank_sorts_and_preserves_probability() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["query"] == "atlas backoff"
        assert len(body["contexts"]) == 3
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "response": [
                        {"id": 0, "score": 0.12},
                        {"id": 2, "score": 0.94},
                        {"id": 1, "score": 0.45},
                    ]
                },
            },
        )

    adapter = CloudflareRerankAdapter(_make_mock_client(handler))
    res = await adapter.rerank_passages("atlas backoff", ["p0", "p1", "p2"], top_n=2)
    assert adapter.score_format == "probability"
    assert [(r.index, r.score, r.raw_score_kind) for r in res] == [
        (2, 0.94, "probability"),
        (1, 0.45, "probability"),
    ]
    assert await adapter.rerank_passages("q", []) == []


@pytest.mark.asyncio
async def test_cloudflare_error_taxonomy_mapping() -> None:
    for status_code, exc_cls in (
        (401, NvidiaAuthError),
        (403, NvidiaAuthError),
        (429, NvidiaRateLimitError),
        (503, NvidiaUpstreamError),
    ):
        def make_handler(code: int):
            def _h(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(code, json={"success": False, "errors": []})

            return _h

        client = _make_mock_client(make_handler(status_code))
        adapter = CloudflareEmbeddingAdapter(client, expected_dimension=4)
        with pytest.raises(exc_cls):
            await adapter.embed_texts(["x"], input_type="query")


@pytest.mark.asyncio
async def test_cloudflare_transport_error_maps_retryable_upstream() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = CloudflareRerankAdapter(_make_mock_client(handler))
    with pytest.raises(NvidiaUpstreamError) as exc_info:
        await adapter.rerank_passages("q", ["doc"])
    assert exc_info.value.retryable is True


def test_embedding_fingerprint_reflects_provider_and_dim() -> None:
    nv_cfg = Settings(
        EMBEDDING_PROVIDER="nvidia-nim",
        EMBEDDING_MODEL="nvidia/nemotron-3.5-embed-1b",
        EMBEDDING_DIMENSION=2048,
    )
    cf_cfg = Settings(
        EMBEDDING_PROVIDER="cloudflare",
        EMBEDDING_MODEL="@cf/baai/bge-m3",
        EMBEDDING_DIMENSION=1024,
    )
    nv_fp = embedding_fingerprint_from_settings(nv_cfg)
    cf_fp = embedding_fingerprint_from_settings(cf_cfg)
    assert nv_fp.provider == "nvidia-nim"
    assert cf_fp.provider == "cloudflare"
    assert cf_fp.dimension == 1024
    assert nv_fp.generation_fingerprint != cf_fp.generation_fingerprint
    assert math.isfinite(cf_fp.dimension)


def test_build_model_provider_returns_composite_for_cloudflare() -> None:
    cfg = Settings(
        NVIDIA_API_KEY="nv-test",
        EMBEDDING_PROVIDER="cloudflare",
        RERANK_PROVIDER="cloudflare",
        EMBEDDING_MODEL="@cf/baai/bge-m3",
        RERANK_MODEL="@cf/baai/bge-reranker-base",
        EMBEDDING_DIMENSION=1024,
        CLOUDFLARE_ACCOUNT_ID="b" * 32,
        CLOUDFLARE_API_TOKEN="cf-test",
    )
    provider = build_model_provider(cfg)
    assert isinstance(provider, CompositeModelProvider)
    assert provider.score_format == "probability"


def test_build_model_provider_requires_cloudflare_credentials() -> None:
    cfg = Settings(
        NVIDIA_API_KEY="nv-test",
        EMBEDDING_PROVIDER="cloudflare",
        RERANK_PROVIDER="cloudflare",
        CLOUDFLARE_ACCOUNT_ID="",
        CLOUDFLARE_API_TOKEN="",
    )
    with pytest.raises(ValueError, match="CLOUDFLARE_ACCOUNT_ID"):
        build_model_provider(cfg)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entries", "expected_code"),
    [
        ([{"id": "abc", "score": 0.5}], "CLOUDFLARE_RERANK_INVALID_ID"),
        ([{"id": True, "score": 0.5}], "CLOUDFLARE_RERANK_INVALID_ID"),
        ([{"id": 1.5, "score": 0.5}], "CLOUDFLARE_RERANK_INVALID_ID"),
        ([{"id": -1, "score": 0.5}], "CLOUDFLARE_RERANK_INDEX_OUT_OF_RANGE"),
        ([{"id": 9, "score": 0.5}], "CLOUDFLARE_RERANK_INDEX_OUT_OF_RANGE"),
        (
            [{"id": 0, "score": 0.2}, {"id": 0, "score": 0.8}, {"id": 1, "score": 0.3}],
            "CLOUDFLARE_RERANK_DUPLICATE_ID",
        ),
        (
            [{"id": 0, "score": 0.2}, {"id": 2, "score": 0.8}],
            "CLOUDFLARE_RERANK_INCOMPLETE_RESPONSE",
        ),
        (
            [{"id": 0, "score": -0.01}, {"id": 1, "score": 0.5}, {"id": 2, "score": 0.6}],
            "RERANK_SCORE_OUT_OF_RANGE",
        ),
        (
            [{"id": 0, "score": 1.05}, {"id": 1, "score": 0.5}, {"id": 2, "score": 0.6}],
            "RERANK_SCORE_OUT_OF_RANGE",
        ),
    ],
)
async def test_cloudflare_rerank_rejects_malformed_responses(
    entries: list[dict[str, Any]],
    expected_code: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "result": {"response": entries}})

    adapter = CloudflareRerankAdapter(_make_mock_client(handler))
    with pytest.raises(NvidiaUpstreamError) as exc_info:
        await adapter.rerank_passages("q", ["p0", "p1", "p2"])
    assert exc_info.value.code == expected_code
