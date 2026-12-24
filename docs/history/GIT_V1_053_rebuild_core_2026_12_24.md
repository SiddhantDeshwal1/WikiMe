# V1_053 Milestone Change Summary (2026-12-24)

- **Task ID:** `V1_053` (active — Knowledge-First Assistant & Three-Layer Ingestion Rebuilds)
- **Branch:** `feat/v1-053-knowledge-first-rebuild` (local commits only; not pushed)
- **Active Plans:**
  - `docs/plans/ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md`
  - `docs/plans/ongoing/plan_v1_053_ingestion_rebuild.md`
- **Archived:** `docs/plans/completed/plan_v1_053_master_execution.md` (superseded; unclosed `V1_046` live observation notes preserved)

## Summary of Changes
1. **Plan Governance & Phase 0 Fixtures:** Activated only the two rebuild plans, updated cross-references & `.gitignore` for private `0600` eval files, created 12 synthetic frozen ingestion fixtures (`manifest.json` SHA-256 verified) and `benchmark_docling_arm64.py`.
2. **DB (`services/wikime-db/`):** Added idempotent migrations `0012` (`knowledge_sections` + line provenance + parity counter) and `0013` (`ingest_batches`, `knowledge_units`, `knowledge_section_summaries`, 3-layer job types), synced `schemas/schema.sql`, added `sections_and_units.py`, updated `ingest.py` (separate batch sources, 5-state transitions, expired-draft `storage_keys` + job cancellation, `retry_draft` expiry reset), `jobs.py` (v2 idempotency/build columns), and `vector_store.py` (payload indexes + `verify_build_vector_parity`).
3. **Backend (`services/wikime-backend/`):** Hardened `storage.py` (200k text cap, stream-read DOCX ZIP-bomb/ratio/entry/traversal/XXE guards, `%PDF-`/NUL/UTF-8 rejection, `asyncio.to_thread`, extension-preserving `sanitize_filename`, opt-in partial-batch validation), bounded `request.form()`, added `Deprecation: true` on `/assertions`, `/units` + `/units/{unit_id}/decision` + `PATCH` tags, fixed `confirm_draft`/`resolve_conflict` idempotency reservation leaks, filtered empty `streaming` placeholders on chat hydration, and cleared citations on `general_fallback`/`outside_notes`.
4. **AI Ingestion & Extractors (`services/wikime-ai/`):** Extended `protocols.py` completeness contract, upgraded `pdf.py` (partial-page honesty) and `docx.py` (lossless Markdown + XXE/UTF-16LE/chunk-boundary hardening), added lazy `docling_pdf.py` (`DOCLING_ENABLED=False`), added `app/ingestion/` (`section_builder`, `source_stage1_indexer`, `bounded_enricher`, `span_and_policy_validator`, `overlap_detector`, `retrieval_aids`), and fixed worker expired-draft `storage_keys` cleanup.
5. **AI Assistant Pipeline (`services/wikime-ai/`):** Added standalone `events.py`, `safety.py`, `section_chunker.py`, `index_publisher.py`, `question_planner.py`, `source_retriever.py`, `evidence_assembler.py`, `grounded_answerer.py`, `verification_gate.py`, `assistant_pipeline.py`, typed settings in `config.py`, and fail-loud `503 KNOWLEDGE_RUNTIME_UNAVAILABLE` route in `main.py`.
6. **Web Chat Lifecycle (`services/wikime-web/`):** Fixed all 6 disappearing-message triggers via keyed pending-turn state machine (`chatStore.ts`, `chatStreamManager.ts`, `useChatStream.ts`, `apiClient.ts`, `ChatWorkspace.tsx`, `Sidebar.tsx`, `HistoryDrawer.tsx`, `SearchModal.tsx`), added Retry & draft restoration, active-chat bare `/upload`, strict `"Verified response"` pill gating, and `"Outside your notes"` citation suppression.
7. **Web Ingestion UI (`services/wikime-web/`):** Added `validateIngestFilesPartial`, 5-state/batch/unit DTOs, bounded concurrent polling + immediate `source_searchable` cache invalidation, persistent partial-extraction banner, personal-fact triage, editable tags, conflict `target_scope`/excerpts, and `LibraryDrawer` `submitMemoryCorrection`.

## Verification
- `services/wikime-db/tests/`: `172/172` passed against PostgreSQL 16 (migrations `0001`–`0013` replayed twice idempotently + `schema.sql` idempotency).
- `services/wikime-backend/tests/`: `8/8` new + `101/101` regression passed; `ruff` clean on changed files.
- `services/wikime-ai/tests/`: `100/100` sweep passed against PG16 + Qdrant (`83/83` extractor suite, `30/30` ingestion pipeline, `29/29` assistant pipeline, `2/2` fail-loud entry point, core regressions); `ruff` clean on new files.
- `services/wikime-web/`: `format:check`, `lint`, `typecheck`, `pnpm build` (`18/18` routes), `chat-message-lifecycle.test.tsx` (`10/10`), `knowledge-first-fallback.test.tsx` (`4/4`), `v1-053-ingestion-ui.test.tsx` + regressions (`42/42`).
