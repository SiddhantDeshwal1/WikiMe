# WikiMe Database Architecture Hub

## Approved text knowledge storage target

The [text knowledge design](../architecture/text-knowledge-design.md) adds logical source revisions/blocks, source-backed assertions, relationships, and index-build manifests to the existing PostgreSQL model. Qdrant stays rebuildable. New builds become active only after validation; source corrections and deletions invalidate derived evidence. These are **planned forward-only migrations**, not changes to current schema or live deployment status. No migration number or new database service is reserved by this document.

This document is the platform-level index for WikiMe's datastore topology, cloud migration lifecycle, and database credential hygiene. Service-level design details, SQL DDL, and retrieval schemas live in [`services/wikime-db/docs/`](../../services/wikime-db/docs/ARCHITECTURE.md).

---

## 1. Datastore Topology & Live vs. Target Status

> **Current Production State (`V1_033` Phase 3 Cutover Complete):** **Neon PostgreSQL 18 (`alpha-home-01-wikime-postgres`, `flat-brook-78326106`, `aws-ap-southeast-1`) is the live production database (`POSTGRES_PROVIDER=neon`, cut over `2026-12-11T12:29:03Z`)**. Local `wikime-postgres.service` is stopped and disabled with `wikime_postgres_data` held frozen for 14 days (until `2026-12-25`).

> **`V1_056` Staged Target (Not Yet Cut Over):** Live production still runs on **Neon PG 18.7** + **Qdrant Cloud** (`wikime_memories_cf_bge_m3_1024`) + **Cloudflare Workers AI** (`@cf/baai/bge-m3` / `@cf/baai/bge-reranker-base`) + `wikime-neon-backup.timer`. The staged `V1_056` target moves PostgreSQL to local `postgres:18-alpine` (`wikime_postgres_v18_data`, mounted at `/var/lib/postgresql` per PG 18 `PGDATA` layout, `MemoryMax=768M`, durability flags, reusing `alpha-home-01-wikime-postgres-password` with single `wikime` role; frozen PG 16.16 `wikime_postgres_data` kept untouched) and Qdrant to new local `wikime-qdrant` (`v1.12.6`, `wikime_qdrant_v2_data`, internal `wikime-net` only, `QDRANT_API_KEY`, collection `wikime_memories_qwen3_8b_1024`), keeping Redis disposable. Cloud DB code stays in the repository (disconnected from prod, not deleted). Local off-host backups are deferred per user instruction (noting single-host disk risk). See [`docs/database/v1-056-local-cutover-runbook.md`](./v1-056-local-cutover-runbook.md).

| Datastore | Role | Current Status | Runtime / Target Details |
| --- | --- | --- | --- |
| **Neon PostgreSQL 18 (Live)** | Live canonical system of record: tenants (`organizations`, `workspaces`), users, credentials, stateful refresh sessions, OAuth identities/states, `email_outbox`, `items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (weighted `simple`+`english` FTS), `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`, and tamper-evident `audit_logs` | **Live in production (`V1_033` Phase 3)** | Project `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, branch `main`, endpoint `ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`, `aws-ap-southeast-1`), **PostgreSQL 18.7**, DB `wikime`, direct TLS (`sslmode=verify-full`), least-privilege roles `wikime_migrate`, `wikime_app`, `wikime_backup` (`POSTGRES_PROVIDER=neon`); 1 GB storage / 5 GB/mo egress / 100 CU-hours/mo free-tier ceiling; `wikime-outbox-worker` + `wikime-knowledge-worker` use `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff (`360s` max on Neon) |
| **PostgreSQL 16.16 (Local — Hold)** | Pre-cutover local volume preserved untouched for forensic/emergency recovery boundary | **Stopped & disabled (14-day hold until `2026-12-25`)** | Rootless Podman Quadlet `wikime-postgres.service` (`postgres:16-alpine`), volume `wikime_postgres_data` + `/opt/wikime/backups/cutover-frozen-20261211.dump`; never switch `POSTGRES_PROVIDER` back to `local` after Neon accepts live writes |
| **Qdrant Cloud** | Derived 1,024-dim Cosine HNSW vector store (`wikime_memories_cf_bge_m3_1024` using Cloudflare `@cf/baai/bge-m3`, `61` active points) with deterministic UUIDv5 point IDs and strict tenant/version payload filtering; prior `wikime_memories_v1_2048` (`2048`-dim) preserved for rollback | **Active on Qdrant Cloud (`V1_045`: `QDRANT_PROVIDER=cloud`, `QDRANT_ENABLED=true`; `V1_053` Cloudflare retrieval cutover `e65607c`)** | **Qdrant Cloud** (`ap-northeast-2`, endpoint `https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`, active collection `wikime_memories_cf_bge_m3_1024`, `EMBEDDING_DIMENSION=1024`, `EMBEDDING_PROVIDER=cloudflare`, `RERANK_PROVIDER=cloudflare`, Cosine HNSW, TLS + `QDRANT_API_KEY` from `alpha-home-01-wikime-qdrant-01` mapped to `migrate`, `backend`, `ai`, `knowledge_worker`; no local `wikime-qdrant` container); `AI_ENABLED=true`, `KNOWLEDGE_RAG_ENABLED=true`, `KNOWLEDGE_ACCURACY_V2_ENABLED=false`; all vectors remain strictly derived & rebuildable from PostgreSQL |
| **Redis (Local Cache)** (`wikime-redis`, `redis:7.4-alpine`) | Disposable, non-canonical read-through cache for `auth_context`, `identities`, `usage/tokens`, and `conversations`; PostgreSQL remains canonical for all durable state, `knowledge_jobs`, and `refresh_sessions` | **Active on `alpha-home-01` (disposable local cache)** | Rootless Podman container `wikime-redis` (`docker.io/library/redis:7.4-alpine`, `--save "" --appendonly no --maxmemory 128mb --maxmemory-policy allkeys-lru`, `--memory=192m`, `REDIS_URL=redis://wikime-redis:6379/0` injected into `wikime-backend` when `REDIS_ENABLED!=false`); **zero OCI Vault secrets** and never canonical for durable queues or reversible PII vault mappings |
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

