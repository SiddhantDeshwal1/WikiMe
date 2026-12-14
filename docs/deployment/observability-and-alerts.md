# Knowledge Accuracy v2 Observability, Capacity Isolation & Operational Alerts

This runbook documents the observability, privacy redaction, provider lane isolation, worker reliability metrics, and baseline-derived alerting contract for WikiMe's Knowledge Accuracy v2 pipeline (`services/wikime-ai`, `services/wikime-backend`, and `services/wikime-db`).

---

## 1. Multi-Stage Token Accounting (`TokenUsageBreakdown`)

`V2RagPipeline.stream` (`services/wikime-ai/app/rag/v2_pipeline.py`) instantiates a per-request `TokenUsageBreakdown(user_id=..., workspace_id=...)` (`services/wikime-ai/app/rag/v2_telemetry.py`) to track tokens and HTTP/model calls across all pipeline stages without undercounting retries or repairs.

### Tracked Stages & Call Attribution
- **Supported stages (`TOKEN_USAGE_STAGES`):** `planner`, `contextualizer`, `assessor`, `corrective_retrieval`, `composer`, `verifier`, `repair`, `answer`.
- **Per-call accounting (`record_call`):** Every actual model/retrieval invocation (initial call, JSON schema repair retry, corrective retrieval pass, 1-shot semantic repair, and post-repair re-verification) increments `request_count` (`call_count`) once. Retries and repairs set `is_retry_or_repair=True` (`retry_or_repair_count`).
- **Usage source (`usage_source`):**
  - `"provider"` — upstream NIM response returned `usage` (`prompt_tokens`, `completion_tokens`, `total_tokens`).
  - `"estimated"` — fallback estimate via `TokenCounter` (`OfflineTiktokenOrFallback`) when upstream omits `usage`.
  - `"mixed"` — request combined both `"provider"`-reported calls and `"estimated"` fallback calls.

### Backend Persistence (`wikime-backend` -> `wikime-db`)
- `V2RagPipeline` emits `breakdown.to_usage_dict()` on terminal `done` events.
- `stream_chat` (`services/wikime-backend/app/chat/router.py`) parses `captured_usage` (preserving `request_count = max(1, int(usage_candidate.get("request_count") or 1))`, `usage_source`, and sanitized `by_stage`), keeps client SSE `done` frames free of internal `usage` payloads, and calls `TokenUsageRepository.record_daily_usage(..., request_increment=request_count)` (`services/wikime-db/wikime_db/repositories/usage.py`).
- **Temporary chats (`temporary=True`):** Conversation and message rows are never persisted (`conversations` / `conversation_messages` remain untouched), while `TokenUsageRepository.record_daily_usage` still attributes `prompt_tokens`, `completion_tokens`, `total_tokens`, and `request_increment` to `auth.user_id`.

---

## 2. Privacy-Preserving Redacted Diagnostics

Default logs and persisted `retrieval_metadata["v2_diagnostics"]` enforce a strict allowlist via `RedactedDiagnosticEvent`, `sanitize_diagnostic_payload`, and `emit_redacted_diagnostic` (`services/wikime-ai/app/rag/v2_telemetry.py`), mirrored by `_sanitize_v2_diagnostics` in `services/wikime-backend/app/chat/router.py`.

### Allowlisted Diagnostic Fields (`ALLOWED_DIAGNOSTIC_FIELDS`)
- `request_id`, `workspace_id`, `user_id`, `pipeline_version`
- `stage_durations_ms`: non-negative `time.perf_counter()` timings (`understanding`, `snapshot`, `retrieving`, `checking_evidence`, `corrective_retrieval`, `generating`, `verifying`, `repair`, `pre_release_recheck`, `delivering`, `total`)
- `model_versions`, `prompt_versions`
- `candidate_counts`: retrieval, rerank, and evidence-pack counters (`dense_hits`, `fts_hits`, `identifier_hits`, `summary_hits`, `fused_candidates`, `verified_candidates`, `stale_rejected`, `rerank_selected`, `rerank_passed`, `rerank_dropped`, `packed_passages`, `packed_anchors`, `packed_neighbors`, `packed_tokens`)
- `coverage` (`ALLOWED_COVERAGE_FIELDS` only): `covered_subquestions`, `total_subquestions`, `outcome`
- `build_ids`: deduplicated active knowledge build IDs
- `repair_counts`: `planner_repairs`, `assessor_repairs`, `corrective_rounds`, `composer_repairs`, `verifier_repairs`, `total_repairs`
- `error_code`: normalized failure code when an error occurs

