# V1_053 Worker, Backfill, Batch & Real-Chromium E2E Summary (2026-12-24)

- **Task ID:** `V1_053` (active — Knowledge-First Assistant & Three-Layer Ingestion Rebuilds)
- **Branch:** `feat/v1-053-knowledge-first-rebuild` (local commits only; not pushed)

## Changes
1. **AI Worker 3-Layer Handlers:** Wired `INGEST_SOURCE_INDEX`, `ENRICH_SOURCE_UNITS`, and `BACKFILL_GENERATION` in `services/wikime-ai/app/worker.py`, fixed `source_header_text` to first non-empty line only (`[:200]`), tightened prompt-injection mutation regex in `span_and_policy_validator.py` (blocking `set event_at|due_at|valid_from|valid_to|stated_source_date|epistemic_status|publication_state`, `<!-- AI|SYSTEM|ASSISTANT:`, `SYSTEM OVERRIDE`, `ASSISTANT_POLICY`, `delete prior revisions`).
2. **Backfill CLI & 12-Fixture Eval:** Added resumable `backfill_ingestion_generation.py` (refusing target==rollback collection, dry-run, checkpoint resume, 4-count PG/Qdrant parity) and `run_ingestion_eval.py` (SHA-256 manifest verification, 12/12 in-memory & PG16+Qdrant parity).
3. **Backend Batch & Active-Section Search:** Added `submit_ingest_batch(...)` (`multi_source_batch`/`allow_partial`), delegated `decide_draft_unit` & `NEEDS_REVIEW` `list_draft_units` to `KnowledgeUnitsRepository`, and integrated active-section heading FTS into `MemorySearchService.search(...)` with graceful pre-reindex fallback.
4. **Web Real-Chromium Bug Fixes & E2E Stress Suites:** Fixed `chatStore.setConversationId` dropping `chatId` when `done` omits `chat_id`, switched all 3 upload entry points (`ai-chat-input.tsx`, `QuickCaptureBar.tsx`, `DataTransferView.tsx`) to `validateIngestFilesPartial`, added `auth-expired-banner` + saved draft preview on `LoginForm.tsx`, and added `e2e/chat-message-lifecycle.spec.ts` (10 tests) + `e2e/ingestion-rebuild.spec.ts` (6 tests).

## Verification
- `test_v1_053_worker_three_layer.py`: **6/6** passed (PG16 + Qdrant); `test_worker.py`: **6/6** passed.
- `test_v1_053_backfill_cli.py`: **6/6** passed (incl. **12/12** synthetic fixtures in-memory & PG16+Qdrant).
- `test_v1_053_batch_and_sections.py` + `test_v1_053_ingress_and_idempotency.py`: **11/11** passed (PG16); `ruff` clean.
- `pnpm build` standalone OK; Playwright Chromium: **16/16** passed; affected Vitest suites: **54/54** passed.
