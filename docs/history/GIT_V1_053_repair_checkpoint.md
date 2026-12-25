# [V1_053] Repair and Release Checkpoint

**Task ID:** `V1_053` (registered and still open in `docs/PROGRESS.md` pending live-provider evaluation and authorized production canary).  
**Date:** 2026-12-25  
**Branch:** `main`

## Changes Summary

- **Database (`services/wikime-db`):** Added forward-only migration `0014_generation_manifest.sql` (`knowledge_generations`, `knowledge_generation_builds`, `workspace_generation_routes`), synced `schemas/schema.sql`, added `KnowledgeGenerationsRepository` with CAS route switch/rollback and `supersede_prior_versions=True`, added staged item-version visibility (`publish_immediately=False`, `activate_staged_item_version`, `fail_staged_item_version`), fixed `list_orphaned_or_superseded_builds` for staged `INDEXING` corrections and unactivated `VALIDATED` builds, and added `generation_id` filtering plus `fetch_chunks_by_ids` and `search_section_summaries_fts`.
- **Backend (`services/wikime-backend`):** Preserved per-source batch metadata (`source_kind`, `source_filename`, `source_byte_size`), updated API contracts, and forwarded `effective_answer_model`, `query_model`, `verify_model`, `generation_id`, `route_version`, and `collection_name` into chat `retrieval_metadata`.
- **AI Publication, Worker & Backfill (`services/wikime-ai`):** Unified `vector_role="chunk"`, enforced `require_sample_search` and `embedding_fingerprint` checks in `StagedIndexPublisher`, persisted `ingest_drafts` pointers inside `_persist_stage1`, added `reconcile_interrupted_builds`, wired `detect_overlaps` as non-merging review suggestions, gated section summaries on `ENABLE_SECTION_SUMMARIES=False`, added soak dual indexing + primary generation manifest recording + `route_snapshot.collection_name` targeting, and overhauled `backfill_ingestion_generation.py` (live embedder, `WIKIME_ALLOW_FAKE_EMBEDDER=1` guard, all revisions, `skipped_legacy_items`, `--include-legacy-reconstructed`, shadow-only, `--verify-only`, CAS switch/rollback).
- **AI Retrieval, Grounding & Model Routing (`services/wikime-ai/app/rag`, `app/main.py`):** Switched `SourceRetriever` to rank-only cross-route fusion with batched `fetch_chunks_by_ids` before reranking, gated non-citable summary hints, and `extract_bounded_source_window` for oversized sections; added span-grounded `assess_answerability` in `EvidenceAssembler`; hardened `VerificationGate` (`extra="forbid"`, required `claims`/`part_verdicts`/`coverage_omissions`, `unit_index`, verbatim `supporting_quote`, timeout/error fail-closed); wired `model_profile`/`effort`/`think_mode` and request-scoped `GenerationRouteSnapshot` ContextVars in `app/main.py`.
- **Evaluation Runners (`services/wikime-ai/scripts`):** Migrated `run_benchmark.py` onto `KnowledgeAssistantPipeline` with planner/route ablation flags and added authenticated `--live-http` mode to `run_obs_rebuild_eval.py` (`0o600` private JSON, redacted markdown, prod-URL guard).
- **Web (`services/wikime-web`):** Defaulted uploads to `multi_source_batch=true` / `allow_partial=true` with stable idempotency keys and mixed-version legacy response compatibility; replaced `window.history.replaceState` with Next.js App Router `router.replace(..., { scroll: false })` in `useIngest.ts` and `ChatMessage.tsx`; expanded Vitest and real Chromium lifecycle tests.
- **Docs & Runbook:** Added `docs/plans/ongoing/plan_v1_053_repair_and_release.md`, updated `docs/deployment/v1-053-cutover-and-rollback.md` (release hold active + legacy-item coverage gate), and synced `SPRINT.md` and `docs/PROGRESS.md`.

## Verification

- `services/wikime-db/tests/` on isolated PostgreSQL 16: **180 passed**
- `services/wikime-backend/tests/` on isolated PostgreSQL 16: **264 passed**
- `services/wikime-ai/tests/` on isolated PostgreSQL 16 + Qdrant `1.21.0`: **788 passed, 2 xfailed**
- `run_ingestion_eval.py --with-postgres --with-qdrant`: **12/12 fixtures, 25/25 builds, 100.0% parity & span accuracy, 0 invented dates**
- `test_v1_053_generation_routing.py`: **6/6 passed**; `test_v1_053_backend_worker_handoff.py`: **2/2 passed**
- `services/wikime-web`: `format:check`, `lint` (`0` errors), `typecheck`, Vitest **280/280**, `build` (`18/18` routes), Chromium E2E **19/19** (fresh port `3099`)

## Remaining Open Gates

- Phase 5 live-provider `dev_150` + authenticated `obs.md` `20 + 25 + 8` evaluation and human source-span review
- Production legacy-item inventory/rehearsal (`4` items, `0` `knowledge_source_revisions`)
- Phase 6 authorized `alpha-home-01` canary, rollback drill, and post-soak legacy cleanup
