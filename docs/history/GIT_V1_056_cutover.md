# GIT Summary — [V1_056] Live Cutover to Local PG 18, Local Qdrant v1.21.0, and Modal `wikime-inference`

## Task ID & Title
- `[V1_056]` Modal `wikime-inference` (`Qwen3-Embedding-8B` + `Qwen3-Reranker-4B`) & Full Local DB Migration

## Changes Summary
- Executed final write-frozen Neon PG 18.7 -> local `postgres:18-alpine` (`wikime_postgres_v18_data`) cutover (`cutover-local-pg18.sh --mode cutover --confirm`) with 6/6 parity PASS (`18.7 == 18.7`, `45` tables, `172` indexes, `727` constraints, `45/45` row counts, `14/14` `schema_migrations` checksums).
- Installed managed Podman Quadlets (`wikime-postgres.service` PG 18 + `wikime-qdrant.service` `v1.21.0`), updated host `/opt/wikime/config/oci-secrets.json` (11 active mapped secrets; `alpha-vault-01` untouched), updated `/opt/wikime/env/prod.env` (preserving `OWNER_EMAIL=admin@wikime.dev`), validated/reloaded `/etc/caddy/Caddyfile` (`200s` proxy timeouts), and disabled `wikime-neon-backup.timer`.
- Backfilled local `wikime_memories_qwen3_8b_1024` via live Modal `Qwen/Qwen3-Embedding-8B` (`--include-legacy-reconstructed`), removed stale rehearsal points, refilled cleanly (`115` chunk + `3` summary = `118` exact points), and passed `--verify-only` (`3/3`, `0` cross-tenant hits, `generation_marked_validated: true`).
- Deployed via `pull-deploy.sh` (`DEPLOY_INDEPENDENCE_PASS`: DB container IDs & `StartedAt` unchanged across redeploy), re-enabled `wikime-auto-deploy.timer`, verified zero Neon/Qdrant Cloud/CF-token env across all 8 active containers, and passed PG 18/Qdrant restart recovery (`45` tables, `118` exact points, all endpoints `200`).
- Locked provisional `RERANK_RELEVANCE_THRESHOLD=0.10` (`qwen3-rerank-4b-cal-v1-provisional`) and `MAX_RERANK_CANDIDATES=50`.
- Archived `docs/plans/ongoing/plan_v1_056_modal_qwen3_and_local_dbs.md` -> `docs/plans/completed/plan_v1_056_modal_qwen3_and_local_dbs.md` and synced `docs/PROGRESS.md`, `SPRINT.md`, `docs/database/README.md`, `docs/authentication/vault.md`, and `infra/README.md`.

## Files Touched / Created
- `docs/plans/completed/plan_v1_056_modal_qwen3_and_local_dbs.md` (moved from `docs/plans/ongoing/`)
- `docs/PROGRESS.md`
- `SPRINT.md`
- `docs/database/README.md`
- `docs/authentication/vault.md`
- `infra/README.md`
- `docs/history/GIT_V1_056_cutover.md` (archived from `GIT.md`)

## Verification
- CI run `53168354534` (`3ba8c9c`): **success** (all test suites, Modal contracts, dual-arch builds, manifests, attestations).
- Host cutover: `fetch-oci-secrets.py --check-only` (`11/11` active), `cutover-local-pg18.sh --mode cutover --confirm` (`6/6` parity), `backfill_ingestion_generation.py --verify-only` (`passed: true`, `118` exact points: `115` chunk + `3` summary), `pull-deploy.sh` (`10/10`, `DEPLOY_INDEPENDENCE_PASS`), zero-cloud-calls audit (`8/8` clean), restart recovery (`45` tables, `118` points, all `/healthz`/`/readyz` `200`).
- Unrun / deferred: live authenticated browser upload/chat E2E (no user session token on server); Redis query/rerank caching and off-host backups deferred per user instruction; `RERANK_RELEVANCE_THRESHOLD=0.10` is provisional pending held-out validation.
