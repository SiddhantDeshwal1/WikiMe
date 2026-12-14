# `[V1_044]` Phase 12 Execution Evidence — Legacy Backfill, Mixed Corpus, and Final Acceptance

**Task ID:** `V1_044`
**Phase:** Phase 12 (`P12.S1.T1` – `P12.S3.T3`)
**Branch:** `main` (local commits per phase; push to `origin/main` deferred for explicit user approval)
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 12.1 — Backfill and Mixed-Corpus Behavior (`P12.S1.T1` – `P12.S1.GATE`)

- **Legacy Inventory & Side-by-Side Resumable Backfill (`wikime-db` & `wikime-ai`):**
  - Added repository methods in [`evidence.py`](../../../services/wikime-db/wikime_db/repositories/evidence.py) (`list_legacy_items_for_backfill`, `create_backfill_source_revision`, `get_backfill_checkpoint`, `save_backfill_checkpoint`, `rollback_build_safely`).
  - Added [`legacy_backfill.py`](../../../services/wikime-ai/app/publication/legacy_backfill.py) and exported symbols in [`app/publication/__init__.py`](../../../services/wikime-ai/app/publication/__init__.py) (`LegacyProvenanceQuality`, `classify_legacy_memory`, `LegacyBackfillStore`, `LegacyBackfillRunner`, `rollback_generation`).
  - Backfills pasted text strictly from authoritative saved originals (`source_text` / `raw_content`), explicitly distinguishes `reconstructed_summary_only` and `missing_original` without ever mislabeling old generated summaries as canonical originals or silently overwriting approved titles/content, checkpoints resumable progress per memory version/manifest, and enforces `UnsafeBuildRollbackError` against pre-correction or deleted-item rollbacks.
- **Mixed-Corpus Verified Baseline Adapter (`wikime-ai`):**
  - Added [`legacy_mixed_adapter.py`](../../../services/wikime-ai/app/rag/legacy_mixed_adapter.py) and exported via [`app/rag/__init__.py`](../../../services/wikime-ai/app/rag/__init__.py) (`LegacyBaselineChunkAdapter`, `AdaptedMixedCandidate`, `merge_mixed_corpus_candidates`, `verify_legacy_citation_for_release`).
  - Preserves file/legacy knowledge retrieval behind verified `memory_chunks` + current-version checks and blocks unsupported or deleted legacy citations at release verification.
- **Tests Verified on Live PostgreSQL 18:**
  - [`test_v2_legacy_backfill_repo.py`](../../../services/wikime-db/tests/test_v2_legacy_backfill_repo.py) (`4 passed`)
  - [`test_v2_legacy_backfill_and_mixed.py`](../../../services/wikime-ai/tests/test_v2_legacy_backfill_and_mixed.py) (`5 passed`)
  - [`test_v2_phase12_backfill_pg.py`](../../../services/wikime-ai/tests/test_v2_phase12_backfill_pg.py) (`1 passed`)

---

## Stage 12.2 — Frozen Once-Only Held-Out Evaluation & Release Readiness (`P12.S2.T1` – `P12.S2.T4`, `A3`)

- **Frozen Evaluation Harness:**
  - Implemented [`v2_release_eval.py`](../../../services/wikime-ai/app/rag/v2_release_eval.py) + [`test_v2_release_eval.py`](../../../services/wikime-ai/tests/test_v2_release_eval.py) (`5 passed`) enforcing SHA-256 bundle freezing (`bundle_sha256`), single-run held-out overwrite guards (`HeldOutGuardError`), exact Wilson 95% intervals, `Recall@80`, `Recall@12`, `nDCG@12`, claim/citation checks, latency percentiles, token/cost accounting, and dev ablation regression checks (`A3`).
- **Once-Only Held-Out Run Output:**
  - Saved full JSON output in [`heldout_150_release_report.json`](./heldout_150_release_report.json) and published analysis in [`v2_release_readiness_report.md`](./v2_release_readiness_report.md).
  - **Honest Release Blocker:** `unanswerable_abstention_rate = 0.3333 (3/9) < 0.9500`; `gate_passed = false`. Per `P12.S2.GATE`, the blocker is preserved transparently with `KNOWLEDGE_ACCURACY_V2_ENABLED=False` unchanged (`P12.S2.GATE` and `P12.S3.GATE` remain blocked until resolved).

---

## Cross-Service Final Acceptance Verification (`P12.S2.T4`)

- `wikime-db` (live PG 18): **`147 passed in 73.68s`**
- `wikime-backend` (live PG 18): **`146 passed, 15 warnings in 56.37s`**
- `wikime-ai` (live PG 18 + Qdrant): **`510 passed, 3 xfailed in 93.22s`**
- `wikime-web`: **`29 files / 213 passed`**, **`pnpm typecheck`**, **`pnpm lint`**, **`pnpm build`** (`18/18` routes) clean
- `ruff check` & `compileall`: **`All checks passed!`**
