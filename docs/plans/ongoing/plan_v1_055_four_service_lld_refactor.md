# V1_055 — Four-Service Low Level Design Refactor

**Task ID:** V1_055  
**Author/Assignee:** @siddhantdeshwal1  
**Started:** 2026-12-27 16:42:07  
**Assignment:** Alongside V1_053 by user request. Preserve its release gates and do not activate production through this task.

## Goal and invariants

Improve readability and changeability of proven hotspots in all four services without changing public or internal endpoints, SSE event names/order, DTOs, error codes, schema, job semantics, tenant isolation, visible UI behavior, or deployment flags. PostgreSQL remains canonical and Qdrant derived. Work on one checkbox at a time; verify and mark it complete before advancing. A failed gate blocks the next checkbox.

## Phase 0 — Baseline and contracts

- [x] Record a clean source revision or isolate pre-existing working-tree changes; capture current flags, migrations, and generation routing.
- [x] Inventory web/backend/AI API shapes, SSE event sequences, DB repository exports, job transitions, and user-visible ingestion/chat flows using synthetic fixtures.
- [x] Run and record complete DB, backend, AI, and web baseline suites plus web format/lint/typecheck/build/E2E; record unavailable prerequisites honestly.

Baseline revision: `9f15450483f692db10eb3053340219374e6b8a0c` (CI run `52139481573` green across all jobs). At intake, the only working-tree changes were V1_055 tracking files (no uncommitted web work). Latest migration is `0014_generation_manifest.sql`. AI config defaults are `KNOWLEDGE_FIRST_ENABLED=True`, `KNOWLEDGE_ACCURACY_V2_ENABLED=False`, `ASSISTANT_PIPELINE_ENABLED=False`, `DOCLING_ENABLED=False`, `ENABLE_SECTION_SUMMARIES=False`, `QUERY_PLANNER_MODE="conditional"`, `WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS=1`, `MAX_ACTIVE_WORKER_TASKS=1`, `WORKER_JOB_DEADLINE_SECONDS=300.0`; backend defaults are `KNOWLEDGE_RAG_ENABLED=True`, `KNOWLEDGE_ACCURACY_V2_ENABLED=False`. Production generation routing is governed by V1_053 and is not changed by this task.

Contract inventory: the browser calls backend `/api/v1/*`; backend calls AI `/internal/v1/*` through `AiClientProtocol`; `wikime_db.repositories.__init__` exports the shared repository facade (46 symbols) and typed generation snapshot. Captured redacted baseline snapshots (`db_contracts.json`, `backend_openapi.json` [46 paths], `ai_openapi.json` [8 paths], `contracts_summary.json` [94 web DTO exports]). Live chat SSE emits 10 events (`conversation`, `intent`, `status`, `token`, `citation`, `clarification`, `save_proposal`, `no_answer`, `error`, `done`) and consumes 1 internal-only event (`usage`).

Phase 0 baseline results (2026-12-27, disposable Podman `postgres:16-alpine` on `55432` + `qdrant:v1.21.0` on `56333` [note CI pins `v1.12.6`] + isolated `python:3.11-slim` venvs + pinned `tiktoken` SHA-256 verified):
- Governance: `diff -u AGENTS.md GEMINI.md` PASS
- `wikime-db`: `180 passed` (`296.94s`)
- `wikime-backend`: `265 passed, 32 warnings` (`555.87s`)
- `wikime-ai`: `794 passed, 2 skipped, 2 xfailed, 0 failed` (`777` + `17` rerun with `TEST_POSTGRES_URL`/`TEST_QDRANT_URL` pointing to `55432`/`56333`)
- `wikime-web`: `format:check` PASS, `typecheck` PASS, `lint` PASS (`0` errors, `5` warnings), `build` PASS (`18/18`), Vitest `36/36` files / `280/280 passed` (`102.38s` w/ `--maxWorkers=2`), Playwright Chromium E2E `56/56 passed` (`2.2m` on isolated `PLAYWRIGHT_PORT=3099`). Note: live-provider `NVIDIA_API_KEY` quality gates are unrun in local container tests and remain governed by V1_053.

## Phase 1 — Shared database package

- [x] Add characterization coverage for `KnowledgeEvidenceRepository` source revisions, assertions, builds, active retrieval, inspection, transaction ownership, isolation, and rollback.
- [x] Move source/evidence, build/publication, retrieval, and inspection internals into focused collaborators while retaining the repository's public facade and method signatures.
- [x] Verify complete DB tests with disposable PostgreSQL and Qdrant, then affected backend and AI tests; check migration compatibility without adding schema changes.

