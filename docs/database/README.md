# WikiMe Database Architecture Hub

This document is the platform-level index for WikiMe's datastore topology, migration lifecycle, and database credential hygiene. Service-level design details, SQL DDL, and retrieval schemas live in [`services/wikime-db/docs/`](../../services/wikime-db/docs/ARCHITECTURE.md).

---

## 1. Datastore Topology & Production Status

| Datastore | Role | Current Status | Runtime / Deployment Target |
| --- | --- | --- | --- |
| **PostgreSQL 16** (`postgres:16-alpine`) | Canonical system of record: tenants (`organizations`, `workspaces`), users, credentials, stateful refresh sessions, OAuth identities/states, `email_outbox`, `items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (weighted `simple`+`english` FTS), `knowledge_jobs` (`FOR UPDATE SKIP LOCKED`), `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`, and tamper-evident `audit_logs` | **Active in production** | Rootless Podman Quadlet `wikime-postgres.service` (`wikime-postgres` on `wikime-net`), persistent volume `wikime_postgres_data` |
| **Qdrant** (`qdrant/qdrant`) | Derived 2,048-dim Cosine HNSW vector store (`wikime_memories_v1_2048` using `nvidia/nemotron-3.5-embed-1b`) with deterministic UUIDv5 point IDs and strict tenant/version payload filtering | **Active v1 target (`V1_026`–`V1_032`)** | Rootless Podman Quadlet `wikime-qdrant.service` (`wikime-qdrant` on `wikime-net`), persistent volume `wikime_qdrant_data`, authenticated via `QDRANT_API_KEY` |
| **Redis Stack** (`Redis Stack 7.4`) | Optional future semantic query cache / rate-limit store | **Deferred for later evaluation** | Not required or deployed in v1; job queues use PostgreSQL `knowledge_jobs` and auth sessions use PostgreSQL `refresh_sessions` |

> **Architectural Rule:** `wikime-db` provides the installable shared Python DAL (`wikime_db`) imported directly by `wikime-backend`, `wikime-knowledge-worker`, and `wikime-ai`. It does **not** expose an HTTP CRUD server. In production, the `wikime-db-migrate` image runs strictly as one-shot lifecycle jobs (`migrate` and `seed-owner`) that exit `0` on completion.

---

## 2. Forward-Only PostgreSQL Migrations (`0001`–`0004`)

Schema changes are forward-only SQL files in `services/wikime-db/migrations/`, applied transactionally by `wikime-db-migrate` (`services/wikime-db/main.py`) under PostgreSQL advisory lock `849201736` and tracked by SHA-256 checksum in `schema_migrations`:

1. `0001_initial_auth_schema.sql` — Initial organizations, workspaces, users, credentials, and refresh-session auth schema.
2. `0002_signup_oauth_and_outbox.sql` — Staged OTP signup challenges, OAuth identities/states, auth exchange codes, and `email_outbox`.
3. `0003_outbox_worker_lease_and_delivery.sql` — Outbox worker lease tracking and provider delivery reconciliation columns.
4. `0004_knowledge_ingestion_and_recall.sql` — Extends `items` (`workspace_id`, `source_kind`, `lifecycle_status`, `current_version_id`, `normalized_content_hash`, `deleted_at`) and `audit_logs`; creates `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (with generated weighted `simple` + `english` `tsvector`), `knowledge_jobs` (`FOR UPDATE SKIP LOCKED` + lease/heartbeat), `conflicts`, `conversations`, `conversation_messages`, and `api_idempotency_keys`.

Because migrations are forward-only and backward-compatible, application rollbacks redeploy previous container digests without running down-migrations.

---

## 3. Database Credential & Secret Hygiene Rules

1. **Per-Datastore Least-Privilege Credentials:** Each datastore uses dedicated credentials and database roles; never reuse global or unrelated API keys across datastores or environments.
2. **Zero Raw DB URLs or Passwords in Git:** Never commit real `POSTGRES_URL` strings, database passwords, `QDRANT_API_KEY`, or Argon2id hashes to git, container images, or unencrypted environment files. When OCI Vault is enabled (`OCI_VAULT_ENABLED=true`), `/opt/wikime/env/prod.env` remains secret-free on disk.
3. **Runtime `POSTGRES_URL` Construction (`derived`):** In production, `/opt/wikime/bin/fetch-oci-secrets.py` reads `infra/config/oci-secrets.json` and retrieves secrets from OCI Vault (`alpha-vault-01`) via Instance Principal. Its `derived.POSTGRES_URL` rule (`type: "postgres_url"`) constructs `postgresql://<POSTGRES_USER>:<url_encoded_password>@<POSTGRES_HOST>:5432/<POSTGRES_DB>` (default host `wikime-postgres`) in memory and writes scoped `0600` env files in RAM-backed `$XDG_RUNTIME_DIR` or `/dev/shm`:
   - `migrate`, `backend`, `worker`, `knowledge-worker`, and `ai` receive derived `POSTGRES_URL` (plus target-scoped secrets such as `QDRANT_API_KEY`, `AI_INTERNAL_TOKEN`, and `NVIDIA_API_KEY`).
   - `postgres` (`wikime-postgres.service` Quadlet via `--target postgres`) receives only `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`.
   - `qdrant` (`wikime-qdrant.service` Quadlet via `--target qdrant`) receives only `QDRANT_API_KEY` (mapped to Qdrant's service API key env).
   - `web` receives only non-secret `web_allowed_keys`.
4. **Coordinated Password Rotation & Volume Preservation:** Never destroy `wikime_postgres_data`, `wikime_qdrant_data`, or `wikime_uploads_data`. Because changing `POSTGRES_PASSWORD` alone does not update an initialized PostgreSQL role, rotation must update the live PostgreSQL role password in coordination with the new OCI Vault secret version and keep the prior OCI secret version readable until rollout verification succeeds.

---

## 4. Reference Specifications & Runbooks

- [`services/wikime-db/docs/ARCHITECTURE.md`](../../services/wikime-db/docs/ARCHITECTURE.md) — Shared `wikime_db` package boundaries, advisory locks, 2,048-dim Qdrant store, and datastore responsibilities
- [`services/wikime-db/docs/SCHEMAS_AND_DDL.md`](../../services/wikime-db/docs/SCHEMAS_AND_DDL.md) — Authoritative PostgreSQL DDL (`0001`–`0004`), FTS indexes, and Qdrant `wikime_memories_v1_2048` payload schemas
- [`services/wikime-db/docs/ROADMAP.md`](../../services/wikime-db/docs/ROADMAP.md) — `wikime-db` implementation roadmap & verification criteria
- [`docs/authentication/vault.md`](../authentication/vault.md) — OCI Vault architecture, active-keys-only rules, and secret scoping
- [`docs/authentication/runbooks/rotate-secret.md`](../authentication/runbooks/rotate-secret.md) — Secret and database credential rotation runbook
