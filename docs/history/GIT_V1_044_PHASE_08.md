# GIT Summary: `[V1_044]` Phase 8 — Hybrid Retrieval, Summary-to-Child Routing, Calibrated Reranking & Dev Ablations

- **Task ID & Title:** `[V1_044]` Sequential Implementation of WikiMe's Text Knowledge Layer (`Phase 8`)
- **Branch:** `main` (local phased commit; not pushed to `origin/main`)
- **Changes Summary:**
  - **Stage 8.1 (`P08.S1.T1`–`P08.S1.GATE`):**
    - Extended `wikime_db.repositories.evidence.KnowledgeEvidenceRepository` with `search_active_chunks_fts` (dual `tsv_simple` + `tsv_english`, strict + relaxed `OR`), `search_exact_identifiers` (`exact_identifier` preferred over `folded_identifier`), `search_child_chunks_for_versions`, `verify_v2_chunks`, and `search_historical_assertions`; added real PG 18 tests in `services/wikime-db/tests/test_v2_evidence_retrieval_repo.py` (`5 passed`).
    - Added `services/wikime-ai/app/rag/v2_retriever.py` (`V2HybridRetriever` implementing 40 dense / 40 FTS / 20 exact identifier / 5 summaries -> 8 children routing, RRF `k=60`, authoritative PG check with bounded stale overfetch, and gated historical assertion lookup); added `test_v2_hybrid_retriever.py` (`12 passed`) and live PG 18 + Qdrant `test_v2_hybrid_retrieval_integration.py` (`4 passed`).
  - **Stage 8.2 (`P08.S2.T1`–`P08.S2.GATE`):**
    - Added `services/wikime-ai/app/rag/v2_reranker.py` (`select_candidates_for_rerank` subquestion-preserving `<= 80` cap, batched `V2Reranker`, deterministic tie-breaking, raw-score provenance without percentage-confidence claims, `RerankerProviderError`); added `test_v2_reranker.py` (`21 passed`).
    - Added `services/wikime-ai/app/rag/v2_calibration.py` (dev-only `calibrate_rerank_threshold` selecting `0.8` with SHA-256 checksums and `HeldOutLeakageError` guard, plus 6-route dev ablation harness across 150 dev questions, 6 categories, and `en`/`hinglish`/`hi` languages with explicit `regression_blockers`), generated `tests/eval/v2_benchmark/calibration_dev_report.json`, and added `test_v2_calibration_and_ablations.py` (`6 passed`).
    - Exported Phase 8 APIs via `services/wikime-ai/app/rag/__init__.py` and updated `docs/AI_PLAN.md`, `plan_v1_044_text_knowledge_layer.md`, `docs/PROGRESS.md`, `SPRINT.md`, `services/wikime-{ai,db}/docs/ARCHITECTURE.md`, and `docs/history/ai-implementation/phase_08_hybrid_retrieval.md`.
- **Verification:**
  - `wikime-db` (live PG 18): `134 passed in 58.40s`
  - `test_v2_hybrid_retrieval_integration.py` (live PG 18 + live Qdrant): `4 passed in 7.71s`
  - `wikime-ai` (Phases 0–8 offline suite): `425 passed, 4 skipped (verified live above), 3 xfailed in 48.28s`
  - `wikime-backend` (chat/isolation/clarification/deletion on live PG 18): `11 passed in 11.60s`
  - `ruff check` on all Phase 8 Python files: clean