Phase 1 verification (2026-12-27): split `evidence.py` (7,119L -> 323L facade) into `_evidence/{errors,sql,sources,assertions,builds,activation,retention,retrieval,verification,backfill}.py` + shared `_base.in_tx`. Exact AST signature parity verified across all 46 `repositories.__all__` exports and all 65 methods (`create_index_build` keyword-only params intact; `_in_tx`/`_build_relaxed_or_query_text` aliases intact). `ruff check --no-cache` passed (0 errors), full `wikime-db` suite `185/185 passed` (`234.93s`, incl. `test_evidence_facade_characterization.py` `5/5`), direct `wikime-ai` consumer tests `51/51 passed` (`107.71s`). Zero schema migrations added. Full `wikime-backend` suite verifies DB consumers in Phase 2.

## Phase 2 — Backend

- [x] Characterize `IngestService` batch/review/correction/conflict/confirmation/retry flows and `stream_chat` SSE/replay/persistence behavior.
- [x] Extract focused ingestion use cases and chat turn/event/persistence collaborators behind current services and routes; retain authorization, errors, DTOs, and transaction boundaries.
- [x] Verify full backend suite and DB/AI integration including disconnects, duplicate requests, invalid citations, outage handling, and workspace isolation.

Phase 2 verification (2026-12-27): pinned 3 real baseline quirks in `test_v1_055_ingest_characterization.py` & `test_v1_055_chat_stream_characterization.py` (`11/11` green before split: `generate_merge_draft` returning `None` raises `TypeError` at `service.py:2524`; `AiServiceError` propagates out of `_prepare_merge_payload` while releasing idempotency key; repeating the same conflict action returns `200` vs different action `409`; `stream_chat` exception `done` omits `request_id`; replay omits `X-Request-Id` and includes `retrieval_metadata`; live consumes `usage` internally). Split `app/knowledge/service.py` (5,056L -> 261L facade + `mappers`, `conflict_strategies`, `ingest_submission`, `draft_review`, `corrections`, `conflict_resolution`, `confirmation`, `memory_search`) and `app/chat/router.py` (2,329L -> 614L + `telemetry`, `citations`, `replay`, `turn_setup`, `stream_proxy`, `audio`). Broke `chat/router.py` private import of `_draft_to_dto`. Byte-for-byte OpenAPI parity across all 46 paths, `ruff --select F821,F822,F823` clean, full `wikime-backend` suite `276/276 passed` (`774.39s`). Cross-service backend↔worker handoff runs in Phase 3.

## Phase 3 — AI and worker

- [x] Characterize each `KnowledgeWorkerRunner` job type, retries, lease loss, crash recovery, parity, and request-scoped model/generation routing.
- [x] Extract job handlers and runtime composition from `worker.py` and `main.py` behind existing worker and internal HTTP entry points; preserve pipeline stages and flags.
- [x] Verify full AI suite, 12 ingestion fixtures, real PostgreSQL/Qdrant publication tests, and V1_053 live quality gates where available.

Phase 3 verification (2026-12-27): pinned 7 characterization tests (`test_v1_055_worker_characterization.py`, `test_v1_055_runtime_composition_characterization.py`) green on unmodified code. Split `app/worker.py` (4,658L -> 1,097L w/ `JOB_HANDLERS` dict dispatch + `worker_runtime/{context,wake,recovery}.py` + 7 handlers) and `app/main.py` (1,796L -> 884L + `composition/{assistant,runtime}.py`). AI OpenAPI `8/8` paths byte-for-byte identical, `ruff --select F821,F822,F823` clean. Initial full suite surfaced 3 wrapper signature mismatches (fixed in `worker.py` & `main.py`); rerun of all affected suites (`test_neon_sleep_ai`, `test_v1_053_backend_worker_handoff`, `test_v1_053_worker_three_layer`, `test_v1_053_full_pipeline_e2e`, `test_v1_055_worker_characterization`, `test_v2_observability_and_bounds`, `test_worker`, `test_worker_chunk_cache`) passed `44/44` (`2` skipped; combined `801 passed, 2 skipped, 2 xfailed, 0 failed`). `run_ingestion_eval.py --with-postgres --with-qdrant` passed `12/12` fixtures (`25/25` builds, `100.0%` parity & span accuracy, `0` invented dates). `assistant_pipeline.py` and legacy v1/v2 modules untouched; live-provider `NVIDIA_API_KEY` quality gates remain unrun and gated by V1_053.

