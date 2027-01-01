# [V1_056] Phase 4–5 Cutover Tooling, Calibration & Docs Sync

- **Task ID & Title:** `[V1_056]` Modal `wikime-inference` (`Qwen3-Embedding-8B` + `Qwen3-Reranker-4B`) & Full Local DB Migration
- **Status:** In Progress (all repo code, tooling, tests, runbook, and docs complete; live cutover requires `wikime-deploy`/`sudo` and Vault keys per `docs/database/v1-056-local-cutover-runbook.md`)

## Changes Summary
- **Cutover script & offline tests (`infra/scripts/cutover-local-pg18.sh`, `test_cutover_local_pg18.sh`):** Dry-run-by-default Neon PG 18.7 -> local `postgres:18-alpine` dump/restore script using RAM-backed `0600` `PGPASSFILE` and 6-metric parity verification (`server_version`, table count, per-table row counts, index count, constraint count, `schema_migrations` checksums).
- **Calibration CLI & unit tests (`services/wikime-ai/scripts/calibrate_qwen3_rerank.py`, `tests/test_calibrate_qwen3_rerank.py`):** Offline + live `POST /v1/rerank` threshold calibration sweeping `raw_score` and `probability`, Recall@5/10, MRR, `50` vs `80` pre-rerank recall comparison, and versioned JSON report.
- **Runbook & docs sync (`docs/database/v1-056-local-cutover-runbook.md`, `docs/database/README.md`, `docs/authentication/vault.md`, `infra/README.md`, `infra/wikime-inference/README.md`, `SPRINT.md`, `plan_v1_056_modal_qwen3_and_local_dbs.md`):** Documented live Modal URLs, pinned HF SHAs, `gpu=["A10G", "L4"]` findings, staged `main.yml`/`oci-secrets.json` diffs, rollback, and clear live vs target status.

## Verification
- `shellcheck infra/scripts/cutover-local-pg18.sh infra/scripts/test_cutover_local_pg18.sh`: PASS
- `bash infra/scripts/test_cutover_local_pg18.sh`: `8/8 PASS`
- `python3 -m unittest` & Python 3.11 `pytest` on `test_calibrate_qwen3_rerank.py`: `9/9 PASS` (`0.07s`)
- `diff -u AGENTS.md GEMINI.md`: identical
