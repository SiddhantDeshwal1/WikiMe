# WikiMe Database Architecture Hub

This document is the platform-level index for WikiMe's datastore topology, cloud migration lifecycle, and database credential hygiene. Service-level design details, SQL DDL, and retrieval schemas live in [`services/wikime-db/docs/`](../../services/wikime-db/docs/ARCHITECTURE.md).

---

## 1. Datastore Topology & Live vs. Target Status

> **Current Production State (`V1_033` Pre-Cutover):** `wikime-postgres` (local rootless Podman Quadlet on `alpha-home-01`) **remains the live production database until Phase 3 cutover completes**. Target production PostgreSQL is **Neon** (`alpha-home-01-wikime-postgres`, `flat-brook-78326106`, `aws-ap-southeast-1`), controlled via `POSTGRES_PROVIDER=local|neon`.

| Datastore | Role | Current Status | Runtime / Target Details |
| --- | --- | --- | --- |
| **PostgreSQL 16.16 (Local)** | Current live canonical system of record: tenants (`organizations`, `workspaces`), users, credentials, stateful refresh sessions, OAuth identities/states, `email_outbox`, `items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (weighted `simple`+`english` FTS), `knowledge_jobs` (`FOR UPDATE SKIP LOCKED`), `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`, and tamper-evident `audit_logs` | **Active in production (until Phase 3 cutover)** | Rootless Podman Quadlet `wikime-postgres.service` (`postgres:16-alpine` / PostgreSQL 16.16, `wikime-postgres` on `wikime-net`), persistent volume `wikime_postgres_data`, `MemoryMax=512M` (`POSTGRES_PROVIDER=local`) |
| **Neon PostgreSQL 18 (Target)** | Target cloud canonical system of record (including durable `knowledge_jobs`, `email_outbox`, and future encrypted PII vault if hosted in Postgres) | **Target architecture (`V1_033` Phases 1–3)** | Project `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, branch `main`, endpoint `ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`, `aws-ap-southeast-1`), **PostgreSQL 18** (migrated from local PostgreSQL 16.16 via pinned ARM64 PG 18 `pg_dump`/`pg_restore`), DB `wikime`, direct TLS (`sslmode=verify-full`), least-privilege roles `wikime_migrate`, `wikime_app`, `wikime_backup` (`POSTGRES_PROVIDER=neon`); 1 GB storage / 5 GB/mo egress / 100 CU-hours/mo free-tier ceiling; `wikime-outbox-worker` + `wikime-knowledge-worker` use `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff (`360s` max on Neon) for Neon Free auto-suspend |
| **Qdrant** (`qdrant/qdrant` / Cloud) | Derived 2,048-dim Cosine HNSW vector store (`wikime_memories_v1_2048` using `nvidia/nemotron-3.5-embed-1b`) with deterministic UUIDv5 point IDs and strict tenant/version payload filtering | **Active local v1 (`V1_026`–`V1_032`); Qdrant Cloud gated** | Currently configured as local Quadlet `wikime-qdrant.service` (`wikime-qdrant` on `wikime-net`, `wikime_qdrant_data`, `QDRANT_API_KEY`); target cloud vector store is **Qdrant Cloud** (free single-node tier, TLS + API key), gated on DataOps snapshot/restore verification—until then, all vectors remain strictly derived & rebuildable (`REBUILD_VECTORS`) |
| **Redis Stack** (`Redis Stack 7.4`) | Optional future **disposable, non-canonical per-application in-memory store** for RediSearch semantic query cache (`idx:semantic_cache`), reverse-dependency invalidation (`ebrain:cache:dep:*`), or best-effort worker wake-up coordination | **Deferred in v1 (exempt from cloud hosting)** | Not required or deployed in v1; job queues use PostgreSQL `knowledge_jobs` and auth sessions use PostgreSQL `refresh_sessions`. If evaluated later, local Redis is never canonical for durable queues or reversible PII vault mappings |
| **MongoDB Atlas** | Deferred document store (optional future store for unstructured documents or encrypted PII vault) | **Deferred (inactive)** | Governed by [`docs/database/atlas-contract.md`](./atlas-contract.md); zero credentials or Vault mappings until an owning feature starts |

> **Architectural Rule:** `wikime-db` provides the installable shared Python DAL (`wikime_db`) imported directly by `wikime-backend`, `wikime-knowledge-worker`, and `wikime-ai`. It does **not** expose an HTTP CRUD server. In production, the `wikime-db-migrate` image runs strictly as one-shot lifecycle jobs (`migrate` and `seed-owner`) that exit `0` on completion.

---

## 2. Forward-Only PostgreSQL Migrations (`0001`–`0004`)

Schema changes are forward-only SQL files in `services/wikime-db/migrations/`, applied transactionally by `wikime-db-migrate` (`services/wikime-db/main.py`) under PostgreSQL advisory lock `849201736` and tracked by SHA-256 checksum in `schema_migrations`:

1. `0001_initial_auth_schema.sql` — Initial organizations, workspaces, users, credentials, and refresh-session auth schema (`pgcrypto` extension required).
2. `0002_signup_oauth_and_outbox.sql` — Staged OTP signup challenges, OAuth identities/states, auth exchange codes, and `email_outbox`.
3. `0003_outbox_worker_lease_and_delivery.sql` — Outbox worker lease tracking and provider delivery reconciliation columns.
4. `0004_knowledge_ingestion_and_recall.sql` — Extends `items` (`workspace_id`, `source_kind`, `lifecycle_status`, `current_version_id`, `normalized_content_hash`, `deleted_at`) and `audit_logs`; creates `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (with generated weighted `simple` + `english` `tsvector`), `knowledge_jobs` (`FOR UPDATE SKIP LOCKED` + lease/heartbeat), `conflicts`, `conversations`, `conversation_messages`, and `api_idempotency_keys`.

