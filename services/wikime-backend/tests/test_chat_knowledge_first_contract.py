"""Tests for V1_053 knowledge-first backend chat contract (allow_general_knowledge, knowledge_status, request_id)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.ai_client import get_ai_client
from app.auth.deps import AuthContext, require_knowledge_auth
from app.cache import get_cache
from app.chat.schemas import ChatRequest
from app.db import get_db_pool
from app.main import app


class _NoopCache:
    async def invalidate_conversations(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def invalidate_token_usage(self, *args: Any, **kwargs: Any) -> None:
        pass


class _RecordingAiClient:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.calls: list[dict[str, Any]] = []

    async def stream_rag_chat(
        self,
        *,
        workspace_id: str,
        user_id: str,
        conversation_id: str | None,
        query: str,
        history: Sequence[Mapping[str, Any]] = (),
        think_mode: bool = False,
        model_profile: str = "everyday",
        effort: str | None = None,
        allow_general_knowledge: bool = False,
        request_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(
            {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "query": query,
                "allow_general_knowledge": allow_general_knowledge,
                "request_id": request_id,
            }
        )
        for ev in self.events:
            yield ev


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    cur_event = "message"
    cur_data: list[str] = []
    for line in raw.splitlines():
        if line == "":
            if cur_data:
                frames.append((cur_event, json.loads("\n".join(cur_data))))
            cur_event = "message"
            cur_data = []
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            cur_data.append(line[5:].lstrip())
    return frames


def test_chat_request_defaults_allow_general_knowledge_false() -> None:
    req = ChatRequest(query="What is quicksort?")
    assert req.allow_general_knowledge is False

    req_true = ChatRequest(query="What is quicksort?", allow_general_knowledge=True)
    assert req_true.allow_general_knowledge is True


@pytest.mark.asyncio
async def test_chat_endpoint_propagates_non_null_request_id_allow_gk_and_knowledge_status() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    ai_client = _RecordingAiClient(
        events=[
            {"event": "intent", "data": {"intent": "general_question", "response_mode": "general", "show_progress": True}},
            {"event": "token", "data": {"token": "**Outside your notes**\n\nO(n log n)"}},
            {
                "event": "done",
                "data": {
                    "finish_reason": "stop",
                    "knowledge_status": "general_fallback",
                    "outside_notes": True,
                    "intent": "general_question",
                    "response_mode": "general",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            },
        ]
    )

    class _DummyConn:
        async def fetchrow(self, *args: Any, **kwargs: Any) -> Any:
            return None

        async def execute(self, *args: Any, **kwargs: Any) -> Any:
            return None

    class _DummyPool:
        class _Ctx:
            async def __aenter__(self) -> _DummyConn:
                return _DummyConn()

            async def __aexit__(self, *args: Any) -> None:
                return None

        def acquire(self) -> _Ctx:
            return self._Ctx()

    async def _fake_auth() -> AuthContext:
        return AuthContext(
            user_id=uid,
            email="test@wikime.invalid",
            display_name="Test",
            workspace_id=ws_id,
            org_id=None,
            workspace_name="Personal",
            role="owner",
        )

    app.dependency_overrides[require_knowledge_auth] = _fake_auth
    app.dependency_overrides[get_ai_client] = lambda: ai_client
    app.dependency_overrides[get_cache] = lambda: _NoopCache()
    orig_pool_fn = app.dependency_overrides.get(get_db_pool)

    import app.chat.router as chat_router_mod
    orig_get_db_pool = chat_router_mod.get_db_pool
    chat_router_mod.get_db_pool = lambda: _DummyPool()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Deliberately omit X-Request-Id header to verify guaranteed non-null fallback
            resp = await client.post(
                "/api/v1/chat",
                json={
                    "query": "What is quicksort complexity?",
                    "temporary": True,
                    "allow_general_knowledge": True,
                },
            )
            assert resp.status_code == 200
            hdr_req_id = resp.headers.get("x-request-id")
            assert hdr_req_id is not None and len(hdr_req_id) >= 8

            frames = _parse_sse(resp.text)
            done_evt = next(data for name, data in frames if name == "done")
            assert done_evt["request_id"] == hdr_req_id
            assert done_evt["knowledge_status"] == "general_fallback"
            assert done_evt["outside_notes"] is True

            assert len(ai_client.calls) == 1
            assert ai_client.calls[0]["allow_general_knowledge"] is True
            assert ai_client.calls[0]["request_id"] == hdr_req_id
    finally:
        chat_router_mod.get_db_pool = orig_get_db_pool
        app.dependency_overrides.pop(require_knowledge_auth, None)
        app.dependency_overrides.pop(get_ai_client, None)
        app.dependency_overrides.pop(get_cache, None)
        if orig_pool_fn is not None:
            app.dependency_overrides[get_db_pool] = orig_pool_fn
