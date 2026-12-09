# WikiMe Database Architecture Hub

This document is the platform-level index for WikiMe's datastore topology, migration lifecycle, and database credential hygiene. Service-level design details, SQL DDL, and retrieval schemas live in [`services/wikime-db/docs/`](../../services/wikime-db/docs/ARCHITECTURE.md).

---

## 1. Datastore Topology & Production Status

| Datastore | Role | Current Status | Runtime / Deployment Target |
| --- | --- | --- | --- |
| **PostgreSQL 16** (`postgres:16-alpine`) | Canonical system of record: tenants (`organizations`, `workspaces`), users, credentials, stateful refresh sessions, OAuth identities/states, `email_outbox`, and tamper-evident `audit_logs` | **Active in production** | Rootless Podman Quadlet `wikime-postgres.service` (`wikime-postgres` on `wikime-net`), persistent volume `wikime_postgres_data` |
| **Redis Stack** (`Redis Stack 7.4`) | RediSearch semantic cache (`idx:semantic_cache`), reverse dependency invalidation keys (`ebrain:cache:dep:*`), and message queues | **Planned** (specified in `wikime-db` docs; local compose/dev service) | Target shared data-access layer (`PHASE_01`); authentication refresh sessions do **not** use Redis |
| **Qdrant** (`Qdrant v1.12`) | Parent-Child (`summary`, `chunk`, `hyde`) 1,536-dim vector store with tenant/ACL pre-filtered HNSW search | **Planned** (specified in `wikime-db` docs; local compose/dev service) | Target vector retrieval layer (`PHASE_01`) |

> **Architectural Rule:** `wikime-db` does not expose an HTTP CRUD server. In production, the `wikime-db-migrate` image runs strictly as one-shot lifecycle jobs (`migrate` and `seed-owner`) that exit `0` on completion.

---

## 2. Forward-Only PostgreSQL Migrations (`0001`–`0003`)

Schema changes are forward-only SQL files in `services/wikime-db/migrations/`, applied transactionally by `wikime-db-migrate` (`services/wikime-db/main.py`) under PostgreSQL advisory lock `849201736` and tracked by SHA-256 checksum in `schema_migrations`:

1. `0001_initial_auth_schema.sql` — Initial organizations, workspaces, users, credentials, and refresh-session auth schema.
2. `0002_signup_oauth_and_outbox.sql` — Staged OTP signup challenges, OAuth identities/states, auth exchange codes, and `email_outbox`.
3. `0003_outbox_worker_lease_and_delivery.sql` — Outbox worker lease tracking and provider delivery reconciliation columns.

Because migrations are forward-only and backward-compatible, application rollbacks redeploy previous container digests without running down-migrations.

---

## 3. Database Credential & Secret Hygiene Rules

1. **Per-Datastore Least-Privilege Credentials:** Each datastore uses dedicated credentials and database roles; never reuse global or unrelated API keys across datastores or environments.
2. **Zero Raw DB URLs or Passwords in Git:** Never commit real `POSTGRES_URL` strings, database passwords, or Argon2id hashes to git, container images, or unencrypted environment files. When OCI Vault is enabled (`OCI_VAULT_ENABLED=true`), `/opt/wikime/env/prod.env` remains secret-free on disk.
3. **Runtime `POSTGRES_URL` Construction (`derived`):** In production, `/opt/wikime/bin/fetch-oci-secrets.py` reads `infra/config/oci-secrets.json` and retrieves `POSTGRES_PASSWORD` from OCI Vault (`alpha-home-01-wikime-postgres-password`) via Instance Principal. Its `derived.POSTGRES_URL` rule (`type: "postgres_url"`) constructs `postgresql://<POSTGRES_USER>:<url_encoded_password>@<POSTGRES_HOST>:5432/<POSTGRES_DB>` (default host `wikime-postgres`) in memory and writes scoped `0600` env files in RAM-backed `$XDG_RUNTIME_DIR` or `/dev/shm`:
   - `migrate`, `backend`, `worker` receive derived `POSTGRES_URL` (plus target-scoped secrets).
   - `postgres` (`wikime-postgres.service` Quadlet via `--target postgres`) receives only `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`.
   - `web` receives only non-secret `web_allowed_keys`.
4. **Coordinated Password Rotation & Volume Preservation:** Never destroy `wikime_postgres_data`. Because changing `POSTGRES_PASSWORD` alone does not update an initialized PostgreSQL role, rotation must update the live PostgreSQL role password in coordination with the new OCI Vault secret version and keep the prior OCI secret version readable until rollout verification succeeds.

---

## 4. Reference Specifications & Runbooks

- [`services/wikime-db/docs/ARCHITECTURE.md`](../../services/wikime-db/docs/ARCHITECTURE.md) — In-process library boundaries, Parent-Child vector model, and datastore responsibilities
- [`services/wikime-db/docs/SCHEMAS_AND_DDL.md`](../../services/wikime-db/docs/SCHEMAS_AND_DDL.md) — Authoritative PostgreSQL DDL, Qdrant payloads, and RediSearch `idx:semantic_cache` schema
- [`services/wikime-db/docs/LOGIN_DB_REQUIREMENTS.md`](../../services/wikime-db/docs/LOGIN_DB_REQUIREMENTS.md) — Relational auth, session rotation, OTP signup, OAuth, and outbox persistence spec
- [`docs/authentication/vault.md`](../authentication/vault.md) — OCI Vault architecture, active-keys-only rules, and secret scoping
- [`docs/authentication/runbooks/rotate-secret.md`](../authentication/runbooks/rotate-secret.md) — Secret and database credential rotation runbook