### Stripped Sensitive Keys (`SENSITIVE_DIAGNOSTIC_KEYS`)
Raw user queries, note text, prompts, draft prose, snippets, reasoning, and credentials are **never** logged in default logs or diagnostics. Both top-level and nested keys matching `text`, `prompt`/`prompts`, `message`/`messages`, `draft`, `prose`, `raw_text`, `extracted_text`, `excerpt`, `snippet`, `query`/`queries`, `question`/`questions`, `reasoning`, `thought`/`thoughts`, `chunk_text`, `exact_text`, `content`, `note`/`notes`, `body`, `answer`, `secret`, `token`, `api_key`, `password`, and `authorization` are unconditionally stripped.

### Telemetry Controls (`services/wikime-ai/app/config.py`)
- `V2_TELEMETRY_ENABLED` (default `true`)
- `V2_DIAGNOSTIC_LOGGING_ENABLED` (default `true`; controls `v2.diagnostic` / `worker.job.diagnostic` log emission)

---

## 3. Chat-vs-Worker Capacity Isolation

`ProviderLaneLimiter` and `use_provider_lane` (`services/wikime-ai/app/rag/v2_telemetry.py`, wired in `NvidiaHttpClient`, `V2RagPipeline`, and `KnowledgeWorkerRunner`) isolate interactive chat traffic from background ingestion floods:

| Setting (`app/config.py`) | Default | Purpose |
| --- | --- | --- |
| `AI_MAX_CONCURRENT_PROVIDER_REQUESTS` | `2` | Reserved semaphore slots for active `use_provider_lane("chat")` calls (`V2RagPipeline` planning, retrieval/rerank, sufficiency assessment, composition, verification, repair). |
| `WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS` | `1` | Bounded semaphore slots for background `use_provider_lane("worker")` calls (`KnowledgeWorkerRunner`). |
| `MAX_ACTIVE_WORKER_TASKS` | `1` | Maximum concurrent background jobs inside `KnowledgeWorkerRunner` (`acquire_worker_task()`). |
| `WORKER_JOB_DEADLINE_SECONDS` | `300.0` | Per-job execution timeout (`asyncio.wait_for`) preventing stuck jobs from holding worker tasks indefinitely. |

`NvidiaHttpClient` (`services/wikime-ai/app/nvidia/client.py`) also records HTTP `429` throttle events per lane via `lane_limiter.observe_throttle(lane, status_code=429)`, exposed in `lane_limiter.snapshot()["throttle_events_by_lane"]`.

---

## 4. Worker Reliability Metrics

`WorkerReliabilityMetrics` (`services/wikime-ai/app/rag/v2_telemetry.py` and `services/wikime-ai/app/worker.py`) tracks bounded operational counters and stage latency summaries (`deque(maxlen=1000)`):

- **Lease & lifecycle counters:** `leases_reaped_total`, `jobs_completed_total`, `jobs_failed_total`, `jobs_cancelled_total`, `job_deadlines_exceeded_total`
- **Cleanup counters:** `cleanup_runs_total`, `cleanup_items_removed_total`
- **Failure classification:** `build_failures_by_reason` (by normalized reason code, e.g., `EMPTY_CONTENT`, `JOB_DEADLINE_EXCEEDED`), `verifier_rejections_total`, `provider_failures_total`
- **Stage latency summary (`stage_latency_ms`):** `count`, `min_ms`, `max_ms`, `avg_ms`, `p50_ms`, `p95_ms` per worker stage (`ANALYZING`, `job_total`, etc.)

---

## 5. Baseline-Derived Alert Thresholds & Triage Runbook

