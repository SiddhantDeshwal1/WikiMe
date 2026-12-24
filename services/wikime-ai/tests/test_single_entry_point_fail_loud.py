"""Fail-loud single-entry-point contract tests for KnowledgeAssistantPipeline."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

AI_DIR = Path(__file__).resolve().parents[1]
if str(AI_DIR) not in sys.path:
    sys.path.insert(0, str(AI_DIR))

from app.config import Settings
from app.main import create_app
from app.rag.events import RagEvent


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "AI_INTERNAL_TOKEN": "test-internal-token",
        "AI_ENABLED": True,
        "ASSISTANT_PIPELINE_ENABLED": True,
        "QDRANT_ENABLED": False,
        "POSTGRES_URL": "",
    }
    base.update(overrides)
    return Settings(**base)


@pytest.mark.asyncio
async def test_rag_stream_fails_loud_when_assistant_pipeline_uninitialized() -> None:
    """When ASSISTANT_PIPELINE_ENABLED=True and pipeline is missing, return 503 with zero fallback."""
    app = create_app(cfg=_make_settings())
    app.state.assistant_pipeline = None
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "test-internal-token"},
            json={
                "workspace_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
                "query": "What did I save?",
            },
        )
    assert resp.status_code == 503
    assert "KNOWLEDGE_RUNTIME_UNAVAILABLE" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_rag_stream_routes_through_assistant_pipeline_and_preserves_request_id() -> None:
    """When assistant_pipeline is wired, stream goes strictly through it with request_id."""

    class _FakePipeline:
        async def stream(self, **kwargs: Any):
            req_id = kwargs["request_id"]
            yield RagEvent("stage", {"stage": "retrieving", "request_id": req_id})
            yield RagEvent("token", {"text": "I didn’t find this in your saved knowledge.\n\n"})
            yield RagEvent("token", {"text": "Liquid nitrogen boils at 77.36 K."})
            yield RagEvent(
                "done",
                {
                    "request_id": req_id,
                    "knowledge_status": "general_fallback",
                    "outside_notes": True,
                    "citations": [],
                },
            )

    app = create_app(cfg=_make_settings())
    app.state.assistant_pipeline = _FakePipeline()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/internal/v1/rag/stream",
            headers={
                "X-Internal-Service-Token": "test-internal-token",
                "X-Request-Id": "req-abc-123",
            },
            json={
                "workspace_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
                "query": "What is the boiling point of liquid nitrogen?",
            },
        )
    assert resp.status_code == 200
    assert resp.headers["x-request-id"] == "req-abc-123"
    events = []
    for block in resp.text.strip().split("\n\n"):
        lines = block.splitlines()
        event_name = lines[0].removeprefix("event: ").strip()
        data = json.loads(lines[1].removeprefix("data: ").strip())
        events.append((event_name, data))
    done_event = next(data for name, data in events if name == "done")
    assert done_event["request_id"] == "req-abc-123"
    assert done_event["knowledge_status"] == "general_fallback"
    assert done_event["outside_notes"] is True
    assert done_event["citations"] == []