## Phase 4 — Web

- [x] Characterize `useChatStream`, `chatStore`, stream manager, `IngestReviewCard`, and `apiClient` with lifecycle, route, DTO, and error-contract tests.
- [x] Separate parsing/turn state/navigation, ingestion review actions/presentation, and API endpoint domains behind compatibility exports; preserve routes and UX.
- [x] Verify full Vitest, format, lint, typecheck, production build, and Chromium E2E for auth, upload/review, search, chat/reload/retry, citations, and keyboard/mobile use.

Phase 4 verification (2026-12-27): pinned `v1-055-api-client-characterization.test.ts`, `v1-055-chat-stream-characterization.test.tsx`, and `v1-055-ingest-review-characterization.test.tsx` (`8/8` green on unmodified code). Split `lib/apiClient.ts` (1,351L -> 66L barrel facade + `lib/api/{http,auth,chat,ingest,memories,conflicts,usage,audio}.ts`, preserving all 3 `vi.mock('@/lib/apiClient')` test seams), extracted `lib/sseParser.ts` (159L), `lib/chatStreamStages.ts` (62L), `hooks/useTokenBatchBuffer.ts` (81L) behind `hooks/useChatStream.ts` (1,197L -> 942L), and extracted `components/ingest/reviewHelpers.ts` (181L) + `components/ingest/review/PartialExtractionBanner.tsx` (68L) from `IngestReviewCard.tsx` (1,770L -> 1,567L). Fixed jsdom canvas warning spam in `vitest.setup.ts` (`237` -> `0`). Verified `format:check`, `typecheck`, `lint` (`0` errors), Vitest `39/39` files / `288/288` tests (`92.40s`), `pnpm build` (`18/18`, `/chat` `284 kB`), and Chromium Playwright E2E `56/56` (`2.2m`, `PLAYWRIGHT_PORT=3099`). Note: full JSX/state extraction of `IngestReviewCard` internals and `useChatStream` frame handler was left conservative to avoid altering subtle ref/effect behavior without separate defect tickets.

## Phase 5 — Cross-service acceptance and closeout

- [x] Run browser→backend→AI→DB chat and browser→backend→worker→DB/Qdrant ingestion contract checks; compare against Phase 0 fixtures.
- [x] Verify publication before visibility, interruption recovery, rollback, tenant isolation, and unchanged persisted/streamed answers.
- [ ] Run full affected monorepo parity gates on one revision; update service architecture docs, record unrun live gates, and close sprint/progress only after all checks pass.

Phase 5 local verification (2026-12-27):
- Contract parity vs Phase 0 frozen baseline (`9f15450`): `DB_CONTRACT_PARITY=EXACT` (46 exports, transitions, `create_index_build` sig), `BACKEND_OPENAPI_PARITY=EXACT` (46 paths), `AI_OPENAPI_PARITY=EXACT` (8 paths), `WEB_DTO_PARITY=EXACT` (94 exports), `MIGRATIONS_CHANGED=0`, `diff -u AGENTS.md GEMINI.md` PASS, zero forbidden `next/font/google` imports.
- Cross-service & invariant verification: `test_v1_053_backend_worker_handoff`, `test_v1_053_full_pipeline_e2e`, `test_v1_053_worker_three_layer`, `run_ingestion_eval.py --with-postgres --with-qdrant` (`12/12` fixtures, `25/25` builds, `100.0%` parity & span accuracy, `0` invented dates), `test_evidence_facade_characterization.py` (tenant isolation, outer-tx rollback, concurrent activation/route CAS races).
- Architecture docs updated across `services/wikime-{db,backend,ai,web}/docs/ARCHITECTURE.md`.
- Disposable Podman containers (`wikime-v1055-pg`, `wikime-v1055-qdrant`) removed after verification.
- Remaining unrun/gated items (plan stays in `docs/plans/ongoing/` until authorized release closes): live-provider `NVIDIA_API_KEY` quality gates (`dev_150`, `obs.md`), Qdrant `v1.12.6` CI image run (local used cached `v1.21.0`), git commit/push/CI watch (not requested yet), and authorized production canary/release gated on `V1_053`.

## Course rationale

Apply Single Responsibility to long workflow files and Dependency Inversion at existing service boundaries. Follow the InterviewReady test-driven change lesson: characterize behavior first, keep callers working, test after each extraction, and back out a split if it costs more than it saves. Do not add a pattern, dependency, or schema solely to reduce file length.
