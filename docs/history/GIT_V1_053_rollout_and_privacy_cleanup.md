# GIT Summary — [V1_053] Rollout Verification, Chat-Model Pinning & Synthetic Data Cleanup

- **Task ID & Title:** `[V1_053]` WikiMe Master Execution — Rollout & Data Protection Phase 1 (unfinished gates remain open in `docs/PROGRESS.md` and `SPRINT.md`)
- **GENAI:** `YES`

## Changes Summary
- Verified `alpha-home-01` running commit `c1f4fd60af8c46d8dc83c6c6d9d2a178862c24e4` across `wikime-ai`, `wikime-backend`, `wikime-web`, `wikime-outbox-worker`, and `wikime-knowledge-worker`; AI `/readyz` (`postgres: ok`, `qdrant: ok`) and `https://wikime.dev/healthz` (`200 ok`).
- Verified live `c1f4fd6` safe FTS-only outage fallback on `alpha-home-01` (zero private note text printed):
  - **MISS:** `degraded_no_match` (`embedding_unavailable`, `cites=0`, `NOTICE=True`, `LIMITED_MISS=True`, `EFF_MODEL=None`).
  - **HIT:** `degraded_fts_only` (`embedding_unavailable`, `cites=1`, `NOTICE=True`, `EFF_MODEL=None`).
- Added the three explicit chat-model pins (`EVERYDAY_MODEL`, `REASONING_MODEL`, `INTENT_CLASSIFIER_MODEL`) to `/opt/wikime/env/prod.env` matching `infra/ansible/group_vars/all/main.yml` defaults (timestamped backup preserved, `0600`; `EMBEDDING_MODEL` and `RERANK_MODEL` untouched).
- Added exact ignore rule `/docs/knowledge_base/obs.md` to `.gitignore` and replaced personal identifiers/employer/graduation year/locations in tracked `v1_053` reports and `obs_indirect_25.json` with synthetic placeholders. Recorded caveat that prior public commit `c7d9fa0` may still contain earlier excerpts (assess coordinated history rewrite later).
- Reordered remaining `V1_053` execution steps in `plan_v1_053_master_execution.md` and `SPRINT.md` so time-sensitive Phase 6 (`V1_033` Neon DataOps recovery before `2026-12-25`) runs first, followed by Phase 7 (`V1_046`), Voyage evaluation (`voyage-4` + `rerank-3`), Phase 5/V1_044 gates, and the dedicated-account `## Test todo` dry run.

## Files Touched / Created
- `.gitignore`, `SPRINT.md`, `docs/plans/ongoing/plan_v1_053_master_execution.md`
- `docs/history/ai-implementation/v1_053_{obs_25_eval,obs_pipeline_25_eval,phase1_baseline}.md`
- `services/wikime-ai/tests/eval/obs_indirect_25.json`
- `docs/history/GIT_V1_053_rollout_and_privacy_cleanup.md`

## Verification
- `git check-ignore -v docs/knowledge_base/obs.md` matched `.gitignore:36`.
- `grep` confirmed zero remaining `obs.md` personal identifiers in tracked `docs/history/ai-implementation/` or `services/wikime-ai/tests/eval/` (remaining `Bengaluru` hits are strictly pre-existing synthetic `v2_benchmark` Ops Memo fixtures).
- Live `alpha-home-01` probes verified `c1f4fd6` image labels, `/readyz`, `degraded_no_match`, `degraded_fts_only`, and `prod.env` pins (`0600`).
