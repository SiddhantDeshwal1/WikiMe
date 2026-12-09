---
name: manage-database
description: >-
  Use this skill whenever the user works on PostgreSQL, Qdrant, Redis, schema
  migrations, wikime-db-migrate, seed-owner, or database credential rotation.
  Routes to docs/database/README.md, services/wikime-db/docs/, and Vault rotation runbooks.
---

# Database & Migration Operations

## Canonical Documentation
Read the relevant database and Vault references before making schema, migration, or credential changes:
- Operational database guide: [`docs/database/README.md`](../../../docs/database/README.md)
- Service architecture & schemas:
  - [`services/wikime-db/docs/ARCHITECTURE.md`](../../../services/wikime-db/docs/ARCHITECTURE.md)
  - [`services/wikime-db/docs/SCHEMAS_AND_DDL.md`](../../../services/wikime-db/docs/SCHEMAS_AND_DDL.md)
  - [`services/wikime-db/docs/LOGIN_DB_REQUIREMENTS.md`](../../../services/wikime-db/docs/LOGIN_DB_REQUIREMENTS.md)
  - [`services/wikime-db/docs/ROADMAP.md`](../../../services/wikime-db/docs/ROADMAP.md)
- OCI Vault & secret rotation:
  - [`docs/authentication/vault.md`](../../../docs/authentication/vault.md)
  - [`docs/authentication/runbooks/rotate-secret.md`](../../../docs/authentication/runbooks/rotate-secret.md)

## Key Guardrails
1. **Library + One-Shot Migration Runner:** `wikime-db` is imported in-process by `wikime-backend` and `wikime-ai`, and runs in production solely as the one-shot `wikime-db-migrate` job (`migrate` and idempotent `seed-owner` during deployment).
2. **Preserve `wikime_postgres_data`:** Production PostgreSQL runs on `alpha-home-01` as `wikime-postgres` (`postgres:16-alpine`, Podman Quadlet `wikime-postgres.service`) on `wikime-net` backed by volume `wikime_postgres_data`. Never remove or wipe `wikime_postgres_data`.
3. **Database Password Rotation (`POSTGRES_PASSWORD`):**
   - Production `POSTGRES_PASSWORD` is stored in `alpha-vault-01` as `alpha-home-01-wikime-postgres-password`.
   - Updating `POSTGRES_PASSWORD` in Vault alone does not alter an already-initialized PostgreSQL role; follow [`docs/authentication/runbooks/rotate-secret.md`](../../../docs/authentication/runbooks/rotate-secret.md) and [`infra/README.md`](../../../infra/README.md) for verified backup, coordinated role password update, and keeping the previous OCI version readable for rollback.
   - Keep `wikime_postgres_restart_requested: "false"` in `infra/ansible/group_vars/all/main.yml` except during an intentional controlled restart.
4. **Never Log Credentials:** Never print `POSTGRES_PASSWORD` or derived `POSTGRES_URL` values in logs, diffs, or command output.