1. **Per-Datastore Least-Privilege Credentials:** Each datastore and role uses dedicated credentials (`wikime_app` for runtime `backend`/`worker`/`knowledge_worker`/`ai`, `wikime_migrate` for one-shot DDL/seed jobs, `wikime_backup` for DataOps read-only exports, and `QDRANT_API_KEY` via `alpha-home-01-wikime-qdrant-01` for Qdrant Cloud); never reuse global or unrelated API keys across datastores or environments.
2. **Zero Raw DB URLs or Passwords in Git:** Never commit real `POSTGRES_URL` strings, database passwords, `QDRANT_API_KEY`, or Argon2id hashes to git, container images, or unencrypted environment files. When OCI Vault is enabled (`OCI_VAULT_ENABLED=true`), `/opt/wikime/env/prod.env` remains secret-free on disk.
3. **Runtime `POSTGRES_URL` Construction (`POSTGRES_PROVIDER=local|neon`):**
   - **`neon` (Live Production Since `2026-12-11` Cutover):** `/opt/wikime/bin/fetch-oci-secrets.py` reads `infra/config/oci-secrets.json` (active-only on `neon`) and retrieves secrets from `alpha-vault-01` via Instance Principal. `POSTGRES_PROVIDER=neon` sets `POSTGRES_HOST=ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`, `POSTGRES_SSLMODE=verify-full`, `POSTGRES_USER=wikime_app`, `POSTGRES_MIGRATE_USER=wikime_migrate`, and derives `POSTGRES_URL` in RAM from `alpha-home-01-wikime-neon-app-password` (`backend`, `worker`, `knowledge_worker`, `ai`) and `alpha-home-01-wikime-neon-migrate-password` (`migrate`), omitting `postgres.env`. Under `QDRANT_PROVIDER=cloud` (`QDRANT_ENABLED=true`), `QDRANT_API_KEY` (`alpha-home-01-wikime-qdrant-01`) is scoped to `migrate`, `backend`, `ai`, and `knowledge_worker` (omitting `qdrant.env`). `web.env` receives only `web_allowed_keys`.
   - **`local` (Legacy / Hold):** Retired from active production after Phase 3 cutover; never revert `POSTGRES_PROVIDER` to `local` after Neon accepts live writes.
4. **Coordinated Password Rotation & Volume Preservation:** Never destroy `wikime_postgres_data`, `wikime_qdrant_data`, or `wikime_uploads_data` prematurely. Hold `wikime_postgres_data` untouched for **14 days (until `2026-12-25`)** per [`neon-migration-runbook.md`](./neon-migration-runbook.md).

---

## 4. Qdrant Cloud Gate & DataOps + Pulse Read-Only Boundary