`DEFAULT_ALERT_THRESHOLDS` and `evaluate_worker_alerts` (`services/wikime-ai/app/rag/v2_telemetry.py`) strictly separate **quality failures** from **infrastructure outages** so operators do not misdiagnose model/content issues as infra failures or vice versa.

### Phase 0 Measured Reference Baselines (`docs/history/ai-implementation/phase_00_baseline.md`)
- NVIDIA NIM readiness probe latencies: `STRUCTURE_MODEL` `488.54 ms`, `CONFLICT_MODEL` `484.04 ms`, `ANSWER_MODEL` `715.44 ms`, `EMBEDDING_MODEL` `712.92 ms`, `RERANK_MODEL` `1431.35 ms`.
- Isolated dev retrieval stage latency (`baseline_dev_150_report.json`): `~404.7–438.5 ms` per query.

### Quality Alerts (`category: "quality"`)

| Alert Name | Metric | Threshold | Window | Severity | Meaning & Action |
| --- | --- | --- | --- | --- | --- |
| `verifier_rejection_spike` | `verifier_rejections_total / total_jobs` | `>= 0.15` (`min_samples=10`) | `900s` | `warning` | Elevated groundedness/verifier rejections; inspect `prompt_versions`, `coverage`, and `repair_counts` in redacted diagnostics (never raw prose). |
| `incomplete_extraction_spike` | `build_failures_by_reason.EMPTY_CONTENT` | `>= 5` (`rate >= 0.10`) | `900s` | `warning` | Extraction returning empty content; inspect upload MIME types/extraction timeout (`EXTRACTION_TIMEOUT_SECONDS`) without logging user payloads. |
| `groundedness_abstain_spike` | `verifier_rejections_total / total_jobs` | `>= 0.25` (`min_samples=10`) | `900s` | `critical` | Sustained groundedness rejection/abstain shift; compare active `prompt_versions` / `threshold_source`, and consider disabling v2 (`KNOWLEDGE_ACCURACY_V2_ENABLED=false`) if caused by a prompt/model regression. |

### Infrastructure Alerts (`category: "infrastructure"`)

| Alert Name | Metric | Threshold | Window | Severity | Meaning & Action |
| --- | --- | --- | --- | --- | --- |
| `repeated_failed_builds` | `jobs_failed_total` | `>= 5` | `300s` | `critical` | Repeated background ingestion/publication job failures; check PG/Qdrant connectivity and `build_failures_by_reason`. |
| `provider_error_rate_spike` | `provider_failures_total` | `>= 5` (`rate >= 0.10`) | `300s` | `critical` | Upstream NVIDIA NIM HTTP `429`/5xx outage; inspect `throttle_events_by_lane` and verify `WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS` (`1`) is not competing with chat (`AI_MAX_CONCURRENT_PROVIDER_REQUESTS=2`). |
| `sustained_p95_latency_regression` | `stage_latency_ms.p95` | `>= 15000.0 ms` (`min_samples=10`) | `600s` | `warning` | Sustained >10x regression over Phase 0 baseline (~0.5–1.4s model hops); check upstream NIM latency, Neon DB pool latency, or Qdrant response times. |
| `worker_lease_expiry_spike` | `leases_reaped_total` | `>= 3` | `600s` | `critical` | Worker leases expired before heartbeat/completion; inspect `wikime-knowledge-worker` container health, OOMs, or hung subprocesses. |
| `worker_deadline_exceeded_spike` | `job_deadlines_exceeded_total` | `>= 3` | `600s` | `critical` | Background jobs exceeding `WORKER_JOB_DEADLINE_SECONDS` (`300s`); inspect large-document extraction/chunking pressure or upstream NIM hangs. |

### Immediate Operator Containment Switches
- **Revert chat to v1 pipeline only:** Set `KNOWLEDGE_ACCURACY_V2_ENABLED=false` on `wikime-ai` (or narrow `KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES` to canary workspace UUIDs).
- **Disable all knowledge/RAG routes safely:** Set `KNOWLEDGE_RAG_ENABLED=false` on `wikime-backend` (auth, core notes, and non-RAG endpoints remain available).
