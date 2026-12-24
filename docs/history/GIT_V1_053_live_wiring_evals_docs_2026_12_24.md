# V1_053 Live Pipeline Wiring, Unit Repo Cleanup, Ablations & Docs Summary (2026-12-24)

- **Task ID:** `V1_053` (active — Knowledge-First Assistant & Three-Layer Ingestion Rebuilds)
- **Branch:** `feat/v1-053-knowledge-first-rebuild` (local commits only; not pushed)

## Changes
1. **AI Live Wiring & Layer-2 Retrieval:** Wired `build_assistant_pipeline(...)` in `services/wikime-ai/app/main.py` (`contextvars`-isolated tenant scoping, fail-loud `503`), added Layer-2 `search_units_fts` + `matched_units` (14 keys, temporal `NULL`s) + `is_partial_source`/`unreadable_pages` + `rerank_relevance_threshold` to `source_retriever.py`, and added full real PG16 + Qdrant E2E test `test_v1_053_full_pipeline_e2e.py`.
2. **DB & Backend Unit Pagination Cleanup:** Added paginated all-state `KnowledgeUnitsRepository.list_units_for_draft(...)` with `COALESCE` `subject_scope` override on `mark_not_personal`; removed remaining inline read SQL fallback from `IngestService.list_draft_units(...)`.
3. **Eval Runners & Ablations:** Added `run_ablation_eval.py` (planner `0.5833 -> 1.0`, enrichment `0.7143 -> 1.0`), `run_obs_rebuild_eval.py` (enforced `0o600` private output, SHA-256 drift check, redacted stdout/Markdown), and `test_v1_053_ablation_and_obs_eval.py`.
4. **Docs Sync:** Updated `docs/architecture/text-knowledge-design.md`, `services/wikime-ai/docs/ARCHITECTURE.md`, `services/wikime-backend/docs/API_CONTRACTS.md`, and `services/wikime-db/docs/ARCHITECTURE.md`.
5. **Plans & Sprint:** Updated checkboxes in both active `V1_053` plans and `SPRINT.md`.

## Verification
- `test_v1_053_full_pipeline_e2e.py` + `test_v1_053_assistant_pipeline.py` + `test_single_entry_point_fail_loud.py`: **33/33** passed; `ruff` clean.
- DB `test_v1_053_sections_and_three_layer.py`: **7/7** passed; Backend `test_v1_053_batch_and_sections.py` + `test_v1_053_ingress_and_idempotency.py`: **11/11** passed; `ruff` clean.
- `test_v1_053_ablation_and_obs_eval.py`: **3/3** passed; `run_obs_rebuild_eval.py --offline-deterministic`: `4/4` honesty, `15/20` offline hits, `5/8` offline controls (`0o600` verified).
- Infra/governance CI checks green; web `format:check`, `lint` (0 errors), and `typecheck` green.
