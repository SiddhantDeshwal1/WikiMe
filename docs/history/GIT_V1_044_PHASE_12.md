# GIT Summary: `[V1_044]` Phase 12 — Legacy Backfill, Mixed-Corpus Adapter, Frozen Held-Out Eval & Release-Readiness Report

- **Task ID & Title:** `[V1_044]` Sequential Implementation of WikiMe's Text Knowledge Layer (`Phase 12`)
- **Branch:** `main` (local phased commit; not pushed to `origin/main` pending explicit user approval `P12.S3.T2`)
- **Changes Summary:**
  - **Stage 12.1 (`P12.S1.T1`–`P12.S1.GATE`):**
    - Added [`legacy_backfill.py`](../../services/wikime-ai/app/publication/legacy_backfill.py) (`LegacyProvenanceQuality`, `classify_legacy_memory`, `LegacyBackfillRunner`, `rollback_generation`) and [`legacy_mixed_adapter.py`](../../services/wikime-ai/app/rag/legacy_mixed_adapter.py) (`LegacyBaselineChunkAdapter`, `merge_mixed_corpus_candidates`, `verify_legacy_citation_for_release`), wired into `app/publication/__init__.py` and `app/rag/__init__.py`, paired with PG 18 repo methods in `wikime-db`.
    - Added PG 18 & unit test suites: `services/wikime-db/tests/test_v2_legacy_backfill_repo.py` (`4 passed`), `services/wikime-ai/tests/test_v2_legacy_backfill_and_mixed.py` (`5 passed`), `services/wikime-ai/tests/test_v2_phase12_backfill_pg.py` (`1 passed`).
  - **Stage 12.2 & Stage 12.3 (`P12.S2.T1`–`P12.S3.T3`):**
    - Added [`v2_release_eval.py`](../../services/wikime-ai/app/rag/v2_release_eval.py) + `services/wikime-ai/tests/test_v2_release_eval.py` (`5 passed`) implementing frozen SHA-256 bundle verification (`bundle_sha256`), once-only held-out evaluation (`HeldOutGuardError`), `A3` retrieval/completeness metrics with Wilson 95% CIs, latency/token/cost reporting, and dev ablations.
    - Executed the single once-only 150-question held-out run into [`docs/history/ai-implementation/heldout_150_release_report.json`](./ai-implementation/heldout_150_release_report.json), published [`v2_release_readiness_report.md`](./ai-implementation/v2_release_readiness_report.md) & [`phase_12_release_readiness.md`](./ai-implementation/phase_12_release_readiness.md) honestly recording the single failed gate (`unanswerable_abstention_rate: 0.3333 (3/9) < 0.9500`, `gate_passed: false`), and kept `KNOWLEDGE_ACCURACY_V2_ENABLED=False` untouched.
    - Updated `docs/AI_PLAN.md`, `plan_v1_044_text_knowledge_layer.md`, `docs/PROGRESS.md`, `SPRINT.md`, `services/wikime-ai/docs/ARCHITECTURE.md`, and `services/wikime-db/docs/ARCHITECTURE.md`.
- **Verification:**
  - `wikime-db` (live PG 18): `147 passed in 73.68s`
  - `wikime-backend` (live PG 18): `146 passed, 15 warnings in 56.37s`
  - `wikime-ai` (live PG 18 + Qdrant): `510 passed, 3 xfailed in 93.22s`
  - `wikime-web`: `29 test files / 213 tests passed`, `pnpm typecheck`, `pnpm lint`, `pnpm build` clean
  - `ruff check` & `compileall`: clean
