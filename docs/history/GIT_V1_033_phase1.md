# Post-Implementation Summary: [V1_033] Phase 0 & Phase 1 — Neon PG 18 Provider Independence

- **Task ID & Title:** `[V1_033] Cloud Database Migration (Neon PostgreSQL) & Store Governance` (Phases 0 & 1)
- **Changes Summary:**
  - Registered `V1_033` in `docs/PROGRESS.md`, `SPRINT.md`, and `plan_v1_033_cloud_db_migration.md` (aligning `/home/opc/services/dataops/PLAN.md` externally).
  - Implemented `POSTGRES_PROVIDER=local|neon` in `infra/scripts/fetch-oci-secrets.py`, `scripts/authentication/validate-oci-secrets-map.py`, `infra/scripts/deploy.sh`, `infra/scripts/pull-deploy.sh`, and Ansible (`main.yml`, `bootstrap.yml`, `prod.env.j2`, `wikime-auto-deploy.service.j2`) while keeping production active on `"local"` and `infra/config/oci-secrets.json` active-only.
  - Added TLS (`ca-certificates`, `normalize_postgres_url`, `resolve_asyncpg_ssl` for `asyncpg==0.32.0` `sslmode=verify-full` and `channel_binding` stripping) and least-privilege `wikime_app` role grants (`ALTER DEFAULT PRIVILEGES`) in `services/wikime-db/main.py`, `services/wikime-db/wikime_db/pool.py`, `services/wikime-backend/app/db.py`, and Dockerfiles (`wikime-db`, `wikime-backend`, `wikime-ai`).
  - Added Neon scale-to-zero pool settings (`min_size=0`, `max_inactive_connection_lifetime=60s`) and adaptive idle polling backoff (`360s` max on Neon) in `wikime-outbox-worker` and `wikime-knowledge-worker`.
  - Created `docs/database/neon-migration-runbook.md` (PG 16.16 -> PG 18 `pgcopydb --follow` + fallback) and `docs/database/atlas-contract.md`, and updated architecture, Vault, deploy, infra, service docs, and Redis durability notes.
- **Verification:**
  - `validate-oci-secrets-map.py`, `test_oci_naming.py` (8/8), `test_fetch_oci_secrets.py` (19/19), `test_pull_deploy.sh` (6/6), `test_deploy_oci_vault.sh` (9/9), `ansible-playbook --syntax-check`, `ruff check`, `test_neon_tls_and_roles.py` (25 passed, 1 skipped), `test_db_tls.py --noconftest` (9 passed, 1 skipped).
