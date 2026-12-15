"""Tests for Phase 4 functional NVIDIA model & effort selection."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from wikime_db.contracts import (
    AnswerBlock,
    AnswerDraft,
    AnswerOutcome,
    AnswerVerification,
    ClaimVerdict,
    DraftClaim,
    EvidenceAssessment,
    EvidenceOutcome,
    ReleaseDecision,
    SubquestionAssessment,
    VerificationVerdict,
)
from wikime_db.vector_store import VectorPoint, make_point_id

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings  # noqa: E402
from app.nvidia import NvidiaChatAdapter, NvidiaHttpClient  # noqa: E402
from app.rag import (  # noqa: E402
    EVERYDAY_MODEL_NAME,
    REASONING_MODEL_NAME,
    EvidenceSufficiencyAssessor,
    HybridRetriever,
    QueryCondenser,
    QueryPlanner,
    RagPipeline,
    V2AnswerComposer,
    V2AnswerVerificationGate,
    V2EvidencePackBuilder,
    V2HybridRetriever,
    V2RagPipeline,
    V2Reranker,
    normalize_effort,
    resolve_answer_model_params,
)
from app.rag.query_planner import _PlannerLlmOutput  # noqa: E402
from conftest import (  # noqa: E402
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
    make_unit_vector,
)
from test_v2_verified_delivery_pipeline import (  # noqa: E402
    InMemoryV2PipelineStore,
    ScriptedV2ModelProvider,
)


def test_normalize_effort_and_resolve_matrix() -> None:
    assert normalize_effort(None, False) == "low"
    assert normalize_effort(None, True) == "high"
    assert normalize_effort("medium", True) == "medium"
    assert normalize_effort("low", True) == "low"

    assert resolve_answer_model_params("everyday", "low", False) == (
        EVERYDAY_MODEL_NAME,
        {"max_tokens": 2048, "enable_thinking": False, "reasoning_effort": None},
    )
    assert resolve_answer_model_params("everyday", "medium", False) == (
        EVERYDAY_MODEL_NAME,
        {"max_tokens": 4096, "enable_thinking": True, "reasoning_effort": None},
    )
    assert resolve_answer_model_params("everyday", "high", False) == (
        EVERYDAY_MODEL_NAME,
        {"max_tokens": 8192, "enable_thinking": True, "reasoning_effort": None},
    )
    assert resolve_answer_model_params("reasoning", "low", False) == (
        REASONING_MODEL_NAME,
        {"max_tokens": 2048, "enable_thinking": None, "reasoning_effort": "none"},
    )
    assert resolve_answer_model_params("reasoning", "medium", False) == (
        REASONING_MODEL_NAME,
        {"max_tokens": 4096, "enable_thinking": None, "reasoning_effort": "low"},
    )
    assert resolve_answer_model_params("reasoning", "high", False) == (
        REASONING_MODEL_NAME,
        {"max_tokens": 8192, "enable_thinking": None, "reasoning_effort": "high"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("profile", "effort", "expected_model", "expected_max_tokens", "expected_thinking", "expected_reasoning_effort"),
    [
        ("everyday", "low", "nvidia/nemotron-3.5-lightning-30b-a3b", 2048, False, None),
        ("everyday", "medium", "nvidia/nemotron-3.5-lightning-30b-a3b", 4096, True, None),
        ("everyday", "high", "nvidia/nemotron-3.5-lightning-30b-a3b", 8192, True, None),
        ("reasoning", "low", "nvidia/nemotron-3.5-super-vl-120b-a12b", 2048, None, "none"),
        ("reasoning", "medium", "nvidia/nemotron-3.5-super-vl-120b-a12b", 4096, None, "low"),
        ("reasoning", "high", "nvidia/nemotron-3.5-super-vl-120b-a12b", 8192, None, "high"),
    ],
)
async def test_nvidia_chat_adapter_payloads_for_all_six_model_effort_combinations(
    profile: str,
    effort: str,
    expected_model: str,
    expected_max_tokens: int,
    expected_thinking: bool | None,
    expected_reasoning_effort: str | None,
) -> None:
    captured_payloads: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        sse = (
            b'data: {"choices":[{"delta":{"reasoning_content":"hidden"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"<think>secret</think>Final "}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"answer."},"finish_reason":"stop"}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}\n\n'
            b"data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    model_name, chat_kwargs = resolve_answer_model_params(profile, effort, False)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-test", http_client=async_client)
        adapter = NvidiaChatAdapter(client, default_model="nvidia/original-default")
        stream = adapter.stream_chat(
            messages=[{"role": "user", "content": "Explain Python"}],
            model=model_name,
            **chat_kwargs,
        )
        tokens = [tok async for tok in stream]

    assert "".join(tokens) == "Final answer."
    assert adapter._default_model == "nvidia/original-default"
    assert stream.finish_reason == "stop"

    payload = captured_payloads[0]
    assert payload["model"] == expected_model
    assert payload["max_tokens"] == expected_max_tokens
    if expected_reasoning_effort is not None:
        assert payload["reasoning_effort"] == expected_reasoning_effort
        assert "chat_template_kwargs" not in payload
    else:
        assert "reasoning_effort" not in payload
        assert payload["chat_template_kwargs"] == {"enable_thinking": expected_thinking}


@pytest.mark.asyncio
async def test_no_cross_request_leakage_and_length_finish_reason_propagates() -> None:
    captured: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        if body["model"] == REASONING_MODEL_NAME:
            await asyncio.sleep(0.02)
            sse = (
                b'data: {"choices":[{"delta":{"content":"Partial super answer"}}]}\n\n'
                b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
                b"data: [DONE]\n\n"
            )
        else:
            sse = (
                b'data: {"choices":[{"delta":{"content":"Nano answer"},"finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-test", max_concurrent_requests=4, http_client=async_client)
        adapter = NvidiaChatAdapter(client, default_model="nvidia/sentinel-default")

        async def _run(profile: str, effort: str) -> tuple[str, str | None]:
            m, kw = resolve_answer_model_params(profile, effort, False)
            st = adapter.stream_chat(messages=[{"role": "user", "content": profile}], model=m, **kw)
            out = "".join([tok async for tok in st])
            return out, st.finish_reason

        res_super, res_nano = await asyncio.gather(
            _run("reasoning", "high"),
            _run("everyday", "low"),
        )

    assert res_super == ("Partial super answer", "length")
    assert res_nano == ("Nano answer", "stop")
    assert adapter._default_model == "nvidia/sentinel-default"


@pytest.mark.asyncio
async def test_rag_pipeline_propagates_model_routing_and_length_finish_reason() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Memory",
        summary="Summary",
        extracted_text="PostgreSQL port is 5432.",
        chunks=[{"chunk_index": 0, "token_count": 6, "chunk_text": "PostgreSQL port is 5432."}],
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
                payload={"chunk_id": str(pub["chunks"][0]["id"]), "title": "Memory"},
            )
        ]
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        sse = (
            b'data: {"choices":[{"delta":{"content":"PostgreSQL uses 5432 [E1]"}}]}\n\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":8,"total_tokens":28}}\n\n'
            b"data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    provider = FakeModelProvider()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        http_client = NvidiaHttpClient(api_key="nvapi-test", http_client=async_client)
        adapter = NvidiaChatAdapter(http_client)

        class _HybridChat(FakeModelProvider):
            def stream_chat(self, **kwargs: Any):
                self.stream_calls.append(kwargs)
                return adapter.stream_chat(**kwargs)

        hybrid = _HybridChat()
        pipeline = RagPipeline(
            condenser=QueryCondenser(provider),
            retriever=HybridRetriever(
                embedding_model=provider,
                rerank_model=provider,
                vector_index=vec_index,
                memory_store=store,
            ),
            chat_model=hybrid,
        )
        events = [
            ev
            async for ev in pipeline.stream(
                workspace_id=ws_id,
                user_id=uid,
                query="Which port?",
                model_profile="reasoning",
                effort="medium",
            )
        ]

    assert hybrid.stream_calls[0]["model"] == REASONING_MODEL_NAME
    assert hybrid.stream_calls[0]["max_tokens"] == 4096
    assert hybrid.stream_calls[0]["reasoning_effort"] == "low"
    assert events[-1].event == "done"
    assert events[-1].data["finish_reason"] == "length"
    assert events[-1].data["effective_model"] == REASONING_MODEL_NAME
    assert events[-1].data["effort"] == "medium"
    assert any(e.event == "token" and "5432" in e.data["token"] for e in events)
    assert any(e.event == "citation" for e in events)


@pytest.mark.asyncio
async def test_v2_pipeline_routes_answer_composer_while_preserving_dedicated_models() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryV2PipelineStore()
    vec_index = FakeVectorIndex()
    provider = ScriptedV2ModelProvider()

    seeded = store.seed_active_chunk(
        workspace_id=ws_id,
        user_id=uid,
        title="DB Spec",
        exact_text="PostgreSQL runs on port 5432.",
    )
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=uuid.UUID(seeded["item_id"]),
                item_version_id=uuid.UUID(seeded["item_version_id"]),
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(uuid.UUID(seeded["item_version_id"]), "chunk", 0),
                payload={"chunk_id": seeded["chunk_id"], "title": "DB Spec"},
            )
        ]
    )

    query = "Which port?"
    provider.handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
        original_query=query,
        standalone_query=query,
        intent="lookup",
        exact_terms=["5432"],
        time_scope="current",
        subquestions=[query],
        retrieval_variants=[query],
    )
    provider.handlers["EvidenceAssessment"] = EvidenceAssessment(
        subquestions=[
            SubquestionAssessment(
                subquestion=query,
                outcome=EvidenceOutcome.COMPLETE,
                supporting_passage_ids=["E1"],
            )
        ],
        overall_outcome=EvidenceOutcome.COMPLETE,
    )
    provider.handlers["AnswerDraft"] = AnswerDraft(
        blocks=[
            AnswerBlock(
                text="PostgreSQL runs on port 5432 [E1].",
                claims=[DraftClaim(claim_id="c1", text="PostgreSQL runs on port 5432.", evidence_ids=["E1"])],
            )
        ],
        outcome=AnswerOutcome.COMPLETE,
    )
    provider.handlers["AnswerVerification"] = AnswerVerification(
        claim_verdicts=[
            ClaimVerdict(
                claim_id="c1",
                claim_text="PostgreSQL runs on port 5432.",
                verdict=VerificationVerdict.SUPPORTED,
                supporting_evidence_ids=["E1"],
            )
        ],
        verified_evidence_map={"c1": ["E1"]},
        release_decision=ReleaseDecision.APPROVE,
    )

    v2_pipeline = V2RagPipeline(
        query_planner=QueryPlanner(provider, model="custom/planner-model"),
        retriever=V2HybridRetriever(
            embedding_model=provider,
            vector_index=vec_index,
            evidence_store=store,
            embedding_model_name="custom/embed-model",
        ),
        reranker=V2Reranker(provider, model="custom/rerank-model", relevance_threshold=0.3),
        evidence_pack_builder=V2EvidencePackBuilder(expansion_store=store),
        sufficiency_assessor=EvidenceSufficiencyAssessor(provider, model="custom/verify-model"),
        answer_composer=V2AnswerComposer(provider, model="custom/default-answer"),
        verification_gate=V2AnswerVerificationGate(provider, model="custom/verify-model"),
        recheck_store=store,
    )

    events = [
        ev
        async for ev in v2_pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query=query,
            model_profile="everyday",
            effort="medium",
        )
    ]
    assert events[-1].data["finish_reason"] == "stop"
    assert events[-1].data["effective_model"] == EVERYDAY_MODEL_NAME
    calls_by_schema = {c["response_model"]: c for c in provider.structured_calls}
    assert calls_by_schema["_PlannerLlmOutput"]["model"] == "custom/planner-model"
    assert calls_by_schema["EvidenceAssessment"]["model"] == "custom/verify-model"
    assert calls_by_schema["AnswerDraft"]["model"] == EVERYDAY_MODEL_NAME
    assert calls_by_schema["AnswerDraft"]["max_tokens"] == 4096
    assert calls_by_schema["AnswerVerification"]["model"] == "custom/verify-model"
