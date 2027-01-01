# [V1_056] Modal Smoke Test & Qwen3 Reranker Calibration Checkpoint

- **Task ID & Title:** `[V1_056]` Modal `wikime-inference` (`Qwen3-Embedding-8B` + `Qwen3-Reranker-4B`) & Full Local DB Migration
- **Status:** In Progress (live Modal smoke test & reranker calibration verified; `alpha-home-01` SSH bootstrap, PG 18 rehearsal, backfill, and prod config cutover remain)

## Changes Summary
- **Plan verification update (`docs/plans/ongoing/plan_v1_056_modal_qwen3_and_local_dbs.md`):** Marked Phase 1 `test_api_contracts.py` (all FastAPI/Pydantic tests in Python 3.11.15) and authenticated `test_smoke_modal.py` (`CHECK_POST_IDLE=1`) complete; updated Phase 2 test status note (`test_modal_qwen3_adapters.py` passing, `wikime-backend` `86 passed / 190 skipped` without PG/Qdrant, `test_v1_053_backfill_cli.py` timed out locally).
- **Sprint checkpoint (`SPRINT.md`):** Recorded live Modal smoke latencies/determinism and `calibrate_qwen3_rerank.py` results against `obs.md` (`mrr=0.9267`, `recall_at_5=0.9650`, `recall_at_10=1.0000`, negative true misses `max_prob <= 0.0005`, threshold sweep comparison).

## Files Touched / Created
- `docs/plans/ongoing/plan_v1_056_modal_qwen3_and_local_dbs.md`
- `SPRINT.md`
- `docs/history/GIT_V1_056_smoke_and_calibration.md`

## Verification
- Prior runs in this session: `101/101` passed (`test_api_contracts.py`, `test_modal_qwen3_adapters.py`, `test_calibrate_qwen3_rerank.py`, `test_v2_config.py`, `test_v2_reranker.py`), authenticated `test_smoke_modal.py` (`CHECK_POST_IDLE=1`) passed, live `calibrate_qwen3_rerank.py` + 8 negative controls completed, `diff -u AGENTS.md GEMINI.md` identical, `validate-oci-secrets-map.py` (`11` active) passed.
- Pre-push test suite explicitly skipped at user request for this docs-only checkpoint push.
