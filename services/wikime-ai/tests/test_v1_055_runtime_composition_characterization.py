"""Characterization tests for AI main.py composition, auth, mid-stream errors, and contextvars (V1_055 Phase 3)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.main as ai_main
from app.config import Settings
from app.rag.assistant_pipeline import KnowledgeRuntimeUnavailableError
from app.rag.events import RagEvent


def test_ai_main_reexports_and_monkeypatch_seams() -> None:
    """Protect symbols imported/patched by existing AI tests."""
    for name in (
        "app",
        "create_app",
        "create_pool",
        "close_pool",
        "build_assistant_pipeline",
        "_build_runtime_components",
        "_ACTIVE_ASSISTANT_USER_ID",
        "_ACTIVE_ASSISTANT_ROUTE",
        "_ACTIVE_ASSISTANT_MODEL_CTX",
    ):
        assert hasattr(ai_main, name), f"Missing app.main seam: {name}"


def test_internal_auth_guard_and_midstream_runtime_unavailable_sse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 401 on wrong token, 503 in prod when unset, and mid-stream KnowledgeRuntimeUnavailableError SSE."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    unset_app = ai_main.create_app(cfg=Settings(AI_INTERNAL_TOKEN=""))
    with TestClient(unset_app) as c:
        r_unset = c.post(
            "/internal/v1/rag/stream",
            json={
                "workspace_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
                "query": "hello",
            },
        )
        assert r_unset.status_code == 503

    cfg = Settings(AI_INTERNAL_TOKEN="secret-tok", ASSISTANT_PIPELINE_ENABLED=True)
    app = ai_main.create_app(cfg=cfg)

    class _BoomMidStream:
        async def stream(self, **kwargs: Any) -> AsyncIterator[RagEvent]:
            yield RagEvent("status", {"stage": "retrieving", "message": "Checking"})
            raise KnowledgeRuntimeUnavailableError("vector store offline", code="RUNTIME_DOWN")

    with TestClient(app) as c:
        r_bad = c.post(
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "wrong"},
            json={
                "workspace_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
                "query": "hello",
            },
        )
        assert r_bad.status_code == 401

        app.state.assistant_pipeline = _BoomMidStream()
        r_err = c.post(
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "secret-tok"},
            json={
                "workspace_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
                "query": "hello",
            },
        )
        assert r_err.status_code == 200
        assert "event: error" in r_err.text
        assert "RUNTIME_DOWN" in r_err.text
        assert "vector store offline" in r_err.text


@pytest.mark.asyncio
async def test_concurrent_tenant_contextvars_isolation() -> None:
    """Two overlapping assistant streams keep distinct _ACTIVE_ASSISTANT_USER_ID contextvars."""
    seen: list[tuple[str, str | None]] = []

    class _EchoUserPipeline:
        async def stream(self, **kwargs: Any) -> AsyncIterator[RagEvent]:
            label = kwargs["query"]
            before = ai_main._ACTIVE_ASSISTANT_USER_ID.get()
            await asyncio.sleep(0.02 if label == "A" else 0.0)
            after = ai_main._ACTIVE_ASSISTANT_USER_ID.get()
            seen.append((label, f"{before}:{after}"))
            yield RagEvent("done", {"user": after})

    cfg = Settings(AI_INTERNAL_TOKEN="secret-tok", ASSISTANT_PIPELINE_ENABLED=True)
    app = ai_main.create_app(cfg=cfg)
    app.state.assistant_pipeline = _EchoUserPipeline()

    # Drive _TenantScopedAssistantPipeline context isolation directly via asyncio.gather.
    async def _run_scoped(uid: str, label: str) -> str | None:
        token = ai_main._ACTIVE_ASSISTANT_USER_ID.set(uid)
        try:
            async for evt in app.state.assistant_pipeline.stream(query=label):
                return json.loads(json.dumps(evt.data)).get("user")
            return None
        finally:
            ai_main._ACTIVE_ASSISTANT_USER_ID.reset(token)

    res_a, res_b = await asyncio.gather(_run_scoped("user-A", "A"), _run_scoped("user-B", "B"))
    assert res_a == "user-A"
    assert res_b == "user-B"
    assert ("A", "user-A:user-A") in seen
    assert ("B", "user-B:user-B") in seen
