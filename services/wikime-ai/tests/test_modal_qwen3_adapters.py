"""Unit tests for Modal Qwen3 embedding/reranking adapters, routing, config, and prewarm."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
import pytest
from app.config import (
    RerankScoringConfig,
    Settings,
    embedding_fingerprint_from_settings,
    rerank_scoring_config_from_settings,
)
from app.nvidia.schemas import (
    NvidiaAuthError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
)
from app.providers import (
    CloudflareEmbeddingAdapter,
    CloudflareRerankAdapter,
    CompositeModelProvider,
    ModalEmbeddingAdapter,
    ModalQwen3HttpClient,
    ModalRerankAdapter,
    build_model_provider,
)
from app.rag.knowledge_first_retriever import AnalyzedQuery, KnowledgeFirstRetriever
from app.rag.retriever import HybridRetriever

_SECRET_KEY = "super-secret-modal-token-do-not-log"


def _make_modal_client(
    handler: Any,
    *,
    base_url: str = "https://modal.example.test",
    api_key: str = _SECRET_KEY,
    max_retries: int = 2,
    timeout_seconds: float = 150.0,
) -> ModalQwen3HttpClient:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ModalQwen3HttpClient(
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        http_client=http_client,
    )


@pytest.mark.asyncio
async def test_modal_embed_batches_sorts_out_of_order_and_scopes_instruction() -> None:
    recorded_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://modal.example.test/v1/embeddings"
        assert request.headers["authorization"] == f"Bearer {_SECRET_KEY}"
        body = json.loads(request.content.decode("utf-8"))
        recorded_payloads.append(body)
        n = len(body["input"])
        # Return indices reversed to verify sorting by index.
        data = [
            {"index": n - 1 - pos, "embedding": [float(n - 1 - pos) + 0.25, 0.5, 0.75, 1.0]}
            for pos in range(n)
        ]
        return httpx.Response(200, json={"data": data})

    adapter = ModalEmbeddingAdapter(
        _make_modal_client(handler),
        default_model="Qwen/Qwen3-Embedding-4B",
        expected_dimension=4,
        batch_size=2,
        query_instruction="Retrieve passages for query",
    )

    assert await adapter.embed_texts([], input_type="query") == []
    assert recorded_payloads == []

    passages = await adapter.embed_texts(["p0", "p1", "p2"], input_type="passage")
    assert len(passages) == 3
    assert passages[0][0] == 0.25
    assert passages[1][0] == 1.25
    assert passages[2][0] == 0.25
    assert len(recorded_payloads) == 2
    for payload in recorded_payloads:
        assert payload["model"] == "Qwen/Qwen3-Embedding-4B"
        assert payload["input_type"] == "passage"
        assert payload["dimensions"] == 4
        assert payload["encoding_format"] == "float"
        assert payload["truncate"] is True
        assert "instruction" not in payload

    queries = await adapter.embed_texts(["q0"], input_type="query")
    assert len(queries) == 1
    assert recorded_payloads[-1]["input_type"] == "query"
    assert recorded_payloads[-1]["instruction"] == "Retrieve passages for query"

    with pytest.raises(ValueError, match="empty"):
        await adapter.embed_texts(["  "], input_type="query")


@pytest.mark.asyncio
async def test_modal_embed_validation_guards() -> None:
    def dim_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    with pytest.raises(NvidiaUpstreamError) as dim_exc:
        await ModalEmbeddingAdapter(
            _make_modal_client(dim_handler), expected_dimension=4
        ).embed_texts(["x"], input_type="query")
    assert dim_exc.value.code == "EMBEDDING_DIMENSION_MISMATCH"
    assert dim_exc.value.retryable is False

    def nan_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content='{"data": [{"index": 0, "embedding": [0.1, NaN, 0.2, 0.3]}]}',
            headers={"content-type": "application/json"},
        )

    with pytest.raises(NvidiaUpstreamError) as nan_exc:
        await ModalEmbeddingAdapter(
            _make_modal_client(nan_handler), expected_dimension=4
        ).embed_texts(["x"], input_type="query")
    assert nan_exc.value.code == "EMBEDDING_INVALID_FLOAT"

    def inf_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content='{"data": [{"index": 0, "embedding": [0.1, Infinity, 0.2, 0.3]}]}',
            headers={"content-type": "application/json"},
        )

    with pytest.raises(NvidiaUpstreamError) as inf_exc:
        await ModalEmbeddingAdapter(
            _make_modal_client(inf_handler), expected_dimension=4
        ).embed_texts(["x"], input_type="query")
    assert inf_exc.value.code == "EMBEDDING_INVALID_FLOAT"

    def bool_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [True, 0.1, 0.2, 0.3]}]}
        )

    with pytest.raises(NvidiaUpstreamError) as bool_exc:
        await ModalEmbeddingAdapter(
            _make_modal_client(bool_handler), expected_dimension=4
        ).embed_texts(["x"], input_type="query")
    assert bool_exc.value.code == "EMBEDDING_INVALID_FLOAT"

    def zero_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.0, 0.0, 0.0, 0.0]}]}
        )

    with pytest.raises(NvidiaUpstreamError) as zero_exc:
        await ModalEmbeddingAdapter(
            _make_modal_client(zero_handler), expected_dimension=4
        ).embed_texts(["x"], input_type="query")
    assert zero_exc.value.code == "EMBEDDING_ZERO_VECTOR"

    def dup_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]},
                    {"index": 0, "embedding": [0.5, 0.6, 0.7, 0.8]},
                ]
            },
        )

    with pytest.raises(NvidiaUpstreamError) as dup_exc:
        await ModalEmbeddingAdapter(
            _make_modal_client(dup_handler), expected_dimension=4
        ).embed_texts(["a", "b"], input_type="passage")
    assert dup_exc.value.code == "MODAL_EMBEDDING_DUPLICATE_INDEX"


@pytest.mark.asyncio
async def test_modal_http_error_taxonomy_retries_and_no_secret_leak(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    for status_code in (401, 403):
        calls = 0

        def auth_handler(_req: httpx.Request, code: int = status_code) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(code, json={"error": "bad key"})

        adapter = ModalEmbeddingAdapter(_make_modal_client(auth_handler), expected_dimension=4)
        with pytest.raises(NvidiaAuthError) as auth_exc:
            await adapter.embed_texts(["x"], input_type="query")
        assert calls == 1
        assert _SECRET_KEY not in str(auth_exc.value)

    # 429 with Retry-After recovers on second attempt
    attempts_429 = 0

    def handler_429(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts_429
        attempts_429 += 1
        if attempts_429 == 1:
            return httpx.Response(429, headers={"Retry-After": "0.1"}, json={})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]}]})

    out = await ModalEmbeddingAdapter(
        _make_modal_client(handler_429), expected_dimension=4
    ).embed_texts(["x"], input_type="query")
    assert attempts_429 == 2
    assert len(out) == 1

    # 429 exhaustion raises NvidiaRateLimitError
    def always_429(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0.1"}, json={})

    with pytest.raises(NvidiaRateLimitError) as rl_exc:
        await ModalEmbeddingAdapter(
            _make_modal_client(always_429, max_retries=1), expected_dimension=4
        ).embed_texts(["x"], input_type="query")
    assert _SECRET_KEY not in str(rl_exc.value)

    # 503 recovers on retry
    attempts_503 = 0

    def handler_503(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts_503
        attempts_503 += 1
        if attempts_503 == 1:
            return httpx.Response(503, json={"error": "cold"})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]}]})

    out_503 = await ModalEmbeddingAdapter(
        _make_modal_client(handler_503), expected_dimension=4
    ).embed_texts(["x"], input_type="query")
    assert attempts_503 == 2
    assert len(out_503) == 1
    assert _SECRET_KEY not in caplog.text


@pytest.mark.asyncio
async def test_modal_rerank_ranks_by_raw_score_and_applies_top_n() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://modal.example.test/v1/rerank"
        captured.update(json.loads(request.content.decode("utf-8")))
        # Both index 0 and index 2 saturate at probability=1.0; raw_score breaks order!
        # Index 1 and 3 tie on raw_score; lower index (1) must come first.
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 0, "raw_score": 18.0, "probability": 1.0},
                    {"index": 3, "raw_score": 1.5, "probability": 0.82},
                    {"index": 2, "raw_score": 25.0, "probability": 1.0},
                    {"index": 1, "raw_score": 1.5, "probability": 0.82},
                ]
            },
        )

    adapter = ModalRerankAdapter(
        _make_modal_client(handler),
        default_model="Qwen/Qwen3-Reranker-0.6B",
        query_instruction="Retrieve relevant passages",
    )
    assert adapter.score_format == "logit"

    res = await adapter.rerank_passages("atlas", ["p0", "p1", "p2", "p3"], top_n=3)
    assert captured["model"] == "Qwen/Qwen3-Reranker-0.6B"
    assert captured["query"] == "atlas"
    assert captured["documents"] == [
        {"id": "0", "text": "p0"},
        {"id": "1", "text": "p1"},
        {"id": "2", "text": "p2"},
        {"id": "3", "text": "p3"},
    ]
    assert captured["instruction"] == "Retrieve relevant passages"
    assert captured["truncate"] is True
    assert "top_n" not in captured

    assert [(r.index, r.raw_score, r.score, r.raw_score_kind) for r in res] == [
        (2, 25.0, 1.0, "logit"),
        (0, 18.0, 1.0, "logit"),
        (1, 1.5, 0.82, "logit"),
    ]
    assert await adapter.rerank_passages("q", []) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entries", "expected_code"),
    [
        ([{"index": 0, "raw_score": 1.0, "probability": 0.7}], "MODAL_RERANK_INCOMPLETE_RESPONSE"),
        (
            [
                {"index": 0, "raw_score": 1.0, "probability": 0.7},
                {"index": 0, "raw_score": 0.5, "probability": 0.6},
            ],
            "MODAL_RERANK_DUPLICATE_INDEX",
        ),
        (
            [
                {"index": 0, "raw_score": 1.0, "probability": 0.7},
                {"index": 5, "raw_score": 0.5, "probability": 0.6},
            ],
            "MODAL_RERANK_INVALID_INDEX",
        ),
        (
            [
                {"index": True, "raw_score": 1.0, "probability": 0.7},
                {"index": 1, "raw_score": 0.5, "probability": 0.6},
            ],
            "MODAL_RERANK_INVALID_INDEX",
        ),
        (
            [
                {"index": 0, "raw_score": 1.0, "probability": 1.2},
                {"index": 1, "raw_score": 0.5, "probability": 0.6},
            ],
            "MODAL_RERANK_PROBABILITY_OUT_OF_RANGE",
        ),
    ],
)
async def test_modal_rerank_rejects_malformed_responses_and_cap(
    entries: list[dict[str, Any]],
    expected_code: str,
) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": entries})

    adapter = ModalRerankAdapter(_make_modal_client(handler), max_candidates=50)
    with pytest.raises(NvidiaUpstreamError) as exc_info:
        await adapter.rerank_passages("q", ["p0", "p1"])
    assert exc_info.value.code == expected_code

    with pytest.raises(ValueError, match="max_candidates"):
        await adapter.rerank_passages("q", [f"p{i}" for i in range(51)])


@pytest.mark.asyncio
async def test_modal_rerank_prewarm_success_and_failure_isolation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    seen_warm: dict[str, Any] = {}

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_warm["url"] = str(request.url)
        seen_warm["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"status": "warm"})

    ok_adapter = ModalRerankAdapter(_make_modal_client(ok_handler))
    assert await ok_adapter.prewarm() is True
    assert seen_warm["url"] == "https://modal.example.test/warm"
    assert "documents" not in seen_warm["body"]

    def fail_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "still booting"})

    assert await ModalRerankAdapter(_make_modal_client(fail_handler)).prewarm() is False

    def err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout {_SECRET_KEY}", request=request)

    assert await ModalRerankAdapter(_make_modal_client(err_handler)).prewarm() is False
    assert _SECRET_KEY not in caplog.text


@pytest.mark.asyncio
async def test_composite_model_provider_independent_routing_and_prewarm() -> None:
    both_modal = build_model_provider(
        Settings(
            _env_file=None,
            NVIDIA_API_KEY="nv-test",
            EMBEDDING_PROVIDER="modal-qwen3",
            RERANK_PROVIDER="modal-qwen3",
            EMBEDDING_API_BASE_URL="https://embed.modal.test",
            EMBEDDING_API_KEY="emb-key",
            RERANK_API_BASE_URL="https://rerank.modal.test",
            RERANK_API_KEY="rr-key",
        )
    )
    assert isinstance(both_modal, CompositeModelProvider)
    assert isinstance(both_modal._embedding, ModalEmbeddingAdapter)
    assert isinstance(both_modal._rerank, ModalRerankAdapter)
    assert both_modal.score_format == "logit"

    mixed_a = build_model_provider(
        Settings(
            _env_file=None,
            NVIDIA_API_KEY="nv-test",
            EMBEDDING_PROVIDER="modal-qwen3",
            RERANK_PROVIDER="cloudflare",
            EMBEDDING_API_BASE_URL="https://embed.modal.test",
            EMBEDDING_API_KEY="emb-key",
            CLOUDFLARE_ACCOUNT_ID="c" * 32,
            CLOUDFLARE_API_TOKEN="cf-key",
        )
    )
    assert isinstance(mixed_a, CompositeModelProvider)
    assert isinstance(mixed_a._embedding, ModalEmbeddingAdapter)
    assert isinstance(mixed_a._rerank, CloudflareRerankAdapter)
    assert mixed_a.score_format == "probability"
    assert await mixed_a.prewarm_reranker() is False

    mixed_b = build_model_provider(
        Settings(
            _env_file=None,
            NVIDIA_API_KEY="nv-test",
            EMBEDDING_PROVIDER="cloudflare",
            RERANK_PROVIDER="modal-qwen3",
            CLOUDFLARE_ACCOUNT_ID="c" * 32,
            CLOUDFLARE_API_TOKEN="cf-key",
            RERANK_API_BASE_URL="https://rerank.modal.test",
            RERANK_API_KEY="rr-key",
        )
    )
    assert isinstance(mixed_b, CompositeModelProvider)
    assert isinstance(mixed_b._embedding, CloudflareEmbeddingAdapter)
    assert isinstance(mixed_b._rerank, ModalRerankAdapter)
    assert mixed_b.score_format == "logit"

    # Cleanup pooled clients
    async with both_modal, mixed_a, mixed_b:
        pass


@pytest.mark.asyncio
async def test_build_model_provider_without_reranker_skips_rerank_secrets() -> None:
    modal_embed_only = build_model_provider(
        Settings(
            _env_file=None,
            NVIDIA_API_KEY="nv-test",
            EMBEDDING_PROVIDER="modal-qwen3",
            RERANK_PROVIDER="modal-qwen3",
            EMBEDDING_API_BASE_URL="https://embed.modal.test",
            EMBEDDING_API_KEY="emb-key",
            RERANK_API_BASE_URL="https://rerank.modal.test",
            RERANK_API_KEY="",
        ),
        include_reranker=False,
    )
    assert isinstance(modal_embed_only, CompositeModelProvider)
    assert isinstance(modal_embed_only._embedding, ModalEmbeddingAdapter)
    assert modal_embed_only._rerank is None
    assert modal_embed_only.score_format == "disabled"
    assert await modal_embed_only.prewarm_reranker() is False
    with pytest.raises(RuntimeError, match="Reranker is disabled"):
        await modal_embed_only.rerank_passages("atlas", ["p0"])
    await modal_embed_only.aclose()

    nvidia_embed_cf_rerank = build_model_provider(
        Settings(
            _env_file=None,
            NVIDIA_API_KEY="nv-test",
            EMBEDDING_PROVIDER="nvidia-nim",
            RERANK_PROVIDER="cloudflare",
            CLOUDFLARE_ACCOUNT_ID="",
            CLOUDFLARE_API_TOKEN="",
        ),
        include_reranker=False,
    )
    assert isinstance(nvidia_embed_cf_rerank, CompositeModelProvider)
    assert nvidia_embed_cf_rerank._rerank is None
    assert nvidia_embed_cf_rerank._closables == []
    with pytest.raises(RuntimeError, match="Reranker is disabled"):
        await nvidia_embed_cf_rerank.rerank_passages("atlas", ["p0"])
    await nvidia_embed_cf_rerank.aclose()


def test_config_defaults_fingerprint_and_scoring_config() -> None:
    cfg_default = Settings(_env_file=None)
    assert cfg_default.EMBEDDING_PROVIDER == "nvidia-nim"
    assert cfg_default.RERANK_PROVIDER == "nvidia-nim"
    assert cfg_default.MAX_RERANK_CANDIDATES == 50
    assert cfg_default.EMBEDDING_REQUEST_TIMEOUT_SECONDS == 150.0
    assert cfg_default.RERANK_REQUEST_TIMEOUT_SECONDS == 150.0
    assert cfg_default.EMBEDDING_MAX_BATCH_SIZE == 32
    assert cfg_default.RERANK_PREWARM_ENABLED is True
    assert cfg_default.RERANK_PREWARM_TIMEOUT_SECONDS == 90.0

    m1 = Settings(
        _env_file=None,
        EMBEDDING_PROVIDER="modal-qwen3",
        EMBEDDING_MODEL="Qwen/Qwen3-Embedding-4B",
        EMBEDDING_MODEL_VERSION="rev-1",
        EMBEDDING_DIMENSION=1024,
        EMBEDDING_QUERY_INSTRUCTION="Instruction A",
    )
    m2 = Settings(
        _env_file=None,
        EMBEDDING_PROVIDER="modal-qwen3",
        EMBEDDING_MODEL="Qwen/Qwen3-Embedding-4B",
        EMBEDDING_MODEL_VERSION="rev-2",
        EMBEDDING_DIMENSION=1024,
        EMBEDDING_QUERY_INSTRUCTION="Instruction A",
    )
    m3 = Settings(
        _env_file=None,
        EMBEDDING_PROVIDER="modal-qwen3",
        EMBEDDING_MODEL="Qwen/Qwen3-Embedding-4B",
        EMBEDDING_MODEL_VERSION="rev-1",
        EMBEDDING_DIMENSION=1024,
        EMBEDDING_QUERY_INSTRUCTION="Instruction B",
    )
    fp1 = embedding_fingerprint_from_settings(m1)
    fp2 = embedding_fingerprint_from_settings(m2)
    fp3 = embedding_fingerprint_from_settings(m3)
    assert fp1.model_version == "rev-1"
    assert ":instr=" in fp1.query_input_type
    assert fp1.generation_fingerprint != fp2.generation_fingerprint
    assert fp1.generation_fingerprint != fp3.generation_fingerprint

    sc = rerank_scoring_config_from_settings(
        Settings(
            _env_file=None,
            RERANK_PROVIDER="modal-qwen3",
            RERANK_MODEL="Qwen/Qwen3-Reranker-0.6B",
            RERANK_MODEL_VERSION="rerank-rev-1",
            RERANK_SCORING_METHOD="yes_no_logit_diff_v1",
            RERANK_THRESHOLD_VERSION="uncalibrated-v1",
            RERANK_RELEVANCE_THRESHOLD=0.42,
            MAX_RERANK_CANDIDATES=50,
        )
    )
    assert isinstance(sc, RerankScoringConfig)
    assert sc.provider == "modal-qwen3"
    assert sc.model == "Qwen/Qwen3-Reranker-0.6B"
    assert sc.model_version == "rerank-rev-1"
    assert sc.scoring_method == "yes_no_logit_diff_v1"
    assert sc.threshold_version == "uncalibrated-v1"
    assert sc.threshold == 0.42
    assert sc.candidate_cap == 50


@pytest.mark.asyncio
async def test_knowledge_first_retriever_prewarms_concurrently_and_isolates_failure() -> None:
    prewarm_started = asyncio.Event()
    embed_started = asyncio.Event()
    overlap_observed = False

    class _FakeMemoryStore:
        async def list_memories(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
            return ([{"id": "m1", "lifecycle_status": "INDEXED", "title": "Atlas"}], 1)

        async def get_memory_detail(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "version": {"id": "v1", "extracted_text": "# Atlas\nRetry backoff is 30 seconds."},
                "sources": [],
            }

        async def search_chunks_fts(self, **kwargs: Any) -> list[dict[str, Any]]:
            return []

        async def verify_indexed_chunks(self, **kwargs: Any) -> list[dict[str, Any]]:
            return []

    class _FakeVectorIndex:
        async def search(self, **kwargs: Any) -> list[Any]:
            return []

    class _FakeModel:
        async def prewarm(self) -> bool:
            prewarm_started.set()
            await asyncio.wait_for(embed_started.wait(), timeout=1.0)
            raise RuntimeError("warm failed")

        async def embed_texts(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
            nonlocal overlap_observed
            embed_started.set()
            await asyncio.wait_for(prewarm_started.wait(), timeout=1.0)
            overlap_observed = prewarm_started.is_set() and embed_started.is_set()
            return [[0.5, 0.5, 0.5, 0.5]]

        async def rerank_passages(self, query: str, passages: list[str], **kwargs: Any) -> list[Any]:
            return []

    fake_model = _FakeModel()
    retriever = KnowledgeFirstRetriever(
        embedding_model=fake_model,  # type: ignore[arg-type]
        rerank_model=fake_model,  # type: ignore[arg-type]
        vector_index=_FakeVectorIndex(),
        memory_store=_FakeMemoryStore(),
        prewarm_enabled=True,
        prewarm_timeout_seconds=5.0,
    )
    analyzed = AnalyzedQuery(
        direct_intent="knowledge_search",
        original_query="Atlas retry backoff",
        search_query="Atlas retry backoff",
        subquestions=["Atlas retry backoff"],
        content_tokens=["atlas", "retry", "backoff"],
    )
    result = await retriever.retrieve(workspace_id="ws-1", user_id="u-1", analyzed=analyzed)
    assert overlap_observed is True
    assert result.degraded is False


@pytest.mark.asyncio
async def test_hybrid_retriever_prewarms_concurrently_and_isolates_failure() -> None:
    prewarm_started = asyncio.Event()
    embed_started = asyncio.Event()
    overlap_observed = False

    class _FakeStore:
        async def search_chunks_fts(self, **kwargs: Any) -> list[dict[str, Any]]:
            return []

        async def verify_indexed_chunks(self, **kwargs: Any) -> list[dict[str, Any]]:
            return []

        async def fetch_adjacent_chunks(self, **kwargs: Any) -> list[dict[str, Any]]:
            return []

    class _FakeVectorIndex:
        async def search(self, **kwargs: Any) -> list[Any]:
            return []

    class _FakeModel:
        async def prewarm(self) -> bool:
            prewarm_started.set()
            await asyncio.wait_for(embed_started.wait(), timeout=1.0)
            raise RuntimeError("warm failed")

        async def embed_texts(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
            nonlocal overlap_observed
            embed_started.set()
            await asyncio.wait_for(prewarm_started.wait(), timeout=1.0)
            overlap_observed = prewarm_started.is_set() and embed_started.is_set()
            return [[0.5, 0.5, 0.5, 0.5]]

        async def rerank_passages(self, query: str, passages: list[str], **kwargs: Any) -> list[Any]:
            return []

    fake_model = _FakeModel()
    retriever = HybridRetriever(
        embedding_model=fake_model,  # type: ignore[arg-type]
        rerank_model=fake_model,  # type: ignore[arg-type]
        vector_index=_FakeVectorIndex(),  # type: ignore[arg-type]
        memory_store=_FakeStore(),
        prewarm_enabled=True,
        prewarm_timeout_seconds=5.0,
    )
    result = await retriever.retrieve(
        workspace_id="ws-1",
        user_id="u-1",
        query="Atlas retry backoff",
    )
    assert overlap_observed is True
    assert result.passages == []
