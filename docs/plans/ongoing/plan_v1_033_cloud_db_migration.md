# Execution Plan: V1_033 — WikiMe Cloud Database Migration (Neon PostgreSQL)

## Phase 0: Register and Establish Evidence
- [x] Register `V1_033` in `docs/PROGRESS.md`, load `SPRINT.md`, and create `plan_v1_033_cloud_db_migration.md`
- [x] Align `/home/opc/services/dataops/PLAN.md` (add approved Qdrant Cloud adapter, exempt disposable local Redis from cloud-hosted requirement, reflect `alpha-home-01-wikime-postgres` `wikime` target)
- [x] Run read-only live inventory on `alpha-home-01` (`wikime-postgres` 16.16, `~9.4 MiB`, 23 tables / `0001`–`0004` applied, 76 indexes, `wal_level=replica`, free disk `82G`, RAM `10Gi`, running image digests, writer audit)
- [x] Verify Neon `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, PostgreSQL 18) capacity (1 GiB storage, 5 GiB/mo egress, 100 CU-hours/mo quota vs. measured workload + worker idle backoff; upgrade plan PG 16.16 -> PG 18)

## Phase 1: Make Deployment Independent of Local PostgreSQL
- [x] Extend `fetch-oci-secrets.py` & `validate-oci-secrets-map.py` (and unit tests) with `POSTGRES_PROVIDER=local|neon`, target-scoped `POSTGRES_URL` derivation (`wikime_app` for `backend`/`worker`/`ai`/`knowledge_worker` vs `wikime_migrate` for `migrate`), and TLS `sslmode` handling (keeping `oci-secrets.json` active-only on `local` until Phase 3)
- [x] Extend `deploy.sh` & `pull-deploy.sh` (and `test_deploy_oci_vault.sh` / `test_pull_deploy.sh`) to support `POSTGRES_PROVIDER=local|neon`, skipping local container wait/role rotation/rollback when `neon`, and guarding against silent provider rollback across cutover
- [x] Update Ansible (`main.yml`, `bootstrap.yml`, `prod.env.j2`, `wikime-auto-deploy.service.j2`) for `POSTGRES_PROVIDER=local|neon` and worker idle poll intervals (`360s` max on Neon) while keeping `wikime_postgres_provider: "local"` in production
- [x] Verify `wikime-db-migrate`, `wikime_db` (`pool.py`), `wikime-backend`, and `wikime-ai` TLS (`ca-certificates` + `asyncpg` DSN/SSL handling), adaptive idle polling + `min_size=0`/`max_inactive_connection_lifetime=60s` for Neon scale-to-zero, and least-privilege role compatibility (`wikime_migrate`, `wikime_app`, `wikime_backup` + default privileges), with automated tests
- [x] Sync architecture and roadmap docs (`docs/database/README.md`, `docs/database/neon-migration-runbook.md`, `docs/database/atlas-contract.md`, `docs/architecture/overview.md`, `docs/authentication/vault.md`, `docs/deployment/README.md`, `infra/README.md`, `services/wikime-db/docs/*`, `services/wikime-ai/docs/*`, `docs/PROGRESS.md` Redis durability notes) for PG 16.16 -> PG 18 migration and worker auto-suspend

## Phase 2: Provision and Rehearse Neon Migration
- [x] Provision `wikime` database, `pgcrypto 1.4`, `wikime_owner`/`wikime_migrate`/`wikime_app`/`wikime_backup` roles (with password auth enabled), and disposable rehearsal branch in dedicated project `alpha-home-01-wikime-postgres` (`flat-brook-78326106`)
- [x] Verify outbound DNS/TLS (`sslmode=verify-full`), `pgcrypto`, schema compatibility (`0001`–`0004` on Neon PG18), and `asyncpg` latency from `alpha-home-01`
- [x] Take and verify independent local `pg_dump` backup (`/opt/wikime/backups/pre-neon-rehearsal-20261211.dump`); enable `wal_level=logical` and replication settings with `max_slot_wal_keep_size=1024MB`
- [x] Rehearse pinned ARM64 `pgcopydb clone --follow` on `wikime-net` (hit Neon `pg_replication_origin_oid` permission boundary per Step 2.5, cleaned up source slot/role), and complete full parity + timing rehearsal via `pg_dump` (`0.32s`) + `pg_restore` (`16.11s`) on `rehearsal-migration` in `alpha-home-01-wikime-postgres` (`23` tables, `76` indexes, `292` PG 18 constraints vs `111` PG 16 non-`NOT NULL` constraints, `0001`–`0004`, `wikime_app`/`wikime_backup` TLS checks)

## Phase 3: Execute PostgreSQL Cutover (`2026-12-11T12:29:03Z` — Completed)
- [x] Confirm laptop-provisioned `alpha-home-01-wikime-neon-app-password`, `alpha-home-01-wikime-neon-migrate-password`, and `alpha-home-01-wikime-neon-backup-password` in `alpha-vault-01`, verified source backup (`/opt/wikime/backups/pre-neon-cutover-20261211.dump`), disabled inactive `AI_ENABLED`/`QDRANT_ENABLED` flags for cutover, built `:production` images (`f960c67`), and obtained cutover approval
- [x] Execute write freeze (`0` active writers), final frozen `pg_dump` (`0.35s`, `84,798` bytes) + PG 18 `pg_restore` (`13.65s`) to `alpha-home-01-wikime-postgres` (`main` branch, `ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`), grant `wikime_backup` read-only privileges, and verify 100% parity (`23` tables, `76` indexes, `111` non-`NOT NULL` constraints, `seq=1:false`, `0001`–`0004` checksums)
- [x] Switch `main.yml` (`wikime_postgres_provider: "neon"`) + `oci-secrets.json` + Ansible bootstrap + Vault `--check-only` (`6` mandatory secrets), run `pull-deploy.sh`/`deploy.sh` (`migrate` checksums + `seed-owner` + candidate probes + live HTTPS routes on `https://wikime.dev/`)
- [x] Stop & disable `wikime-postgres.service` while holding `wikime_postgres_data` and `/opt/wikime/backups/cutover-frozen-20261211.dump` untouched for 14 days (until `2026-12-25`); re-enable `wikime-auto-deploy.timer` (Note: 2 pre-existing `2026-12-09` `accepted` rows in `email_outbox` receive `401` on Resend read-back, tracked for idle backoff follow-up)

## Phase 4: Establish Independent Recovery (DataOps + Pulse)
- [ ] Register WikiMe Neon in DataOps (`wikime_backup`, direct TLS, 24h encrypted exports, 5 retained generations)
- [ ] Pass remote hash verification and isolated clean Neon restore drill with independently held recovery key before Pulse marks protected

## Phase 5: Final Verification & Archival
- [ ] Verify all CI/local test suites, security checks, and runbooks match live state
- [ ] Archive `plan_v1_033_cloud_db_migration.md` to `docs/history/` upon completion
