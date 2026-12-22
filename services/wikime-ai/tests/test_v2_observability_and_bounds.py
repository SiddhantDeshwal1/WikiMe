"""Unit and load-bound tests for Phase 11 Stage 11.2 observability, redaction, and lane bounds."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from datetime import UTC, datetime, timedelta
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
from app.extraction.runner import SubprocessExtractionRunner
from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import NvidiaRateLimitError
from app.rag.v2_telemetry import (
    ALERT_THRESHOLDS,
    ALLOWED_DIAGNOSTIC_FIELDS,
    DEFAULT_ALERT_THRESHOLDS,
    SENSITIVE_DIAGNOSTIC_KEYS,
    ProviderLaneLimiter,
    RedactedDiagnosticEvent,
    TokenUsageBreakdown,
    WorkerReliabilityMetrics,
    emit_redacted_diagnostic,
    evaluate_worker_alerts,
    get_active_provider_lane,
    sanitize_diagnostic_payload,
    use_provider_lane,
)
from app.worker import KnowledgeWorkerRunner
from conftest import (
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
)


def _backend_extract_usage_dict(raw: dict[str, Any]) -> dict[str, int]:
    """Mirror services/wikime-backend/app/chat/router.py::_extract_usage_dict contract."""
    prompt_tokens = max(0, int(raw.get("prompt_tokens") or 0))
    completion_tokens = max(0, int(raw.get("completion_tokens") or 0))
    total = raw.get("total_tokens")
    total_tokens = max(0, int(total)) if total is not None else prompt_tokens + completion_tokens
    if total_tokens == 0 and (prompt_tokens + completion_tokens) > 0:
        total_tokens = prompt_tokens + completion_tokens
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _make_worker(
    *,
    tmp_path: Path,
    store: InMemoryKnowledgeStore,
    vec_index: FakeVectorIndex,
    provider: FakeModelProvider,
    cfg: Settings | None = None,
    now_ref: list[datetime] | None = None,
    job_deadline_seconds: float | None = None,
    max_active_worker_tasks: int | None = None,
) -> KnowledgeWorkerRunner:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    resolved_cfg = cfg or Settings(
        _env_file=None,
        UPLOAD_STORAGE_ROOT=str(uploads_dir),
        POSTGRES_URL="",
        KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED=False,
    )
    clock = (lambda: now_ref[0]) if now_ref is not None else (lambda: datetime.now(UTC))
    return KnowledgeWorkerRunner(
        cfg=resolved_cfg,
        pool=None,
        vector_store=vec_index,
        model_provider=provider,
        extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
        job_repo=store,
        ingest_repo=store,
        memory_repo=store,
        conflict_repo=store,
        audit_repo=store,
        claim_owner="worker-obs-1",
        heartbeat_path=tmp_path / "worker.heartbeat",
        now_fn=clock,
        job_deadline_seconds=job_deadline_seconds,
        max_active_worker_tasks=max_active_worker_tasks,
    )


# ---------------------------------------------------------------------------
# 1. TokenUsageBreakdown (P11.S2.T1)
# ---------------------------------------------------------------------------


def test_token_usage_breakdown_multi_stage_retries_attribution_and_sources() -> None:
    uid = str(uuid.uuid4())
    wid = str(uuid.uuid4())
    tracker = TokenUsageBreakdown(user_id=uid, workspace_id=wid)

    # Initial planner call (provider)
    tracker.record_call(
        "planner",
        prompt_tokens=120,
        completion_tokens=40,
        usage_source="provider",
        model="nvidia/query-model",
    )
    # Planner retry on malformed JSON -> counts strictly once as a second request
    tracker.record_call(
        "planner",
        prompt_tokens=130,
        completion_tokens=35,
        usage_source="provider",
        is_retry_or_repair=True,
        model="nvidia/query-model",
    )
    # Contextualizer, corrective retrieval, verifier, and 1-shot repair
    tracker.record_call(
        "contextualizer",
        prompt_tokens=80,
        completion_tokens=20,
        usage_source="provider",
        model="nvidia/query-model",
    )
    tracker.record_call(
        "corrective_retrieval",
        prompt_tokens=60,
        completion_tokens=15,
        usage_source="provider",
        model="nvidia/query-model",
    )
    tracker.record_call(
        "verifier",
        prompt_tokens=200,
        completion_tokens=50,
        usage_source="provider",
        model="nvidia/verify-model",
    )
    tracker.record_call(
        "repair",
        prompt_tokens=240,
        completion_tokens=90,
        usage_source="provider",
        is_retry_or_repair=True,
        model="nvidia/answer-model",
    )

    assert tracker.usage_source == "provider"
    assert tracker.request_count == 6
    assert tracker.call_count == 6
    assert tracker.retry_or_repair_count == 2
    assert tracker.provider_total_tokens == 1080
    assert tracker.estimated_total_tokens == 0
    assert tracker.total_tokens == 1080

    # Add an estimated fallback answer call -> transitions overall usage_source to "mixed"
    tracker.record_call(
        "answer",
        prompt_tokens=300,
        completion_tokens=100,
        usage_source="estimated",
        model="nvidia/answer-model",
    )

    assert tracker.usage_source == "mixed"
    assert tracker.request_count == 7
    assert tracker.provider_total_tokens == 1080
    assert tracker.estimated_total_tokens == 400
    assert tracker.total_tokens == 1480

    usage_dict = tracker.to_usage_dict()
    assert _backend_extract_usage_dict(usage_dict) == {
        "prompt_tokens": 1130,
        "completion_tokens": 350,
        "total_tokens": 1480,
    }
    assert usage_dict["usage_source"] == "mixed"
    assert usage_dict["request_count"] == 7
    assert usage_dict["attribution"] == {"user_id": uid, "workspace_id": wid}

    by_stage = usage_dict["by_stage"]
    assert by_stage["planner"]["call_count"] == 2
    assert by_stage["planner"]["retry_or_repair_count"] == 1
    assert by_stage["planner"]["total_tokens"] == 325
    assert by_stage["planner"]["usage_source"] == "provider"
    assert by_stage["repair"]["call_count"] == 1
    assert by_stage["repair"]["retry_or_repair_count"] == 1
    assert by_stage["answer"]["usage_source"] == "estimated"
    assert by_stage["answer"]["estimated_total_tokens"] == 400

    # Pure estimated tracker labels usage_source as "estimated"
    est_only = TokenUsageBreakdown()
    est_only.record_call(
        "composer",
        prompt_tokens=50,
        completion_tokens=25,
        usage_source="estimated",
        user_id=uid,
        workspace_id=wid,
    )
    assert est_only.usage_source == "estimated"
    assert est_only.attribution == {"user_id": uid, "workspace_id": wid}

    with pytest.raises(ValueError, match="Unknown token usage stage"):
        tracker.record_call("unknown_stage", prompt_tokens=1, completion_tokens=1)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. Redacted Structured Diagnostics (P11.S2.T2)
# ---------------------------------------------------------------------------


def test_redacted_diagnostic_event_and_sanitizer_strip_private_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    private_secrets = [
        "PRIVATE_USER_NOTE_BODY_XYZ",
        "PRIVATE_SYSTEM_PROMPT_ABC",
        "PRIVATE_DRAFT_PROSE_123",
        "PRIVATE_CHAIN_OF_THOUGHT_999",
        "PRIVATE_USER_QUESTION_Q1",
        "PRIVATE_EXCERPT_SPAN_S1",
    ]
    raw_payload: dict[str, Any] = {
        "request_id": "req-101",
        "workspace_id": "11111111-1111-4111-8111-111111111111",
        "user_id": "22222222-2222-4222-8222-222222222222",
        "pipeline_version": "v2",
        "stage_durations_ms": {
            "planner": 12.345,
            "verifier": 45.6,
            "prompt": 999.0,  # nested sensitive key must be stripped
        },
        "model_versions": {"planner": "nemotron-3.5", "note": private_secrets[0]},
        "prompt_versions": {"planner": "v2.1", "raw_text": private_secrets[1]},
        "candidate_counts": {"dense": 40, "reranked": 12, "snippet": 99},
        "coverage": {
            "covered_subquestions": 2,
            "total_subquestions": 3,
            "outcome": "partial",
            "question": private_secrets[4],
            "reasoning": private_secrets[3],
        },
        "build_ids": ["build-abc", "build-def"],
        "repair_counts": {"json_repair": 1, "draft": 2},
        "error_code": "NONE",
        # All top-level sensitive keys must be stripped:
        "text": private_secrets[0],
        "prompt": private_secrets[1],
        "messages": [{"role": "user", "content": private_secrets[0]}],
        "draft": private_secrets[2],
        "prose": private_secrets[2],
        "raw_text": private_secrets[0],
        "extracted_text": private_secrets[0],
        "excerpt": private_secrets[5],
        "snippet": private_secrets[5],
        "query": private_secrets[4],
        "question": private_secrets[4],
        "reasoning": private_secrets[3],
        "thought": private_secrets[3],
        "chunk_text": private_secrets[0],
        "exact_text": private_secrets[5],
        "content": private_secrets[0],
        "note": private_secrets[0],
    }

    sanitized = sanitize_diagnostic_payload(raw_payload)
    assert set(sanitized.keys()).issubset(ALLOWED_DIAGNOSTIC_FIELDS)
    for sensitive_key in SENSITIVE_DIAGNOSTIC_KEYS:
        assert sensitive_key not in sanitized

    assert sanitized["stage_durations_ms"] == {"planner": 12.345, "verifier": 45.6}
    assert sanitized["model_versions"] == {"planner": "nemotron-3.5"}
    assert sanitized["prompt_versions"] == {"planner": "v2.1"}
    assert sanitized["candidate_counts"] == {"dense": 40, "reranked": 12}
    assert sanitized["coverage"] == {
        "covered_subquestions": 2,
        "total_subquestions": 3,
        "outcome": "partial",
    }
    assert sanitized["build_ids"] == ["build-abc", "build-def"]
    assert sanitized["repair_counts"] == {"json_repair": 1}

    event = RedactedDiagnosticEvent.model_validate(raw_payload)
    serialized = event.to_json()
    for secret in private_secrets:
        assert secret not in serialized

    test_logger = logging.getLogger("test.v2.redaction")
    with caplog.at_level(logging.INFO, logger="test.v2.redaction"):
        emit_redacted_diagnostic(event, target_logger=test_logger, level=logging.INFO)
        emit_redacted_diagnostic(raw_payload, target_logger=test_logger, level=logging.WARNING)

    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    for secret in private_secrets:
        assert secret not in log_blob
    assert "req-101" in log_blob


# ---------------------------------------------------------------------------
# 3. Chat-vs-Worker Capacity Isolation & Settings Defaults (P11.S2.T3)
# ---------------------------------------------------------------------------


def test_settings_bounded_concurrency_keeps_v2_disabled_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (
        "KNOWLEDGE_ACCURACY_V2_ENABLED",
        "AI_MAX_CONCURRENT_PROVIDER_REQUESTS",
        "WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS",
        "MAX_ACTIVE_WORKER_TASKS",
        "WORKER_JOB_DEADLINE_SECONDS",
    ):
        monkeypatch.delenv(key, raising=False)

    cfg = Settings(_env_file=None)
    assert cfg.KNOWLEDGE_ACCURACY_V2_ENABLED is False
    assert cfg.AI_MAX_CONCURRENT_PROVIDER_REQUESTS == 2
    assert cfg.WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS == 1
    assert cfg.MAX_ACTIVE_WORKER_TASKS == 1
    assert cfg.WORKER_JOB_DEADLINE_SECONDS > 0.0


@pytest.mark.asyncio
async def test_chat_vs_worker_capacity_isolation_prevents_chat_starvation() -> None:
    worker_in_flight = 0
    worker_max_observed = 0
    chat_in_flight = 0
    chat_max_observed = 0
    chat_completed_before_worker_finished = 0
    worker_finished = 0
    worker_started_event = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal worker_in_flight, worker_max_observed, chat_in_flight
        nonlocal chat_max_observed, chat_completed_before_worker_finished, worker_finished
        body = json.loads(request.content.decode("utf-8"))
        kind = body["kind"]
        if kind == "worker":
            worker_in_flight += 1
            worker_max_observed = max(worker_max_observed, worker_in_flight)
            worker_started_event.set()
            await asyncio.sleep(0.08)
            worker_in_flight -= 1
            worker_finished += 1
            return httpx.Response(200, json={"lane": "worker", "ok": True})

        chat_in_flight += 1
        chat_max_observed = max(chat_max_observed, chat_in_flight)
        await asyncio.sleep(0.01)
        chat_in_flight -= 1
        if worker_finished < 4:
            chat_completed_before_worker_finished += 1
        return httpx.Response(200, json={"lane": "chat", "ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-test-key",
            max_concurrent_requests=2,
            worker_max_concurrent_requests=1,
            http_client=async_client,
        )

        async def run_worker_call(i: int) -> dict[str, Any]:
            async with use_provider_lane("worker"):
                assert get_active_provider_lane() == "worker"
                return await client.post_json("chat/completions", {"kind": "worker", "i": i})

        # Launch an ingestion flood of 6 slow worker calls (each 0.08s, cap=1 -> ~0.48s total)
        worker_tasks = [asyncio.create_task(run_worker_call(i)) for i in range(6)]
        await worker_started_event.wait()

        # Default lane outside worker context must remain "chat"
        assert get_active_provider_lane() == "chat"

        # Active chat requests must run immediately on reserved chat slots without waiting for worker queue
        chat_results = await asyncio.gather(
            *(client.post_json("chat/completions", {"kind": "chat", "i": i}) for i in range(4))
        )
        assert len(chat_results) == 4
        assert chat_completed_before_worker_finished == 4

        worker_results = await asyncio.gather(*worker_tasks)
        assert len(worker_results) == 6

    assert worker_max_observed == 1
    assert chat_max_observed <= 2

    snap = client.lane_limiter.snapshot()
    assert snap["chat_cap"] == 2
    assert snap["worker_cap"] == 1
    assert snap["peak_by_lane"]["worker"] == 1
    assert snap["peak_by_lane"]["chat"] <= 2
    assert snap["requests_by_lane"]["worker"] == 6
    assert snap["requests_by_lane"]["chat"] == 4


@pytest.mark.asyncio
async def test_client_observes_429_throttling_and_stream_lane_isolation() -> None:
    async def no_sleep(_: float) -> None:
        return None

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body.get("trigger_429"):
            return httpx.Response(429, headers={"Retry-After": "1"})
        if body.get("stream"):
            sse = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-test-key",
            max_concurrent_requests=2,
            worker_max_concurrent_requests=1,
            max_retries=1,
            http_client=async_client,
            sleep_fn=no_sleep,
        )

        with pytest.raises(NvidiaRateLimitError):
            await client.post_json("chat/completions", {"trigger_429": True}, lane="worker")

        events = [
            evt
            async for evt in client.stream_sse_events(
                "chat/completions",
                {"stream": True},
                lane="chat",
            )
        ]
        assert len(events) == 1

    snap = client.lane_limiter.snapshot()
    assert snap["throttle_events_total"] == 2
    assert snap["throttle_events_by_lane"]["worker"] == 2
    assert snap["throttle_events_by_lane"]["chat"] == 0
    assert snap["requests_by_lane"]["chat"] == 1
    assert snap["active_by_lane"] == {"chat": 0, "worker": 0}


@pytest.mark.asyncio
async def test_worker_task_semaphore_bounds_concurrent_jobs(tmp_path: Path) -> None:
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    in_flight = 0
    max_in_flight = 0

    class _SlowProvider(FakeModelProvider):
        async def generate_structured(self, **kwargs: Any) -> Any:
            nonlocal in_flight, max_in_flight
            assert get_active_provider_lane() == "worker"
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.03)
            in_flight -= 1
            return await super().generate_structured(**kwargs)

    provider = _SlowProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        max_active_worker_tasks=1,
    )

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)
    claimed_jobs: list[dict[str, Any]] = []
    for idx in range(3):
        draft = await store.create_draft(
            workspace_id=ws_id,
            user_id=uid,
            raw_text_input=f"Bounded worker task note {idx}.",
            now=now,
        )
        await store.enqueue_job(
            workspace_id=ws_id,
            user_id=uid,
            job_type="PROCESS_UPLOAD",
            ingest_id=draft["id"],
            now=now,
        )
        job = await store.claim_next_job(worker_id=worker.claim_owner, now=now)
        assert job is not None
        claimed_jobs.append(job)

    outcomes = await asyncio.gather(*(worker.process_job(job) for job in claimed_jobs))
    assert outcomes == ["AWAITING_REVIEW", "AWAITING_REVIEW", "AWAITING_REVIEW"]
    assert max_in_flight == 1
    assert worker.lane_limiter.snapshot()["peak_worker_tasks"] == 1
    assert worker.metrics.jobs_completed_total == 3


# ---------------------------------------------------------------------------
# 4. Worker Reliability Metrics & Alert Definitions (P11.S2.T4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_reliability_metrics_lease_reap_cancel_deadline_cleanup_and_privacy(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)
    now_ref = [now]
    private_note = "CONFIDENTIAL_NOTE_TEXT_DO_NOT_LOG_98765"

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()

    class _ControllableProvider(FakeModelProvider):
        def __init__(self) -> None:
            super().__init__()
            self.delay_seconds = 0.0
            self.started_event = asyncio.Event()

        async def generate_structured(self, **kwargs: Any) -> Any:
            self.started_event.set()
            if self.delay_seconds > 0:
                await asyncio.sleep(self.delay_seconds)
            return await super().generate_structured(**kwargs)

    provider = _ControllableProvider()
    worker = _make_worker(
        tmp_path=tmp_path,
        store=store,
        vec_index=vec_index,
        provider=provider,
        now_ref=now_ref,
        job_deadline_seconds=0.05,
    )

    # 1. Lease reaping metric (exhausted running job reaped by run_once)
    exhausted_draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=private_note,
        now=now,
    )
    exhausted_job = await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=exhausted_draft["id"],
        max_attempts=1,
        now=now,
    )
    store.jobs[exhausted_job["id"]].update(
        {
            "status": "running",
            "attempt_count": 1,
            "lease_expires_at": now - timedelta(seconds=10),
        }
    )

    with caplog.at_level(logging.INFO, logger="app.worker"):
        idle_res = await worker.run_once()
    assert idle_res is None
    assert worker.metrics.leases_reaped_total == 1

    # 2. Deadline exceeded metric
    provider.delay_seconds = 0.5
    slow_draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=private_note,
        now=now,
    )
    slow_job = await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=slow_draft["id"],
        now=now,
    )
    with caplog.at_level(logging.INFO, logger="app.worker"):
        deadline_res = await worker.run_once()
    assert deadline_res is not None
    assert deadline_res["outcome"].startswith("FAILED:")
    assert worker.metrics.job_deadlines_exceeded_total == 1
    assert worker.metrics.jobs_failed_total == 1
    assert worker.metrics.build_failures_by_reason["JOB_DEADLINE_EXCEEDED"] == 1
    assert store.jobs[slow_job["id"]]["last_error_code"] == "JOB_DEADLINE_EXCEEDED"

    # 3. Job cancellation metric
    provider.started_event.clear()
    provider.delay_seconds = 5.0
    cancel_draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=private_note,
        now=now,
    )
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=cancel_draft["id"],
        now=now,
    )
    claimed_cancel = await store.claim_next_job(worker_id=worker.claim_owner, now=now)
    assert claimed_cancel is not None
    cancel_task = asyncio.create_task(worker.process_job(claimed_cancel))
    await provider.started_event.wait()
    cancel_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancel_task
    assert worker.metrics.jobs_cancelled_total == 1

    # 4. Cleanup run & items removed metrics
    provider.delay_seconds = 0.0
    old_ts = now - timedelta(days=2)
    stale_draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=private_note,
        now=old_ts,
    )
    store.drafts[stale_draft["id"]]["expires_at"] = now - timedelta(hours=1)
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="CLEANUP_EXPIRED_DRAFTS",
        now=now,
    )
    with caplog.at_level(logging.INFO, logger="app.worker"):
        cleanup_res = await worker.run_once()
    assert cleanup_res is not None
    assert cleanup_res["outcome"] == "CLEANED_UP"
    assert worker.metrics.cleanup_runs_total == 1
    assert worker.metrics.cleanup_items_removed_total >= 1
    assert worker.metrics.jobs_completed_total == 1

    # 5. Provider failure metric
    def _raise_rate_limit(messages: Any, response_model: Any) -> Any:
        del messages, response_model
        raise NvidiaRateLimitError("Rate limited", status_code=429)

    provider.structured_handlers["StructuredDocumentExtraction"] = _raise_rate_limit
    fail_draft = await store.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=private_note,
        now=now,
    )
    await store.enqueue_job(
        workspace_id=ws_id,
        user_id=uid,
        job_type="PROCESS_UPLOAD",
        ingest_id=fail_draft["id"],
        now=now,
    )
    with caplog.at_level(logging.INFO, logger="app.worker"):
        fail_res = await worker.run_once()
    assert fail_res is not None
    assert fail_res["outcome"] == "FAILED:ANALYZING"
    assert worker.metrics.provider_failures_total == 1

    # Privacy guarantee: worker logs never contain private user note text
    worker_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert private_note not in worker_logs


def test_alert_thresholds_separate_quality_and_infrastructure_alerts() -> None:
    assert ALERT_THRESHOLDS is DEFAULT_ALERT_THRESHOLDS
    assert "quality" in DEFAULT_ALERT_THRESHOLDS
    assert "infrastructure" in DEFAULT_ALERT_THRESHOLDS

    quality_rules = DEFAULT_ALERT_THRESHOLDS["quality"]
    infra_rules = DEFAULT_ALERT_THRESHOLDS["infrastructure"]
    assert "verifier_rejection_spike" in quality_rules
    assert "incomplete_extraction_spike" in quality_rules
    assert "repeated_failed_builds" in infra_rules
    assert "provider_error_rate_spike" in infra_rules
    assert "sustained_p95_latency_regression" in infra_rules
    assert "worker_lease_expiry_spike" in infra_rules

    for rule in quality_rules.values():
        assert rule["category"] == "quality"
    for rule in infra_rules.values():
        assert rule["category"] == "infrastructure"

    metrics = WorkerReliabilityMetrics()
    for _ in range(8):
        metrics.record_job_completed("PROCESS_UPLOAD", duration_ms=100.0)
    for _ in range(3):
        metrics.record_job_failed("VERIFIER_REJECTED", is_quality_rejection=True)
    for _ in range(5):
        metrics.record_job_failed("EMPTY_CONTENT")
    metrics.record_leases_reaped(3)
    metrics.record_provider_failure(5)
    for _ in range(10):
        metrics.observe_stage_latency("ANALYZING", 18_000.0)

    alerts = evaluate_worker_alerts(metrics)
    alert_categories = {a["name"]: a["category"] for a in alerts}
    assert alert_categories["verifier_rejection_spike"] == "quality"
    assert alert_categories["incomplete_extraction_spike"] == "quality"
    assert alert_categories["repeated_failed_builds"] == "infrastructure"
    assert alert_categories["provider_error_rate_spike"] == "infrastructure"
    assert alert_categories["worker_lease_expiry_spike"] == "infrastructure"
    assert alert_categories["sustained_p95_latency_regression"] == "infrastructure"
    assert ProviderLaneLimiter(chat_max_concurrent=2, worker_max_concurrent=1).worker_max_concurrent == 1
