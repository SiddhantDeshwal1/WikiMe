"""Tests for Stage 7.2 AI-service clarification SSE emission and loop-safe continuation."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings
from app.main import _build_runtime_components, create_app
from app.nvidia.schemas import NvidiaRateLimitError, NvidiaUpstreamError
from app.rag import (
    HybridRetriever,
    QueryCondenser,
    QueryPlanner,
    QueryPlannerProviderError,
    RagPipeline,
)
from app.rag.query_planner import _PlannerLlmOutput
from conftest import (
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
    make_unit_vector,
)
from wikime_db.vector_store import VectorPoint, make_point_id


def _parse_sse_events(body_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in body_text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = ""
        ev_data: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                ev_data = json.loads(line[len("data:") :].strip())
        if ev_name:
            events.append((ev_name, ev_data))
    return events


async def _seed_atlas_orion_memories(
    store: InMemoryKnowledgeStore,
    vec_index: FakeVectorIndex,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    pub = await store.publish_item_version(
        workspace_id=workspace_id,
        user_id=user_id,
        title="Project Atlas Deployment Spec",
        summary="Project Atlas deploys to production every Tuesday at 10:00 UTC.",
        extracted_text="Project Atlas deploys to production every Tuesday at 10:00 UTC.",
        chunks=[
            {
                "chunk_index": 0,
                "token_count": 14,
                "chunk_text": "Project Atlas deploys to production every Tuesday at 10:00 UTC.",
            }
        ],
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
                payload={
                    "chunk_id": str(pub["chunks"][0]["id"]),
                    "title": "Project Atlas Deployment Spec",
                },
            )
        ]
    )
    return pub


@pytest.mark.asyncio
async def test_v1_default_uses_condenser_and_ignores_query_planner() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    await _seed_atlas_orion_memories(store, vec_index, workspace_id=ws_id, user_id=uid)

    provider.structured_handlers["CondensedQueryOutput"] = {
        "standalone_query": "Project Atlas deployment schedule"
    }

    class _FailIfCalledPlanner(QueryPlanner):
        async def plan(self, query: str, history: Any = ()) -> Any:  # pragma: no cover
            raise AssertionError("QueryPlanner must not be called when v2_enabled=False")

    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
        query_planner=_FailIfCalledPlanner(provider),
    )

    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="When does it deploy?",
            history=[{"role": "user", "content": "Tell me about Project Atlas."}],
        )
    ]

    assert [e.event for e in events] == [
        "status",
        "status",
        "token",
        "token",
        "token",
        "citation",
        "done",
    ]
    assert events[-1].data["finish_reason"] == "stop"
    assert events[-1].data["condensed_query"] == "Project Atlas deployment schedule"
    assert [c["response_model"] for c in provider.structured_calls] == ["CondensedQueryOutput"]


@pytest.mark.asyncio
async def test_v2_ambiguous_query_emits_clarification_and_done_without_retrieval() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    await _seed_atlas_orion_memories(store, vec_index, workspace_id=ws_id, user_id=uid)

    provider.structured_handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
        original_query="When does it deploy?",
        standalone_query="When does it deploy?",
        intent="clarify",
        exact_terms=[],
        time_scope="current",
        subquestions=[],
        retrieval_variants=["When does it deploy?"],
        clarification="Which project deployment schedule do you mean?",
        clarification_options=["Project Atlas", "Project Orion"],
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
        query_planner=QueryPlanner(provider),
        v2_enabled=True,
    )

    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="When does it deploy?",
            request_id="req-clarify-1",
        )
    ]

    assert [e.event for e in events] == ["status", "clarification", "done"]
    assert events[0].data == {
        "stage": "retrieving",
        "message": "Checking your saved knowledge",
    }
    assert events[1].data == {
        "request_id": "req-clarify-1",
        "question": "Which project deployment schedule do you mean?",
        "options": ["Project Atlas", "Project Orion"],
    }
    done_data = events[2].data
    assert done_data["finish_reason"] == "clarification"
    assert done_data["request_id"] == "req-clarify-1"
    assert done_data["retrieved_count"] == 0
    assert done_data["citation_count"] == 0
    assert done_data["condensed_query"] == "When does it deploy?"
    assert done_data["usage"] == {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
    assert done_data["retrieval_metadata"]["interaction_kind"] == "clarification"
    assert done_data["retrieval_metadata"]["request_id"] == "req-clarify-1"

    assert all(e.event != "token" for e in events)
    assert len(provider.embed_calls) == 0
    assert len(provider.rerank_calls) == 0
    assert len(provider.stream_calls) == 0
    assert len(vec_index.search_calls) == 0


@pytest.mark.asyncio
async def test_v2_followup_after_clarification_suppresses_loop_and_retrieves_grounded_answer() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    pub = await _seed_atlas_orion_memories(store, vec_index, workspace_id=ws_id, user_id=uid)

    planned_standalone = "When does Project Atlas deploy to production?"
    provider.structured_handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
        original_query="Project Atlas",
        standalone_query=planned_standalone,
        intent="lookup",
        exact_terms=["Project Atlas"],
        time_scope="current",
        subquestions=[],
        retrieval_variants=["Project Atlas", planned_standalone],
        clarification="Would you also like staging or production?",
        clarification_options=["Production", "Staging"],
    )

    async def grounded_stream(**_kwargs: Any):
        yield "Project Atlas deploys to production every Tuesday at 10:00 UTC [E1]."

    provider.stream_fn = grounded_stream

    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
        query_planner=QueryPlanner(provider),
        v2_enabled=True,
    )

    history = [
        {"role": "user", "content": "When does it deploy?"},
        {
            "role": "assistant",
            "content": "Which project deployment schedule do you mean?",
            "interaction_kind": "clarification",
            "retrieval_metadata": {
                "interaction_kind": "clarification",
                "request_id": "req-clarify-1",
            },
        },
    ]

    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="Project Atlas",
            history=history,
        )
    ]

    names = [e.event for e in events]
    assert "clarification" not in names
    assert names == ["status", "status", "token", "citation", "done"]
    assert events[-1].data["finish_reason"] == "stop"
    assert events[-1].data["condensed_query"] == planned_standalone
    assert events[-2].data["item_id"] == str(pub["item"]["id"])

    # Retrieval ran with planned standalone_query
    assert len(vec_index.search_calls) == 1
    assert provider.rerank_calls[0]["query"] == planned_standalone

    # Prior clarification turn is kept strictly non-factual and separate from <retrieved_evidence>
    assert len(provider.stream_calls) == 1
    sent_messages = provider.stream_calls[0]["messages"]
    assistant_turns = [m for m in sent_messages if m["role"] == "assistant"]
    assert len(assistant_turns) == 1
    assert "not a verified answer" in assistant_turns[0]["content"]
    assert "Which project deployment schedule do you mean?" in assistant_turns[0]["content"]
    final_user_msg = sent_messages[-1]["content"]
    assert "<retrieved_evidence>" in final_user_msg
    assert "Project Atlas deploys to production every Tuesday at 10:00 UTC." in final_user_msg
    assert "Which project deployment schedule do you mean?" not in final_user_msg


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised_error", "expected_code"),
    [
        (
            QueryPlannerProviderError(
                "rate limited",
                cause=NvidiaRateLimitError("429 rate limited", retry_after_seconds=3.0),
            ),
            "NVIDIA_RATE_LIMIT",
        ),
        (
            QueryPlannerProviderError(
                "upstream unavailable",
                cause=NvidiaUpstreamError("503 service unavailable", status_code=503),
            ),
            "NVIDIA_UPSTREAM_ERROR",
        ),
        (
            QueryPlannerProviderError("provider unavailable", cause=None),
            "PROVIDER_UNAVAILABLE",
        ),
    ],
)
async def test_v2_query_planner_provider_error_emits_error_never_clarification_or_no_answer(
    raised_error: QueryPlannerProviderError,
    expected_code: str,
) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    class _FailingPlanner(QueryPlanner):
        async def plan(self, query: str, history: Any = ()) -> Any:
            raise raised_error

    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
        query_planner=_FailingPlanner(provider),
        v2_enabled=True,
    )

    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="What is our deployment schedule?",
        )
    ]

    assert [e.event for e in events] == ["status", "error"]
    assert events[1].data["code"] == expected_code
    assert events[1].data["retryable"] is True
    assert all(e.event not in {"clarification", "no_answer"} for e in events)
    assert len(provider.embed_calls) == 0
    assert len(provider.stream_calls) == 0


@pytest.mark.asyncio
async def test_fastapi_rag_stream_v2_clarification_and_continuation_with_history_metadata() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()
    await _seed_atlas_orion_memories(store, vec_index, workspace_id=ws_id, user_id=uid)

    cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="tok-v2",
        POSTGRES_URL="",
        KNOWLEDGE_ACCURACY_V2_ENABLED=True,
    )
    components = _build_runtime_components(
        cfg,
        pg_pool=object(),
        vector_store=vec_index,
        model_provider=provider,
    )
    built_pipeline = components["rag_pipeline"]
    assert isinstance(built_pipeline, RagPipeline)
    assert built_pipeline._v2_enabled is True
    assert isinstance(built_pipeline._query_planner, QueryPlanner)
    assert built_pipeline._query_planner.model == cfg.resolved_query_model

    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
        answer_model=cfg.ANSWER_MODEL,
        query_planner=QueryPlanner(provider, model=cfg.resolved_query_model),
        v2_enabled=cfg.KNOWLEDGE_ACCURACY_V2_ENABLED,
    )
    app = create_app(
        cfg=cfg,
        vector_store=vec_index,
        model_provider=provider,
        memory_repo=store,
        rag_pipeline=pipeline,
    )

    async with app.router.lifespan_context(app):
        # Turn 1: planner requests clarification -> SSE emits clarification + done
        provider.structured_handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
            original_query="What is the schedule?",
            standalone_query="What is the schedule?",
            intent="clarify",
            exact_terms=[],
            time_scope="current",
            subquestions=[],
            retrieval_variants=["What is the schedule?"],
            clarification="Do you mean Project Atlas or Project Orion?",
            clarification_options=["Project Atlas", "Project Orion"],
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            clarify_resp = await client.post(
                "/internal/v1/rag/stream",
                headers={
                    "X-Internal-Service-Token": "tok-v2",
                    "X-Request-Id": "hdr-req-72",
                },
                json={
                    "workspace_id": str(ws_id),
                    "user_id": str(uid),
                    "query": "What is the schedule?",
                    "conversation_id": str(uuid.uuid4()),
                },
            )
            assert clarify_resp.status_code == 200
            clarify_events = _parse_sse_events(clarify_resp.text)
            assert [name for name, _ in clarify_events] == [
                "intent",
                "status",
                "status",
                "clarification",
                "usage",
                "done",
            ]
            assert clarify_events[0][1] == {
                "intent": "memory_question",
                "response_mode": "grounded",
                "show_progress": True,
            }
            assert clarify_events[3][1] == {
                "request_id": "hdr-req-72",
                "question": "Do you mean Project Atlas or Project Orion?",
                "options": ["Project Atlas", "Project Orion"],
            }
            assert clarify_events[-1][1]["finish_reason"] == "clarification"
            assert clarify_events[-1][1]["request_id"] == "hdr-req-72"
            assert clarify_events[-1][1]["retrieval_metadata"]["interaction_kind"] == "clarification"

            # Turn 2: backend sends HistoryTurn with retrieval_metadata + interaction_kind
            provider.structured_handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
                original_query="Project Atlas",
                standalone_query="What is Project Atlas deployment schedule?",
                intent="lookup",
                exact_terms=["Project Atlas"],
                time_scope="current",
                subquestions=[],
                retrieval_variants=["Project Atlas", "What is Project Atlas deployment schedule?"],
                clarification="Still ambiguous?",
                clarification_options=["Option A"],
            )

            async def answer_stream(**_kwargs: Any):
                yield "Project Atlas deploys every Tuesday at 10:00 UTC [E1]."

            provider.stream_fn = answer_stream

            followup_resp = await client.post(
                "/internal/v1/rag/stream",
                headers={"X-Internal-Service-Token": "tok-v2"},
                json={
                    "workspace_id": str(ws_id),
                    "user_id": str(uid),
                    "request_id": "body-req-73",
                    "query": "Project Atlas",
                    "history": [
                        {"role": "user", "content": "What is the schedule?"},
                        {
                            "role": "assistant",
                            "content": "Do you mean Project Atlas or Project Orion?",
                            "interaction_kind": "clarification",
                            "retrieval_metadata": {
                                "interaction_kind": "clarification",
                                "request_id": "hdr-req-72",
                            },
                        },
                    ],
                },
            )
            assert followup_resp.status_code == 200
            followup_events = _parse_sse_events(followup_resp.text)
            assert [name for name, _ in followup_events] == [
                "intent",
                "status",
                "status",
                "status",
                "token",
                "citation",
                "usage",
                "done",
            ]
            assert followup_events[-1][1]["finish_reason"] == "stop"
            assert (
                followup_events[-1][1]["condensed_query"]
                == "What is Project Atlas deployment schedule?"
            )
