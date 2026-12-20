"""Tests for Phase 2 Intent-First ChatDispatcher and >=25-fixture routing evaluation."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from wikime_db.vector_store import VectorPoint, make_point_id

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.nvidia.schemas import NvidiaRateLimitError, StructuredOutputError  # noqa: E402
from app.rag.dispatcher import is_no_file_upload_request  # noqa: E402
from app.rag import (  # noqa: E402
    ChatDispatcher,
    HybridRetriever,
    IntentClassificationOutput,
    IntentType,
    QueryCondenser,
    RagPipeline,
    ResponseMode,
    build_bounded_classifier_context,
    match_deterministic_intent,
)
from conftest import (  # noqa: E402
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
    make_unit_vector,
)


def _parse_sse(body_text: str) -> list[tuple[str, dict[str, Any]]]:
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


ROUTING_CORPUS: list[tuple[str, list[dict[str, Any]], IntentType, ResponseMode, bool]] = [
    # Deterministic greetings / thanks / emojis / misspellings / punctuation
    ("hi", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("hello!", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("hey", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("hiya.", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("yo!!", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("Good morning!", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("good afternoon", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("good evening...", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("thanks", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("Thank you!", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("thx", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("ty!", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("Namaste 🙏", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("👋", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("🙏!", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("hii!!", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    ("helo?", [], IntentType.GREETING, ResponseMode.CONVERSATIONAL, True),
    # Explicit /upload command
    ("/upload", [], IntentType.SAVE_MEMORY, ResponseMode.INGEST, True),
    ("/upload remember my DNS is 1.1.1.1", [], IntentType.SAVE_MEMORY, ResponseMode.INGEST, True),
    # Non-deterministic / semantic routing fixtures
    ("How are you?", [], IntentType.CONVERSATION, ResponseMode.CONVERSATIONAL, False),
    ("Hi, what did I save about Python?", [], IntentType.MEMORY_QUESTION, ResponseMode.GROUNDED, False),
    ("Hey, explain Python decorators", [], IntentType.GENERAL_QUESTION, ResponseMode.GENERAL, False),
    ("Help me debug this async function", [], IntentType.GENERAL_QUESTION, ResponseMode.GENERAL, False),
    ('What does "/upload" mean?', [], IntentType.GENERAL_QUESTION, ResponseMode.GENERAL, False),
    ("Meri Python notes me kya likha tha?", [], IntentType.MEMORY_QUESTION, ResponseMode.GROUNDED, False),
    ("Hinglish me explain karo Python GIL kya hota hai?", [], IntentType.GENERAL_QUESTION, ResponseMode.GENERAL, False),
    ("What did I save about decorators?", [], IntentType.MEMORY_QUESTION, ResponseMode.GROUNDED, False),
    (
        "And what about the second one?",
        [
            {"role": "user", "content": "What did I save about deployment ports?"},
            {"role": "assistant", "content": "You saved staging 5433 and prod 5432 [E1]."},
        ],
        IntentType.MEMORY_QUESTION,
        ResponseMode.GROUNDED,
        False,
    ),
    (
        "Project Atlas",
        [
            {"role": "user", "content": "What is the deploy schedule?"},
            {
                "role": "assistant",
                "content": "Do you mean Project Atlas or Project Orion?",
                "interaction_kind": "clarification",
                "retrieval_metadata": {
                    "interaction_kind": "clarification",
                    "options": ["Project Atlas", "Project Orion"],
                },
            },
        ],
        IntentType.MEMORY_QUESTION,
        ResponseMode.GROUNDED,
        False,
    ),
    ("Remember that my preferred language is Python", [], IntentType.SAVE_MEMORY, ResponseMode.INGEST, False),
    ("Should I save or search Python notes?", [], IntentType.CLARIFICATION, ResponseMode.CLARIFICATION, False),
]


def _rule_based_mock_classifier(messages: list[dict[str, Any]], _response_model: Any) -> dict[str, Any]:
    user_payload = messages[-1]["content"]
    lower = user_payload.lower()
    if "what did i save" in lower or "meri python notes" in lower or "second one" in lower or "project atlas" in lower:
        return {"intent": "memory_question", "clarification_question": None, "proposed_save_text": None}
    if "remember that" in lower:
        return {
            "intent": "save_memory",
            "clarification_question": None,
            "proposed_save_text": "My preferred language is Python.",
        }
    if "save or search" in lower:
        return {
            "intent": "clarification",
            "clarification_question": "Do you want to save a new note or search your saved Python notes?",
            "proposed_save_text": None,
        }
    if "how are you" in lower:
        return {"intent": "conversation", "clarification_question": None, "proposed_save_text": None}
    return {"intent": "general_question", "clarification_question": None, "proposed_save_text": None}


@pytest.mark.asyncio
async def test_routing_corpus_evaluation_and_zero_greeting_provider_calls() -> None:
    assert len(ROUTING_CORPUS) >= 25
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    pub = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Python Notes",
        summary="Python decorators and Project Atlas.",
        extracted_text="Python decorators wrap functions cleanly.",
        chunks=[
            {
                "chunk_index": 0,
                "token_count": 10,
                "chunk_text": "Python decorators wrap functions cleanly; Project Atlas deploys Tuesday.",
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
                payload={"chunk_id": str(pub["chunks"][0]["id"]), "title": "Python Notes"},
            )
        ]
    )

    correct = 0
    for query, history, expected_intent, expected_mode, is_deterministic in ROUTING_CORPUS:
        provider = FakeModelProvider()
        provider.structured_handlers["IntentClassificationOutput"] = _rule_based_mock_classifier
        vec_index.search_calls.clear()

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
        dispatcher = ChatDispatcher(
            chat_model=provider,
            rag_pipeline=pipeline,
            cfg=Settings(_env_file=None, POSTGRES_URL=""),
        )
        events = [
            ev
            async for ev in dispatcher.stream(
                workspace_id=ws_id,
                user_id=uid,
                query=query,
                history=history,
            )
        ]

        assert events[0].event == "intent"
        if (
            events[0].data["intent"] == expected_intent.value
            and events[0].data["response_mode"] == expected_mode.value
        ):
            correct += 1

        if is_deterministic:
            assert len(provider.structured_calls) == 0
            assert len(provider.stream_calls) == 0
            assert len(provider.embed_calls) == 0
            assert len(provider.rerank_calls) == 0
            assert len(vec_index.search_calls) == 0
            assert all(ev.event != "status" for ev in events)
            assert events[0].data["show_progress"] is False

        if expected_intent in {IntentType.CONVERSATION, IntentType.GENERAL_QUESTION}:
            assert len(provider.embed_calls) == 0
            assert len(provider.rerank_calls) == 0
            assert len(vec_index.search_calls) == 0

    accuracy = correct / len(ROUTING_CORPUS)
    assert accuracy >= 0.95


def test_deterministic_matcher_does_not_fire_on_greeting_prefixes_or_quoted_upload() -> None:
    assert match_deterministic_intent("Hi, what did I save about Python?") is None
    assert match_deterministic_intent("Hello! Can you explain asyncio?") is None
    assert match_deterministic_intent('What does "/upload" mean?') is None
    assert match_deterministic_intent("Thanks for helping with Python decorators") is None
    assert match_deterministic_intent("hi!") is not None
    assert match_deterministic_intent("thank you!!") is not None
    assert match_deterministic_intent("👋") is not None
    assert match_deterministic_intent("/upload") is not None


@pytest.mark.asyncio
async def test_dispatcher_routes_conversation_general_save_and_clarification() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    cfg = Settings(_env_file=None, POSTGRES_URL="")

    # 1. Conversation: no status events, show_progress=False, zero retrieval
    provider = FakeModelProvider()
    provider.structured_handlers["IntentClassificationOutput"] = {
        "intent": "conversation",
        "clarification_question": None,
        "proposed_save_text": None,
    }
    provider.stream_fn = lambda **_kw: _async_iter(["Doing great, thanks for asking!"])
    dispatcher = ChatDispatcher(chat_model=provider, cfg=cfg)

    conv_events = [
        ev
        async for ev in dispatcher.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="How are you doing today?",
            model_profile="everyday",
            effort="low",
        )
    ]
    assert [e.event for e in conv_events] == ["intent", "token", "usage", "done"]
    assert conv_events[0].data == {
        "intent": "conversation",
        "response_mode": "conversational",
        "show_progress": False,
    }
    assert conv_events[-1].data["done" if False else "intent"] == "conversation"
    assert conv_events[-1].data["usage"]["by_stage"]["classifier"]["call_count"] == 1
    assert conv_events[-1].data["usage"]["by_stage"]["conversational"]["call_count"] == 1
    assert len(provider.embed_calls) == 0

    # 2. General question: show_progress=True, understanding + generating status, general prompt, no [E#] citations
    provider2 = FakeModelProvider()
    provider2.structured_handlers["IntentClassificationOutput"] = {
        "intent": "general_question",
        "clarification_question": None,
        "proposed_save_text": None,
    }
    provider2.stream_fn = lambda **_kw: _async_iter(["A decorator wraps a callable."])
    dispatcher2 = ChatDispatcher(chat_model=provider2, cfg=cfg)
    gen_events = [
        ev
        async for ev in dispatcher2.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="Explain Python decorators",
        )
    ]
    assert [e.event for e in gen_events] == [
        "intent",
        "status",
        "status",
        "token",
        "usage",
        "done",
    ]
    assert gen_events[0].data["show_progress"] is True
    assert gen_events[1].data == {"stage": "understanding", "message": "Understanding your question"}
    assert gen_events[2].data == {"stage": "generating", "message": "Preparing your answer"}
    assert "general knowledge" in provider2.stream_calls[0]["messages"][0]["content"].lower()
    assert gen_events[-1].data["citation_count"] == 0
    assert gen_events[-1].data["usage"]["by_stage"]["general"]["call_count"] == 1

    # 3. Save memory: emits save_proposal + confirmation, never silently publishes
    provider3 = FakeModelProvider()
    provider3.structured_handlers["IntentClassificationOutput"] = {
        "intent": "save_memory",
        "clarification_question": None,
        "proposed_save_text": "Preferred database port is 5432.",
    }
    dispatcher3 = ChatDispatcher(chat_model=provider3, cfg=cfg)
    save_events = [
        ev
        async for ev in dispatcher3.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="Remember that my preferred database port is 5432",
            request_id="save-req-1",
        )
    ]
    assert [e.event for e in save_events] == ["intent", "save_proposal", "token", "usage", "done"]
    assert save_events[0].data["show_progress"] is False
    assert save_events[1].data == {
        "request_id": "save-req-1",
        "text": "Preferred database port is 5432.",
    }
    assert save_events[-1].data["finish_reason"] == "save_proposal"

    # 4. Clarification: emits clarification + done
    provider4 = FakeModelProvider()
    provider4.structured_handlers["IntentClassificationOutput"] = {
        "intent": "clarification",
        "clarification_question": "Did you want to save this note or search your saved memories?",
        "proposed_save_text": None,
    }
    dispatcher4 = ChatDispatcher(chat_model=provider4, cfg=cfg)
    clar_events = [
        ev
        async for ev in dispatcher4.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="Python port 5432?",
            request_id="clar-req-2",
        )
    ]
    assert [e.event for e in clar_events] == ["intent", "clarification", "usage", "done"]
    assert clar_events[1].data == {
        "request_id": "clar-req-2",
        "question": "Did you want to save this note or search your saved memories?",
    }
    assert clar_events[-1].data["finish_reason"] == "clarification"


async def _async_iter(items: list[str]):
    for item in items:
        yield item


@pytest.mark.asyncio
async def test_dispatcher_classifier_failure_never_falls_back_to_retrieval() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    def failing_classifier(*_args: Any, **_kwargs: Any) -> Any:
        raise StructuredOutputError("Malformed classifier output")

    provider.structured_handlers["IntentClassificationOutput"] = failing_classifier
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
    dispatcher = ChatDispatcher(
        chat_model=provider,
        rag_pipeline=pipeline,
        cfg=Settings(_env_file=None, POSTGRES_URL=""),
    )
    events = [
        ev
        async for ev in dispatcher.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="What did I save about Python?",
        )
    ]
    assert [e.event for e in events] == ["error", "done"]
    assert events[0].data["code"] == "INTENT_CLASSIFICATION_FAILED"
    assert events[0].data["retryable"] is True
    assert events[1].data["finish_reason"] == "error"
    assert len(provider.embed_calls) == 0
    assert len(vec_index.search_calls) == 0

    # Rate limit provider error propagates provider code cleanly
    provider.structured_handlers["IntentClassificationOutput"] = lambda *_a, **_kw: (_ for _ in ()).throw(
        NvidiaRateLimitError("429 limited", retry_after_seconds=3.0)
    )
    rl_events = [
        ev
        async for ev in dispatcher.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="What did I save about Python?",
        )
    ]
    assert [e.event for e in rl_events] == ["error", "done"]
    assert rl_events[0].data["code"] == "NVIDIA_RATE_LIMIT"
    assert rl_events[0].data["retryable"] is True


def test_classifier_context_bounds_10_turns_and_4000_tokens_and_preserves_clarification() -> None:
    history = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"Turn {i}: " + ("word " * 40),
            "interaction_kind": "clarification" if i == 11 else None,
            "retrieval_metadata": {"options": ["Opt A", "Opt B"]} if i == 11 else None,
        }
        for i in range(14)
    ]
    messages = build_bounded_classifier_context("Opt A", history)
    assert len(messages) == 2
    assert set(IntentClassificationOutput.model_fields.keys()) == {
        "intent",
        "clarification_question",
        "proposed_save_text",
    }
    user_block = messages[1]["content"]
    assert "Turn 0:" not in user_block
    assert "Turn 3:" not in user_block
    assert '"interaction_kind": "clarification"' in user_block
    assert '"Opt A"' in user_block


@pytest.mark.asyncio
async def test_fastapi_rag_stream_normalizes_effort_and_workspace_v2_allowlist() -> None:
    ws_allowed = uuid.uuid4()
    ws_blocked = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    class _RecordingV2Pipeline:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def stream(self, **kwargs: Any):
            from app.rag.pipeline import RagEvent

            self.calls.append(kwargs)
            yield RagEvent("token", {"token": "v2 ok"})
            yield RagEvent(
                "done",
                {
                    "finish_reason": "stop",
                    "retrieved_count": 0,
                    "citation_count": 0,
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
                },
            )

    v2_spy = _RecordingV2Pipeline()
    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
        ),
        chat_model=provider,
        v2_enabled=True,
        v2_pipeline=v2_spy,  # type: ignore[arg-type]
    )
    cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="tok-v1049",
        POSTGRES_URL="",
        KNOWLEDGE_ACCURACY_V2_ENABLED=True,
        KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES=str(ws_allowed),
    )
    app = create_app(
        cfg=cfg,
        vector_store=vec_index,
        model_provider=provider,
        memory_repo=store,
        rag_pipeline=pipeline,
    )
    app.state.v2_pipeline = v2_spy

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # 1. Non-allowlisted workspace falls back to v1 despite RagPipeline(v2_enabled=True)
        resp_v1 = await client.post(
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "tok-v1049"},
            json={
                "workspace_id": str(ws_blocked),
                "user_id": str(uid),
                "query": "What did I save about Python?",
                "think_mode": True,
                "effort": None,
            },
        )
        assert resp_v1.status_code == 200
        assert len(v2_spy.calls) == 0
        parsed_v1 = _parse_sse(resp_v1.text)
        assert parsed_v1[-1][1]["effort"] == "high"  # think_mode=True -> high

        # 2. Allowlisted workspace uses v2 and explicit effort overrides think_mode
        resp_v2 = await client.post(
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "tok-v1049"},
            json={
                "workspace_id": str(ws_allowed),
                "user_id": str(uid),
                "query": "What did I save about Python?",
                "think_mode": True,
                "effort": "medium",
            },
        )
        assert resp_v2.status_code == 200
        assert len(v2_spy.calls) == 1
        assert v2_spy.calls[0]["effort"] == "medium"
        parsed_v2 = _parse_sse(resp_v2.text)
        assert parsed_v2[0][0] == "intent"
        assert parsed_v2[-1][1]["effort"] == "medium"


@pytest.mark.asyncio
async def test_no_file_upload_request_asks_for_file_without_save_proposal() -> None:
    assert is_no_file_upload_request("Upload my report") is True
    assert is_no_file_upload_request("Please upload this PDF!") is True
    assert is_no_file_upload_request("Remember this: upload my report on Friday") is False
    assert is_no_file_upload_request('What does "upload my report" mean?') is False
    assert is_no_file_upload_request("Upload my report and check conflicts") is False

    provider = FakeModelProvider()
    provider.structured_handlers["IntentClassificationOutput"] = lambda _msgs, _m: {
        "intent": "save_memory",
        "clarification_question": None,
        "proposed_save_text": "Upload my report",
    }
    dispatcher = ChatDispatcher(
        chat_model=provider,
        cfg=Settings(_env_file=None, POSTGRES_URL=""),
    )
    events = [
        ev
        async for ev in dispatcher.stream(
            workspace_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            query="Upload my report",
        )
    ]
    assert events[0].event == "intent"
    assert events[0].data["intent"] == "save_memory"
    assert all(ev.event != "save_proposal" for ev in events)
    assert any(ev.event == "token" and "attach" in ev.data["token"].lower() for ev in events)
    assert events[-1].event == "done"
    assert events[-1].data["finish_reason"] == "stop"
