"""Tests for QueryCondenser, HybridRetriever, RagPipeline, and FastAPI internal RAG/search routes."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import httpx
import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.nvidia.schemas import NvidiaRateLimitError, NvidiaUpstreamError, RerankResult  # noqa: E402
from app.rag import (  # noqa: E402
    NO_ANSWER_MESSAGE,
    HybridRetriever,
    QueryCondenser,
    RagPipeline,
)
from conftest import (  # noqa: E402
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
    make_unit_vector,
)
from wikime_db.vector_store import VectorPoint, make_point_id  # noqa: E402


def _parse_sse_events(body_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body_text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = ""
        ev_data = {}
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                ev_data = json.loads(line[len("data:") :].strip())
        if ev_name:
            events.append((ev_name, ev_data))
    return events


@pytest.mark.asyncio
async def test_hybrid_rrf_deduplicates_summary_and_chunk_and_excludes_deleted_or_superseded() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    other_uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    # 1. Active indexed item with 2 chunks (chunk 0 + adjacent chunk 1)
    src_id = uuid.uuid4()
    pub_active = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Advisory Lock Design",
        summary="WikiMe serializes publish writes with pg_advisory_xact_lock.",
        extracted_text="Full text",
        chunks=[
            {
                "chunk_index": 0,
                "upload_source_id": src_id,
                "source_filename": "locks.md",
                "page_number": 2,
                "section_heading": "Locking",
                "token_count": 20,
                "chunk_text": "pg_advisory_xact_lock serializes workspace writes safely.",
            },
            {
                "chunk_index": 1,
                "upload_source_id": src_id,
                "source_filename": "locks.md",
                "page_number": 2,
                "section_heading": "Locking",
                "token_count": 20,
                "chunk_text": "Other tenants are never blocked by this transaction-scoped lock.",
            },
        ],
    )
    active_item_id = pub_active["item"]["id"]
    active_ver_id = pub_active["version"]["id"]
    active_chunk0_id = pub_active["chunks"][0]["id"]

    # 2. Superseded version / deleted item still lingering in Qdrant (must be excluded by PG!)
    deleted_pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Deleted Secret Note",
        summary="Should never leak.",
        extracted_text="Deleted content",
        chunks=[
            {
                "chunk_index": 0,
                "token_count": 10,
                "chunk_text": "pg_advisory_xact_lock old deleted note.",
            }
        ],
    )
    deleted_item_id = deleted_pub["item"]["id"]
    deleted_ver_id = deleted_pub["version"]["id"]
    deleted_chunk_id = deleted_pub["chunks"][0]["id"]
    store.items[deleted_item_id]["lifecycle_status"] = "DELETED"
    store.items[deleted_item_id]["deleted_at"] = store.items[deleted_item_id]["updated_at"]

    # 3. Other user's item in Qdrant (must be excluded by both Qdrant filter & PG!)
    other_pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=other_uid,
        title="Other User Note",
        summary="Private note.",
        extracted_text="Private",
        chunks=[{"chunk_index": 0, "token_count": 8, "chunk_text": "pg_advisory_xact_lock private."}],
    )

    # Upsert summary + chunk 0 for active, deleted, and other user into Qdrant
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=active_item_id,
                item_version_id=active_ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=make_unit_vector(),
                point_id=make_point_id(active_ver_id, "summary"),
            ),
            VectorPoint(
                item_id=active_item_id,
                item_version_id=active_ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(active_ver_id, "chunk", 0),
                payload={"chunk_id": str(active_chunk0_id)},
            ),
            VectorPoint(
                item_id=deleted_item_id,
                item_version_id=deleted_ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(deleted_ver_id, "chunk", 0),
                payload={"chunk_id": str(deleted_chunk_id)},
            ),
            VectorPoint(
                item_id=other_pub["item"]["id"],
                item_version_id=other_pub["version"]["id"],
                workspace_id=ws_id,
                user_id=other_uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(other_pub["version"]["id"], "chunk", 0),
                payload={"chunk_id": str(other_pub["chunks"][0]["id"])},
            ),
        ]
    )

    retriever = HybridRetriever(
        embedding_model=provider,
        rerank_model=provider,
        vector_index=vec_index,
        memory_store=store,
        relevance_threshold=0.35,
    )
    res = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        query="How does pg_advisory_xact_lock work?",
    )

    assert provider.embed_calls[0]["input_type"] == "query"
    # Only active item's chunk 0 (anchor) + chunk 1 (adjacent expansion) should be returned
    assert [p.chunk_index for p in res.passages] == [0, 1]
    assert all(p.item_id == str(active_item_id) for p in res.passages)
    assert res.passages[0].is_adjacent is False
    assert res.passages[1].is_adjacent is True
    assert res.passages[0].source_url == f"/api/v1/memories/{active_item_id}/sources/{src_id}"


@pytest.mark.asyncio
async def test_retriever_enforces_8_passage_and_8000_token_budget() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    # Create 10 chunks of 1,200 tokens each -> 6 fit in 7,200 <= 8,000 tokens (7th would hit 8,400 > 8,000)
    chunks_data = [
        {
            "chunk_index": i,
            "token_count": 1200,
            "chunk_text": f"WikiMe RAG architecture chunk {i} detail.",
        }
        for i in range(10)
    ]
    pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Large Memory",
        summary="Large memory doc.",
        extracted_text="Large text",
        chunks=chunks_data,
    )
    points = [
        VectorPoint(
            item_id=pub["item"]["id"],
            item_version_id=pub["version"]["id"],
            workspace_id=ws_id,
            user_id=uid,
            vector_role="chunk",
            chunk_index=ch["chunk_index"],
            vector=make_unit_vector(),
            point_id=make_point_id(pub["version"]["id"], "chunk", ch["chunk_index"]),
            payload={"chunk_id": str(ch["id"])},
        )
        for ch in pub["chunks"]
    ]
    await vec_index.upsert_version_points(points=points)

    retriever = HybridRetriever(
        embedding_model=provider,
        rerank_model=provider,
        vector_index=vec_index,
        memory_store=store,
        max_passages=8,
        max_context_tokens=8_000,
    )
    res = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        query="WikiMe RAG architecture",
    )
    assert len(res.passages) <= 8
    assert res.total_tokens <= 8_000
    assert len(res.passages) == 6  # 6 * 1200 = 7200 <= 8000


@pytest.mark.asyncio
async def test_condenser_rewrites_followup_and_falls_back_on_error_or_timeout() -> None:
    provider = FakeModelProvider()
    provider.structured_handlers["CondensedQueryOutput"] = {
        "standalone_query": "What is the embedding dimension of Nemotron 3.5?"
    }
    condenser = QueryCondenser(provider, timeout_seconds=1.0)

    rewritten = await condenser.condense(
        "What dimension does it use?",
        history=[
            {"role": "user", "content": "Tell me about Nemotron 3.5 embed."},
            {"role": "assistant", "content": "WikiMe uses nvidia/nemotron-3.5-embed-1b."},
        ],
    )
    assert rewritten == "What is the embedding dimension of Nemotron 3.5?"

    # Provider failure -> falls back to raw query
    def failing_condense(*_args, **_kwargs):
        raise NvidiaUpstreamError("503 service unavailable", status_code=503)

    provider.structured_handlers["CondensedQueryOutput"] = failing_condense
    fallback = await condenser.condense(
        "What dimension does it use?",
        history=[{"role": "user", "content": "Prior turn"}],
    )
    assert fallback == "What dimension does it use?"

    # Timeout -> falls back to raw query
    async def slow_condense(*_args, **_kwargs):
        await asyncio.sleep(2.0)
        return {"standalone_query": "never returned"}

    provider.structured_handlers["CondensedQueryOutput"] = slow_condense
    fast_timeout_condenser = QueryCondenser(provider, timeout_seconds=0.5)
    fallback_timeout = await fast_timeout_condenser.condense(
        "Raw follow-up",
        history=[{"role": "user", "content": "Prior turn"}],
    )
    assert fallback_timeout == "Raw follow-up"


@pytest.mark.asyncio
async def test_pipeline_no_answer_makes_zero_generation_calls() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    # Make reranker score below threshold so 0 passages survive
    provider.rerank_fn = lambda q, passages, **_kw: [
        RerankResult(index=i, text=t, raw_score=-5.0, score=0.05)
        for i, t in enumerate(passages)
    ]

    condenser = QueryCondenser(provider)
    retriever = HybridRetriever(
        embedding_model=provider,
        rerank_model=provider,
        vector_index=vec_index,
        memory_store=store,
        relevance_threshold=0.35,
    )
    pipeline = RagPipeline(
        condenser=condenser,
        retriever=retriever,
        chat_model=provider,
    )

    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="What is my flight number?",
        )
    ]

    names = [e.event for e in events]
    assert names == ["status", "no_answer", "done"]
    assert events[0].data["stage"] == "retrieving"
    assert events[0].data["message"] == "Checking your saved knowledge"
    assert events[1].data["message"] == NO_ANSWER_MESSAGE
    assert len(provider.stream_calls) == 0


@pytest.mark.asyncio
async def test_pipeline_partial_evidence_and_strict_citations() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    src_id = uuid.uuid4()
    pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Release Schedule",
        summary="Backend deploys on Friday.",
        extracted_text="Backend deploys on Friday.",
        chunks=[
            {
                "chunk_index": 0,
                "upload_source_id": src_id,
                "source_filename": "release.md",
                "page_number": 1,
                "token_count": 15,
                "chunk_text": "Backend deploys on Friday at 18:00 UTC.",
            }
        ],
    )
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=pub["item"]["id"],
                item_version_id=pub["version"]["id"],
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(pub["version"]["id"], "chunk", 0),
                payload={"chunk_id": str(pub["chunks"][0]["id"])},
            )
        ]
    )

    async def partial_stream(**_kwargs):
        yield "Backend deploys on Friday at 18:00 UTC [E1]. "
        yield "Your saved knowledge does not mention the mobile release date."

    provider.stream_fn = partial_stream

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
            workspace_id=ws_id,
            user_id=uid,
            query="When do backend and mobile deploy?",
        )
    ]

    statuses = [e.data for e in events if e.event == "status"]
    assert statuses == [
        {"stage": "retrieving", "message": "Checking your saved knowledge"},
        {"stage": "generating", "message": "Preparing your answer"},
    ]
    citations = [e.data for e in events if e.event == "citation"]
    assert len(citations) == 1
    assert citations[0]["item_id"] == str(pub["item"]["id"])
    assert citations[0]["version_id"] == str(pub["version"]["id"])
    assert citations[0]["chunk_id"] == str(pub["chunks"][0]["id"])
    assert citations[0]["title"] == "Release Schedule"
    assert citations[0]["filename"] == "release.md"
    assert citations[0]["page_number"] == 1
    assert citations[0]["source_url"] == f"/api/v1/memories/{pub['item']['id']}/sources/{src_id}"
    assert events[-1].event == "done"


@pytest.mark.asyncio
async def test_pipeline_emits_error_on_429_503_never_no_answer() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    def rate_limit_embed(*_args, **_kwargs):
        raise NvidiaRateLimitError("429 rate limited", retry_after_seconds=5.0)

    provider.embed_fn = rate_limit_embed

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
            workspace_id=ws_id,
            user_id=uid,
            query="Any question",
        )
    ]
    assert [e.event for e in events] == ["status", "error"]
    assert events[1].data["code"] == "NVIDIA_RATE_LIMIT"
    assert events[1].data["retryable"] is True
    assert all(e.event != "no_answer" for e in events)


@pytest.mark.asyncio
async def test_fastapi_rag_stream_healthz_semantic_search_and_disconnect_cancel() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Vector Store Spec",
        summary="Qdrant collection wikime_memories_v1_2048.",
        extracted_text="Qdrant collection wikime_memories_v1_2048.",
        chunks=[
            {
                "chunk_index": 0,
                "token_count": 10,
                "chunk_text": "Qdrant collection wikime_memories_v1_2048 stores 2048-dim cosine vectors.",
            }
        ],
    )
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=pub["item"]["id"],
                item_version_id=pub["version"]["id"],
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(pub["version"]["id"], "chunk", 0),
                payload={"chunk_id": str(pub["chunks"][0]["id"]), "title": "Vector Store Spec"},
            )
        ]
    )

    stream_closed = False

    async def slow_tokens(**_kwargs):
        nonlocal stream_closed
        try:
            yield "First "
            await asyncio.sleep(0.02)
            yield "Second [E1]."
            await asyncio.sleep(0.5)
            yield "Third"
        finally:
            stream_closed = True

    cfg = Settings(_env_file=None, AI_INTERNAL_TOKEN="tok-123", POSTGRES_URL="")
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
    app = create_app(
        cfg=cfg,
        vector_store=vec_index,
        model_provider=provider,
        memory_repo=store,
        rag_pipeline=pipeline,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        hz = await client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json()["service"] == "wikime-ai"
        assert hz.json()["status"] == "healthy"
        assert "postgres" not in hz.json()
        assert "qdrant" not in hz.json()

        sem = await client.post(
            "/internal/v1/search/semantic",
            headers={"X-Internal-Service-Token": "tok-123"},
            json={"workspace_id": str(ws_id), "user_id": str(uid), "query": "Qdrant", "limit": 5},
        )
        assert sem.status_code == 200
        assert len(sem.json()["hits"]) == 1
        assert sem.json()["hits"][0]["item_id"] == str(pub["item"]["id"])

        # Full SSE stream
        sse_resp = await client.post(
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "tok-123"},
            json={"workspace_id": str(ws_id), "user_id": str(uid), "query": "Qdrant collection?"},
        )
        assert sse_resp.status_code == 200
        parsed = _parse_sse_events(sse_resp.text)
        assert parsed[0][0] == "intent"
        assert parsed[0][1] == {
            "intent": "memory_question",
            "response_mode": "grounded",
            "show_progress": True,
        }
        status_events = [data for name, data in parsed if name == "status"]
        assert status_events == [
            {"stage": "understanding", "message": "Understanding your question"},
            {"stage": "retrieving", "message": "Checking your saved knowledge"},
            {"stage": "generating", "message": "Preparing your answer"},
        ]
        assert any(name == "citation" for name, _ in parsed)
        assert parsed[-1][0] == "done"

        # Stream disconnect cancels upstream generator cleanly
        provider.stream_fn = slow_tokens
        async with client.stream(
            "POST",
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "tok-123"},
            json={"workspace_id": str(ws_id), "user_id": str(uid), "query": "Qdrant collection?"},
        ) as resp:
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if "First " in line:
                    break
        await asyncio.sleep(0.05)
        assert stream_closed is True


@pytest.mark.asyncio
async def test_pipeline_done_includes_upstream_and_fallback_token_usage() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Usage Tracking",
        summary="Token usage summary.",
        extracted_text="Token usage summary.",
        chunks=[
            {
                "chunk_index": 0,
                "token_count": 10,
                "chunk_text": "Token usage is tracked accurately in done events.",
            }
        ],
    )
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=pub["item"]["id"],
                item_version_id=pub["version"]["id"],
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(pub["version"]["id"], "chunk", 0),
                payload={"chunk_id": str(pub["chunks"][0]["id"])},
            )
        ]
    )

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

    # 1. FakeModelProvider omits upstream usage -> OfflineTiktokenOrFallback computes positive counts
    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="How is token usage tracked?",
        )
    ]
    assert events[-1].event == "done"
    fallback_usage = events[-1].data["usage"]
    assert fallback_usage["prompt_tokens"] > 0
    assert fallback_usage["completion_tokens"] > 0
    assert (
        fallback_usage["total_tokens"]
        == fallback_usage["prompt_tokens"] + fallback_usage["completion_tokens"]
    )

    # 2. Upstream ChatModel providing .usage attribute on stream_iter overrides fallback
    class _StreamWithUsage:
        def __init__(self) -> None:
            self.usage = {"prompt_tokens": 310, "completion_tokens": 45, "total_tokens": 355}
            self._items = iter(["Tracked [E1]."])

        def __aiter__(self):
            return self

        async def __anext__(self) -> str:
            try:
                return next(self._items)
            except StopIteration as exc:
                raise StopAsyncIteration from exc

    class _ChatWithUsage:
        async def generate_structured(self, **_kwargs):
            raise AssertionError("not used")

        def stream_chat(self, **_kwargs):
            return _StreamWithUsage()

    pipeline_upstream = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=_ChatWithUsage(),
    )
    upstream_events = [
        ev
        async for ev in pipeline_upstream.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="How is token usage tracked?",
        )
    ]
    assert upstream_events[-1].event == "done"
    assert upstream_events[-1].data["usage"] == {
        "prompt_tokens": 310,
        "completion_tokens": 45,
        "total_tokens": 355,
    }