Because migrations are forward-only and backward-compatible, application rollbacks redeploy previous container digests without running down-migrations. In the target Neon topology, `wikime-db-migrate` runs as `wikime_migrate` (with `ALTER DEFAULT PRIVILEGES` granting DML to `wikime_app` and read-only `SELECT` to `wikime_backup`).

---

## 3. Provider Switching (`POSTGRES_PROVIDER=local|neon`) & Secret Hygiene

1. **Per-Datastore Least-Privilege Credentials:** Each datastore and role uses dedicated credentials (`wikime_app` for runtime `backend`/`worker`/`knowledge_worker`/`ai`, `wikime_migrate` for one-shot DDL/seed jobs, `wikime_backup` for DataOps read-only exports, and `QDRANT_API_KEY` for Qdrant); never reuse global or unrelated API keys across datastores or environments.
2. **Zero Raw DB URLs or Passwords in Git:** Never commit real `POSTGRES_URL` strings, database passwords, `QDRANT_API_KEY`, or Argon2id hashes to git, container images, or unencrypted environment files. When OCI Vault is enabled (`OCI_VAULT_ENABLED=true`), `/opt/wikime/env/prod.env` remains secret-free on disk.
3. **Runtime `POSTGRES_URL` Construction (`POSTGRES_PROVIDER=local|neon`):**
   - **`local` (Current Live Production):** `/opt/wikime/bin/fetch-oci-secrets.py` reads `infra/config/oci-secrets.json` and retrieves secrets from OCI Vault (`alpha-vault-01`) via Instance Principal. Its `derived.POSTGRES_URL` rule (`type: "postgres_url"`) constructs `postgresql://<POSTGRES_USER>:<url_encoded_password>@<POSTGRES_HOST>:5432/<POSTGRES_DB>` (default host `wikime-postgres`) in memory and writes scoped `0600` env files in RAM-backed `$XDG_RUNTIME_DIR` or `/dev/shm`:
     - `migrate`, `backend`, `worker`, `knowledge_worker`, and `ai` receive derived `POSTGRES_URL` (plus target-scoped secrets such as `QDRANT_API_KEY`, `AI_INTERNAL_TOKEN`, and `NVIDIA_API_KEY`).
     - `postgres` (`wikime-postgres.service` Quadlet via `--target postgres`) receives only `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`.
     - `qdrant` (`wikime-qdrant.service` Quadlet via `--target qdrant`) receives only `QDRANT_API_KEY` (mapped to Qdrant's service API key env).
     - `web` receives only non-secret `web_allowed_keys`.
   - **`neon` (Activated at Phase 3 Cutover):** `infra/config/oci-secrets.json` keeps `local` PostgreSQL mappings active-only until Phase 3 cutover. At cutover, `POSTGRES_PROVIDER=neon` switches host/TLS settings (`POSTGRES_HOST` = Neon `alpha-home-01-wikime-postgres` / `flat-brook-78326106` PG 18 direct endpoint `ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`, `POSTGRES_SSLMODE=verify-full`, `POSTGRES_USER=wikime_app`, `POSTGRES_MIGRATE_USER=wikime_migrate`) and maps `alpha-home-01-wikime-neon-app-password` (`backend`, `worker`, `knowledge_worker`, `ai`) and `alpha-home-01-wikime-neon-migrate-password` (`migrate`), skipping the local `postgres` container target while preserving `QDRANT_API_KEY`, `AI_INTERNAL_TOKEN`, and `NVIDIA_API_KEY`. Background workers (`wikime-outbox-worker` and `wikime-knowledge-worker`) use `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff (`360s` max on Neon) so Neon Free compute auto-suspends cleanly during idle periods.
4. **Coordinated Password Rotation & Volume Preservation:** Never destroy `wikime_postgres_data`, `wikime_qdrant_data`, or `wikime_uploads_data` prematurely. While on `local`, changing `POSTGRES_PASSWORD` alone does not update an initialized PostgreSQL role, so rotation must update the live PostgreSQL role password in coordination with the new OCI Vault secret version and keep the prior OCI secret version readable until rollout verification succeeds. Post-cutover to Neon, hold `wikime_postgres_data` untouched for **14 days** per [`neon-migration-runbook.md`](./neon-migration-runbook.md).

---

## 4. Qdrant Cloud Gate & DataOps + Pulse Read-Only Boundary

- **Qdrant Cloud Free-Tier & Release Gate:** While `wikime-qdrant` (`wikime_memories_v1_2048`) runs locally in `V1_032`, target cloud vector hosting is **Qdrant Cloud** (free single-node tier with TLS + API key, subject to free-tier RAM/disk limits and no multi-AZ HA). Production cloud vector cutover requires passing DataOps snapshot/restore verification (client-side encrypted exports + isolated clean restore drill) before Qdrant Cloud can hold any non-rebuildable production state.
- **DataOps Independent Backups (`alpha-home-01`):** DataOps runs as an independent one-shot worker + 24-hour systemd timer on `alpha-home-01`, connecting to Neon (`alpha-home-01-wikime-postgres`, `flat-brook-78326106`, PostgreSQL 18) via read-only `wikime_backup` (`alpha-home-01-wikime-neon-backup-password` in `alpha-vault-01`) over direct TLS (`sslmode=verify-full`) using matching PG 18 `pg_dump`/`pg_restore` client tools, writing client-side encrypted generations (`5` retained) to OCI Object Storage bucket `alpha-database-backups`.
- **Pulse Read-Only Boundary:** Pulse renders backup and restore health solely from DataOps's local read-only status contract. Pulse never holds database credentials, OCI Vault access, encryption keys, or backup/restore/delete authority.

---

## 5. Reference Specifications & Runbooks

- [`docs/database/neon-migration-runbook.md`](./neon-migration-runbook.md) — End-to-end Neon PostgreSQL 16.16 -> 18 migration runbook (`pgcopydb --follow`, RAM `PGPASSFILE`, fallback PG 18 `pg_dump`/`pg_restore`, Phase 3 cutover, rollback boundary, 14-day hold)
- [`docs/database/atlas-contract.md`](./atlas-contract.md) — Deferred MongoDB Atlas integration & DataOps restore contract
- [`services/wikime-db/docs/ARCHITECTURE.md`](../../services/wikime-db/docs/ARCHITECTURE.md) — Shared `wikime_db` package boundaries, advisory locks, 2,048-dim Qdrant store, and datastore responsibilities
- [`services/wikime-db/docs/SCHEMAS_AND_DDL.md`](../../services/wikime-db/docs/SCHEMAS_AND_DDL.md) — Authoritative PostgreSQL DDL (`0001`–`0004`), FTS indexes, and Qdrant `wikime_memories_v1_2048` payload schemas
- [`services/wikime-db/docs/ROADMAP.md`](../../services/wikime-db/docs/ROADMAP.md) — `wikime-db` implementation roadmap & verification criteria
- [`docs/authentication/vault.md`](../authentication/vault.md) — OCI Vault architecture, active-keys-only rules, and secret scoping
- [`docs/authentication/runbooks/rotate-secret.md`](../authentication/runbooks/rotate-secret.md) — Secret and database credential rotation runbook