- **Qdrant Cloud Free-Tier & Release Gate:** In `V1_045`, `V1_047`, and `V1_053`, Qdrant runs on **Qdrant Cloud** (`ap-northeast-2`, endpoint `https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`, active collection `wikime_memories_cf_bge_m3_1024`, `EMBEDDING_DIMENSION=1024`, `@cf/baai/bge-m3`, Cosine HNSW, `QDRANT_PROVIDER=cloud`, `QDRANT_ENABLED=true`, no local `wikime-qdrant` container; rollback collection `wikime_memories_v1_2048` preserved) authenticated with `QDRANT_API_KEY` from `alpha-home-01-wikime-qdrant-01` (`AI_ENABLED=true`, `KNOWLEDGE_RAG_ENABLED=true`, `KNOWLEDGE_ACCURACY_V2_ENABLED=false`). Qdrant Cloud uses the free single-node tier (subject to free-tier RAM/disk limits and no multi-AZ HA); all vectors remain strictly derived and deterministically rebuildable from PostgreSQL (`REBUILD_VECTORS`), and passing DataOps snapshot/restore verification remains required before Qdrant Cloud can hold any non-rebuildable production state.
- **DataOps Independent Backups (`alpha-home-01`):** Tracked runner `infra/scripts/neon-backup-dataops.py` and Ansible-managed daily `03:30 UTC` timer `wikime-neon-backup.timer` (`wikime-neon-backup.service.j2` / `.timer.j2`) connect to Neon (`alpha-home-01-wikime-postgres`, `flat-brook-78326106`, PostgreSQL 18) via read-only `wikime_backup` (`alpha-home-01-wikime-neon-backup-password` in `alpha-vault-01`) over direct TLS (`sslmode=verify-full`) using matching PG 18 `pg_dump`/`pg_restore` in `postgres:18-alpine`. Ephemeral `pgpass` lives strictly on a verified `tmpfs` mount; `pg_dump` streams directly into public-key-only RSA-4096 `gpg --encrypt` (zero plaintext dump on disk; private key held strictly off-host). Uploads `.dump.gpg` + `.manifest.json` to private versioned OCI Object Storage bucket `alpha-database-backups` (`NoPublicAccess`, `versioning: Enabled`, 30-day lifecycle expiry on non-current versions), verifies downloaded bytes via SHA-256 before paginated pruning (`--retain 5`, minimum `1`).
- **Pulse Read-Only Boundary:** Pulse renders backup and restore health solely from DataOps's local read-only status contract. Pulse never holds database credentials, OCI Vault access, encryption keys, or backup/restore/delete authority.

---

## 5. Reference Specifications & Runbooks

- [`docs/database/v1-056-local-cutover-runbook.md`](./v1-056-local-cutover-runbook.md) — Staged `V1_056` cutover runbook from Neon + Qdrant Cloud + Cloudflare Workers AI to local PG 18 + local Qdrant + Modal `wikime-inference`
- [`docs/database/neon-migration-runbook.md`](./neon-migration-runbook.md) — End-to-end Neon PostgreSQL 16.16 -> 18 migration runbook (`pgcopydb --follow`, RAM `PGPASSFILE`, fallback PG 18 `pg_dump`/`pg_restore`, Phase 3 cutover, rollback boundary, 14-day hold)
- [`docs/database/atlas-contract.md`](./atlas-contract.md) — Deferred MongoDB Atlas integration & DataOps restore contract
- [`services/wikime-db/docs/ARCHITECTURE.md`](../../services/wikime-db/docs/ARCHITECTURE.md) — Shared `wikime_db` package boundaries, advisory locks, Qdrant store, and datastore responsibilities
- [`services/wikime-db/docs/SCHEMAS_AND_DDL.md`](../../services/wikime-db/docs/SCHEMAS_AND_DDL.md) — Authoritative PostgreSQL DDL (`0001`–`0011`), FTS indexes, and Qdrant payload schemas
- [`services/wikime-db/docs/ROADMAP.md`](../../services/wikime-db/docs/ROADMAP.md) — `wikime-db` implementation roadmap & verification criteria
- [`docs/authentication/vault.md`](../authentication/vault.md) — OCI Vault architecture, active-keys-only rules, and secret scoping
- [`docs/authentication/runbooks/rotate-secret.md`](../authentication/runbooks/rotate-secret.md) — Secret and database credential rotation runbook
