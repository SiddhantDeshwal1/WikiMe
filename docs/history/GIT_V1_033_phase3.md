# Git Commit Summary — [V1_033] Phase 3 (Production Cutover to Neon PostgreSQL 18.7)

- **Task ID & Title:** `[V1_033]` Cloud Database Migration (Neon PostgreSQL) & Store Governance
- **Changes Summary:**
  - Switched `infra/ansible/group_vars/all/main.yml` and `infra/config/oci-secrets.json` to live **Neon PostgreSQL 18.7** (`wikime_postgres_provider: "neon"`, `wikime_postgres_host: "ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech"`, `wikime_postgres_sslmode: "verify-full"`, `wikime_postgres_user: "wikime_app"`, `wikime_postgres_migrate_user: "wikime_migrate"`), mapping `NEON_APP_PASSWORD` and `NEON_MIGRATE_PASSWORD` (`when:POSTGRES_PROVIDER=neon`) with `POSTGRES_URL` derived in RAM.
  - Executed write-frozen Phase 3 cutover on `2026-12-11T12:29:03Z`: froze writers (`wikime-backend`, `wikime-outbox-worker`), took verified dump `/opt/wikime/backups/cutover-frozen-20261211.dump` (`0.35s`, `84,798` bytes), restored via PG 18 `pg_restore` (`13.65s`) into `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, `main` / `wikime`), granted `wikime_backup` read-only privileges, verified `0001`–`0004` checksums + 100% parity (`23` tables, `76` indexes, `111` non-`NOT NULL` constraints, `seq=1:false`), applied Ansible bootstrap + controlled `pull-deploy.sh`/`deploy.sh`, verified loopback + public HTTPS probes, stopped & disabled `wikime-postgres.service` (14-day hold until `2026-12-25`), and re-enabled `wikime-auto-deploy.timer`.
  - Synchronized docs, runbooks, `SPRINT.md`, `plan_v1_033_cloud_db_migration.md`, `docs/PROGRESS.md`, and external `/home/opc/services/dataops/PLAN.md` to live `neon` state.
- **Files Touched / Created:**
  - `infra/ansible/group_vars/all/main.yml`, `infra/config/oci-secrets.json`
  - `SPRINT.md`, `plan_v1_033_cloud_db_migration.md`, `docs/PROGRESS.md`
  - `docs/architecture/overview.md`, `docs/authentication/vault.md`, `docs/database/README.md`, `docs/database/neon-migration-runbook.md`, `docs/deployment/README.md`, `infra/README.md`
  - `services/wikime-db/docs/ARCHITECTURE.md`, `services/wikime-db/docs/ROADMAP.md`
  - `docs/history/GIT_V1_033_phase3.md`
  - External (outside WikiMe git): `/home/opc/services/dataops/PLAN.md`
- **Verification:**
  - Host `--check-only` verified `6` mandatory secrets & `1` derived `POSTGRES_URL`; live `deploy.sh` probes passed on `127.0.0.1:{8080,8100,3001}/healthz`, workers, and `https://wikime.dev/`
  - `validate-oci-secrets-map.py` (`6` active secrets OK), `test_oci_naming.py` (`8/8` OK), `test_fetch_oci_secrets.py` (`19/19` OK), `test_pull_deploy.sh` (`6/6` OK), `test_deploy_oci_vault.sh` (`9/9` OK), `bootstrap.yml --syntax-check` OK, `0` broken links
