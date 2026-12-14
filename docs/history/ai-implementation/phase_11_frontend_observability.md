# `[V1_044]` Phase 11 Execution Evidence — Frontend Integration, Observability, and Reliability

**Task ID:** `V1_044`
**Phase:** Phase 11 (`P11.S1.T1` – `P11.S2.GATE`)
**Branch:** `main` (local commits per phase; push deferred until all phases complete)
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 11.1 — Chat and Evidence UX (`P11.S1.T1` – `P11.S1.GATE`)

- **Backend Evidence Inspection Endpoint (`wikime-db` & `wikime-backend`):**
  - Added `KnowledgeEvidenceRepository.get_evidence_inspection` in [`evidence.py`](../../../services/wikime-db/wikime_db/repositories/evidence.py) and `GET /api/v1/memories/{item_id}/evidence/{evidence_id}` in [`schemas.py`](../../../services/wikime-backend/app/knowledge/schemas.py), [`service.py`](../../../services/wikime-backend/app/knowledge/service.py), and [`router.py`](../../../services/wikime-backend/app/knowledge/router.py).
  - Enforces UUID-only validation (`400 INVALID_EVIDENCE_ID` blocking path traversal), tenant authorization, active/version/source checks, revision lineage computation, assertion mapping, legacy `memory_chunks` fallback, and `404 EVIDENCE_UNAVAILABLE` on deleted/inaccessible sources without text leakage.
  - Tests: [`test_v2_evidence_inspection_api.py`](../../../services/wikime-backend/tests/test_v2_evidence_inspection_api.py) (`6 passed` on PG 18).

- **Frontend Verified Chat, Evidence Inspection & Outcome UX (`wikime-web`):**
  - Updated [`constants.ts`](../../../services/wikime-web/lib/constants.ts), [`dtos.ts`](../../../services/wikime-web/lib/dtos.ts), [`apiClient.ts`](../../../services/wikime-web/lib/apiClient.ts), [`chatStore.ts`](../../../services/wikime-web/stores/chatStore.ts), [`useChatStream.ts`](../../../services/wikime-web/hooks/useChatStream.ts), [`StreamingMessage.tsx`](../../../services/wikime-web/components/chat/StreamingMessage.tsx), [`CitationCardsTray.tsx`](../../../services/wikime-web/components/chat/CitationCardsTray.tsx), and [`ChatMessage.tsx`](../../../services/wikime-web/components/chat/ChatMessage.tsx).
  - Supports `understanding` / `checking_evidence` / `verifying` monotonic stages with unknown-stage fallback, `"Waiting for verified answer before releasing response"` and `"Verified response"` indicators (honoring `prefers-reduced-motion`), explicit `"Inspect evidence"` lookup with honest unavailable states, and distinct `"Partial answer"` / `"Conflicting sources"` / `"Missing from saved knowledge"` / `"Source disagreements"` / `snapshot_disclaimer` / `KNOWLEDGE_CHANGED` displays.
  - Tests: [`v2-stage11-chat-ux.test.tsx`](../../../services/wikime-web/__tests__/v2-stage11-chat-ux.test.tsx) (`4 passed`), [`e2e/v2-chat-knowledge-ux.spec.ts`](../../../services/wikime-web/e2e/v2-chat-knowledge-ux.spec.ts) (`2 passed` Playwright E2E on desktop & `390x844` mobile against fresh `.next/standalone/server.js`).

---

## Stage 11.2 — Operational Controls and Cost Accounting (`P11.S2.T1` – `P11.S2.GATE`)

- **Multi-Stage Token Accounting, Redaction, Capacity Isolation & Worker Metrics (`wikime-ai` & `wikime-backend`):**
  - Created [`v2_telemetry.py`](../../../services/wikime-ai/app/rag/v2_telemetry.py) (`TokenUsageBreakdown`, `RedactedDiagnosticEvent`, `sanitize_diagnostic_payload`, `WorkerReliabilityMetrics`, `DEFAULT_ALERT_THRESHOLDS`, `evaluate_worker_alerts`) and extracted lane primitives into [`app/nvidia/lanes.py`](../../../services/wikime-ai/app/nvidia/lanes.py) (`ProviderLaneLimiter`, `use_provider_lane`, `get_active_provider_lane`) so `NvidiaHttpClient` stays completely free of `app.rag` circular imports.
  - Updated [`config.py`](../../../services/wikime-ai/app/config.py), [`client.py`](../../../services/wikime-ai/app/nvidia/client.py), [`worker.py`](../../../services/wikime-ai/app/worker.py), [`v2_pipeline.py`](../../../services/wikime-ai/app/rag/v2_pipeline.py), [`app/rag/__init__.py`](../../../services/wikime-ai/app/rag/__init__.py), and [`chat/router.py`](../../../services/wikime-backend/app/chat/router.py) for dedicated chat-vs-worker provider semaphores, bounded worker task execution/deadlines, per-request retry/repair token attribution to `auth.user_id`, and allowlisted zero-private-text diagnostics.
  - Published operational runbook [`docs/deployment/observability-and-alerts.md`](../../deployment/observability-and-alerts.md).
  - Tests: [`test_v2_observability_and_bounds.py`](../../../services/wikime-ai/tests/test_v2_observability_and_bounds.py) (`8 passed`) and [`test_v2_token_accounting_and_telemetry.py`](../../../services/wikime-backend/tests/test_v2_token_accounting_and_telemetry.py) (`PG 18`, zero `caplog` private leakage).

---

### Full Cross-Service Phase 11 Gate Verification
- `wikime-web`: **`29 test files / 213 tests passed`** (`vitest run`), **`pnpm lint`**, **`pnpm typecheck`**, **`pnpm build`**, and **`2/2` Playwright E2E** clean
- `wikime-db` (live PG 18, Phases 0–11): **`143 passed in 68.95s`**
- `wikime-backend` (live PG 18): **`146 passed in 54.56s`**
- `wikime-ai` (Phases 0–11): **`499 passed, 3 xfailed in 76.66s`**
- `ruff check` on all Phase 11 DB, Backend, and AI Python files: **`All checks passed!`**
