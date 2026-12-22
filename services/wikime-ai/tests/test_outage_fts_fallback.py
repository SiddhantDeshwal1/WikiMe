"""Tests for V1_053 safe FTS-only outage fallback and retryable 400 DEGRADED classification."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from wikime_db.vector_store import VectorPoint, make_point_id

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import (
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
    make_unit_vector,
)

from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import NvidiaProviderError, NvidiaUpstreamError
from app.rag.condenser import QueryCondenser
from app.rag.pipeline import RagPipeline
from app.rag.prompts import (
    NO_ANSWER_MESSAGE,
    SEARCH_LIMITED_MISS_MESSAGE,
    SEARCH_LIMITED_NOTICE,
)
from app.rag.retriever import HybridRetriever


async def _seed_item(
    store: InMemoryKnowledgeStore,
    vec_index: FakeVectorIndex,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    text: str,
) -> dict[str, object]:
    pub = await store.publish_item_version(
        workspace_id=workspace_id,
        user_id=user_id,
        title=title,
        summary=title,
        extracted_text=text,
        chunks=[{"chunk_index": 0, "token_count": 12, "chunk_text": text}],
    )
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=pub["item"]["id"],
                item_version_id=pub["version"]["id"],
                workspace_id=workspace_id,
                user_id=user_id,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(pub["version"]["id"], "chunk", 0),
                payload={"chunk_id": str(pub["chunks"][0]["id"]), "title": title},
            )
        ]
    )
    return pub


@pytest.mark.asyncio
async def test_nvidia_400_degraded_is_retryable_without_inner_loop() -> None:
    calls = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            400,
            json={
                "status": 400,
                "title": "Bad Request",
                "detail": "Function id 'df5396b2': DEGRADED function cannot be invoked",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        client = NvidiaHttpClient(
            api_key="test-key",
            max_retries=3,
            http_client=http_client,
        )
        with pytest.raises(NvidiaUpstreamError) as exc_info:
            await client.post_json("embeddings", {"model": "m", "input": ["x"]})
    assert exc_info.value.code == "NVIDIA_MODEL_DEGRADED"
    assert exc_info.value.status_code == 400
    assert exc_info.value.retryable is True
    assert calls == 1  # Keeps worker job retryable without hot-looping inside one call


@pytest.mark.asyncio
async def test_nvidia_400_malformed_stays_non_retryable() -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"status": 400, "detail": "Invalid parameter 'foo'"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        client = NvidiaHttpClient(api_key="test-key", max_retries=2, http_client=http_client)
        with pytest.raises(NvidiaProviderError) as exc_info:
            await client.post_json("embeddings", {"model": "m"})
    assert exc_info.value.retryable is False
    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_embedding_outage_returns_verified_fts_extract_without_llm() -> None:
    ws_id, uid = uuid.uuid4(), uuid.uuid4()
    store, vec_index = InMemoryKnowledgeStore(), FakeVectorIndex()
    await _seed_item(
        store,
        vec_index,
        workspace_id=ws_id,
        user_id=uid,
        title="Atlas Retry Policy",
        text="ATLAS_RETRY_BACKOFF_MS is set to 500 in October.",
    )
    provider = FakeModelProvider()

    async def _fail_embed(*_args, **_kwargs):
        raise NvidiaUpstreamError(
            "degraded", status_code=400, retryable=True, code="NVIDIA_MODEL_DEGRADED"
        )

    provider.embed_texts = _fail_embed  # type: ignore[method-assign]
    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
    )
    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id, user_id=uid, query="ATLAS_RETRY_BACKOFF_MS"
        )
    ]
    tokens = "".join(ev.data["token"] for ev in events if ev.event == "token")
    citations = [ev.data for ev in events if ev.event == "citation"]
    done = events[-1].data

    assert SEARCH_LIMITED_NOTICE in tokens
    assert "ATLAS_RETRY_BACKOFF_MS is set to 500" in tokens
    assert "[E1]" in tokens
    assert len(citations) == 1
    assert citations[0]["title"] == "Atlas Retry Policy"
    assert done["finish_reason"] == "degraded_fts_only"
    assert done["degraded"] is True
    assert done["degraded_reason"] == "embedding_unavailable"
    assert done["effective_model"] is None
    assert len(provider.stream_calls) == 0
    assert len(provider.rerank_calls) == 0


@pytest.mark.asyncio
async def test_embedding_outage_fts_miss_reports_limited_not_absent() -> None:
    ws_id, uid = uuid.uuid4(), uuid.uuid4()
    store, vec_index = InMemoryKnowledgeStore(), FakeVectorIndex()
    await _seed_item(
        store,
        vec_index,
        workspace_id=ws_id,
        user_id=uid,
        title="Atlas Retry Policy",
        text="ATLAS_RETRY_BACKOFF_MS is set to 500.",
    )
    provider = FakeModelProvider()

    async def _fail_embed(*_args, **_kwargs):
        raise NvidiaUpstreamError(
            "degraded", status_code=400, retryable=True, code="NVIDIA_MODEL_DEGRADED"
        )

    provider.embed_texts = _fail_embed  # type: ignore[method-assign]
    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
    )
    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id, user_id=uid, query="completelyunrelatedtermxyz"
        )
    ]
    tokens = "".join(ev.data["token"] for ev in events if ev.event == "token")
    assert tokens == SEARCH_LIMITED_MISS_MESSAGE
    assert NO_ANSWER_MESSAGE not in tokens
    assert all(ev.event != "citation" for ev in events)
    assert events[-1].data["finish_reason"] == "degraded_no_match"
    assert events[-1].data["degraded_reason"] == "embedding_unavailable"
    assert len(provider.stream_calls) == 0


@pytest.mark.asyncio
async def test_retrieval_trace_exposes_threshold_miss_without_note_text(caplog: pytest.LogCaptureFixture) -> None:
    ws_id, uid = uuid.uuid4(), uuid.uuid4()
    store, vec_index = InMemoryKnowledgeStore(), FakeVectorIndex()
    pub = await _seed_item(
        store,
        vec_index,
        workspace_id=ws_id,
        user_id=uid,
        title="Private test note",
        text="Unique private phrase for the threshold test.",
    )
    provider = FakeModelProvider()
    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
            relevance_threshold=0.95,
        ),
        chat_model=provider,
    )
    request_id = str(uuid.uuid4())
    with caplog.at_level(logging.INFO, logger="app.rag.pipeline"):
        events = [
            ev
            async for ev in pipeline.stream(
                workspace_id=ws_id,
                user_id=uid,
                query="threshold test",
                request_id=request_id,
            )
        ]

    assert any(ev.event == "no_answer" for ev in events)
    trace_line = next(record.message for record in caplog.records if "retrieval_stage_trace " in record.message)
    trace = json.loads(trace_line.split("retrieval_stage_trace ", 1)[1])
    assert trace["request_ref"] == hashlib.sha256(request_id.encode()).hexdigest()[:16]
    assert trace["verified_candidates"] >= 1
    assert trace["dense_candidates"]
    assert trace["fused_candidates"] >= 1
    assert trace["fused_candidate_trace"]
    assert all("chunk_text" not in candidate for candidate in trace["dense_candidates"])
    assert all("chunk_text" not in candidate for candidate in trace["fts_candidates"])
    assert trace["reranked_survivors"] == 0
    assert trace["selected_chunk_ids"] == []
    assert str(pub["chunks"][0]["id"]) in trace["verified_chunk_ids"]
    assert trace["rerank_scores"][0]["score"] == 0.9
    assert trace["relevance_threshold"] == 0.95
    assert "Unique private phrase" not in trace_line
    assert "threshold test" not in trace_line


@pytest.mark.asyncio
async def test_reranker_timeout_uses_only_pg_fts_hits_and_blocks_dense_only() -> None:
    ws_id, uid = uuid.uuid4(), uuid.uuid4()
    store, vec_index = InMemoryKnowledgeStore(), FakeVectorIndex()
    await _seed_item(
        store,
        vec_index,
        workspace_id=ws_id,
        user_id=uid,
        title="Lexical Hit Note",
        text="PostgreSQL exact keyword zebra_config is enabled.",
    )
    await _seed_item(
        store,
        vec_index,
        workspace_id=ws_id,
        user_id=uid,
        title="Dense Only Unverified Note",
        text="Unrelated semantic neighbor without matching words.",
    )
    provider = FakeModelProvider()

    async def _timeout_rerank(*_args, **_kwargs):
        raise NvidiaUpstreamError("ReadTimeout", retryable=True)

    provider.rerank_passages = _timeout_rerank  # type: ignore[method-assign]
    retriever = HybridRetriever(
        embedding_model=provider,
        rerank_model=provider,
        vector_index=vec_index,
        memory_store=store,
    )
    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=retriever,
        chat_model=provider,
    )

    # 1. FTS hit returns ONLY the FTS-matched note, never the dense-only note
    events_hit = [
        ev
        async for ev in pipeline.stream(workspace_id=ws_id, user_id=uid, query="zebra_config")
    ]
    cites_hit = [ev.data for ev in events_hit if ev.event == "citation"]
    assert [c["title"] for c in cites_hit] == ["Lexical Hit Note"]
    assert events_hit[-1].data["finish_reason"] == "degraded_fts_only"
    assert events_hit[-1].data["degraded_reason"] == "rerank_unavailable"
    assert len(provider.stream_calls) == 0

    # 2. Dense-only hits (FTS miss) do NOT leak during reranker outage
    events_miss = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id, user_id=uid, query="paraphrasedconceptwithnolexicalmatch"
        )
    ]
    tokens_miss = "".join(ev.data["token"] for ev in events_miss if ev.event == "token")
    assert tokens_miss == SEARCH_LIMITED_MISS_MESSAGE
    assert all(ev.event != "citation" for ev in events_miss)
    assert events_miss[-1].data["finish_reason"] == "degraded_no_match"


@pytest.mark.asyncio
async def test_outage_fallback_enforces_cross_user_and_stale_version_isolation() -> None:
    ws_id, owner_id, other_user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    store, vec_index = InMemoryKnowledgeStore(), FakeVectorIndex()
    pub = await _seed_item(
        store,
        vec_index,
        workspace_id=ws_id,
        user_id=owner_id,
        title="Secret Owner Note",
        text="Owner confidential token_alpha_99.",
    )
    provider = FakeModelProvider()

    async def _fail_embed(*_args, **_kwargs):
        raise NvidiaUpstreamError("degraded", status_code=400, retryable=True)

    provider.embed_texts = _fail_embed  # type: ignore[method-assign]
    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
    )

    # Cross-user sees nothing leaked
    other_events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id, user_id=other_user_id, query="token_alpha_99"
        )
    ]
    assert all(ev.event != "citation" for ev in other_events)
    assert other_events[-1].data["finish_reason"] == "degraded_no_match"

    # Supersede / mark version stale -> owner no longer sees stale version in fallback
    store.versions[pub["version"]["id"]]["status"] = "SUPERSEDED"
    store.items[pub["item"]["id"]]["current_version_id"] = uuid.uuid4()
    stale_events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id, user_id=owner_id, query="token_alpha_99"
        )
    ]
    assert all(ev.event != "citation" for ev in stale_events)
    assert stale_events[-1].data["finish_reason"] == "degraded_no_match"
