"""Unit tests for bounded concurrency, checkpointing, and deadline safety in ENRICH_SOURCE_UNITS."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.worker_runtime.handlers.enrich_source_units import _enrich_build_sections


class _FakeUnitsRepo:
    def __init__(self) -> None:
        self.inserted: list[list[dict[str, Any]]] = []

    async def insert_build_units(self, **kwargs: Any) -> None:
        self.inserted.append(list(kwargs["units"]))


class _FakeSectionsRepo:
    def __init__(self) -> None:
        self.summaries: list[dict[str, Any]] = []

    async def insert_section_summaries(self, **kwargs: Any) -> None:
        self.summaries.extend(kwargs["summaries"])


def _make_sections(count: int) -> tuple[str, list[dict[str, Any]]]:
    parts: list[str] = []
    sections: list[dict[str, Any]] = []
    offset = 0
    for i in range(count):
        text = f"Section {i} body content."
        parts.append(text)
        sections.append(
            {
                "id": uuid.uuid4(),
                "section_order": i,
                "char_start": offset,
                "char_end": offset + len(text),
                "heading_path": [f"H{i}"],
                "heading_display": f"H{i}",
                "exact_text": text,
            }
        )
        offset += len(text) + 2
    return "\n\n".join(parts), sections


def _make_runner(cfg: Any, llm_fn: Any) -> Any:
    @contextlib.asynccontextmanager
    async def _tx():
        yield None

    return SimpleNamespace(
        _cfg=cfg,
        _pool=None,
        _units_repo=_FakeUnitsRepo(),
        _sections_repo=_FakeSectionsRepo(),
        _transaction=_tx,
        _call_llm_text=llm_fn,
    )


@pytest.mark.asyncio
async def test_enrich_build_sections_runs_bounded_concurrently_and_skips_checkpoint() -> None:
    full_text, sections = _make_sections(6)
    active = 0
    peak = 0
    seen_prompts: list[str] = []

    async def _llm(system_prompt: str, user_prompt: str, *, temperature: float = 0.0, model: str | None = None) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        seen_prompts.append(user_prompt)
        await asyncio.sleep(0.02)
        active -= 1
        return json.dumps({"units": []})

    cfg = SimpleNamespace(
        ENRICH_CONCURRENCY=3,
        ENRICH_MODEL="",
        WORKER_JOB_DEADLINE_SECONDS=300.0,
        ENRICH_DEADLINE_BUFFER_SECONDS=30.0,
        ENABLE_SECTION_SUMMARIES=False,
    )
    runner = _make_runner(cfg, _llm)

    result = await _enrich_build_sections(
        runner,
        workspace_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        build_id=uuid.uuid4(),
        item_id=uuid.uuid4(),
        item_version_id=uuid.uuid4(),
        source_revision_id=uuid.uuid4(),
        sections=sections,
        source_revision={"exact_text": full_text},
        checkpoint_json={"completed_section_orders": [0, 1]},
    )

    assert result["ok"] is True
    assert result["partial"] is False
    assert len(seen_prompts) == 4  # sections 0 and 1 skipped via checkpoint
    assert 2 <= peak <= 3
    assert result["completed_section_count"] == 6
    assert result["total_section_count"] == 6


@pytest.mark.asyncio
async def test_enrich_build_sections_exits_gracefully_near_deadline() -> None:
    full_text, sections = _make_sections(5)
    calls = 0

    async def _slow_llm(system_prompt: str, user_prompt: str, *, temperature: float = 0.0, model: str | None = None) -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return json.dumps({"units": []})

    import app.worker_runtime.handlers.enrich_source_units as mod

    orig_monotonic = mod._monotonic
    call_idx = 0

    def _fake_monotonic() -> float:
        nonlocal call_idx
        call_idx += 1
        # Call 1 sets soft_deadline = 100 + 10 = 110; after 2 sections return 111 to trigger guard
        return 100.0 if call_idx <= 3 else 111.0

    mod._monotonic = _fake_monotonic
    try:
        runner = _make_runner(
            SimpleNamespace(
                ENRICH_CONCURRENCY=1,
                ENRICH_MODEL="",
                WORKER_JOB_DEADLINE_SECONDS=40.0,
                ENRICH_DEADLINE_BUFFER_SECONDS=30.0,
                ENABLE_SECTION_SUMMARIES=False,
            ),
            _slow_llm,
        )
        result = await _enrich_build_sections(
            runner,
            workspace_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            build_id=uuid.uuid4(),
            item_id=uuid.uuid4(),
            item_version_id=uuid.uuid4(),
            source_revision_id=uuid.uuid4(),
            sections=sections,
            source_revision={"exact_text": full_text},
        )
    finally:
        mod._monotonic = orig_monotonic

    assert result["ok"] is True
    assert result["partial"] is True
    assert 1 <= calls < 5
    assert result["completed_section_count"] == calls
    assert result["total_section_count"] == 5
