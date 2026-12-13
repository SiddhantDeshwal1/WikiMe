# WikiMe Database Layer Roadmap & Implementation Checklists

## Approved text accuracy roadmap (implementation pending)

The [canonical design](../../../docs/architecture/text-knowledge-design.md) and [prompt catalog](../../../docs/architecture/text-knowledge-prompts.md) supersede older target assumptions. Implement sequentially: baseline evaluation and correctness repairs; source provenance/verified assertions/correction and merge semantics; contextual hybrid retrieval and query planning; evidence sufficiency and pre-display verification; separate-generation backfill and gated rollout. No new runtime task is completed by this documentation update.

Historical service milestones below must be read against the [master task registry](../../../docs/PROGRESS.md). V1_026–V1_032 are recorded complete there; older unchecked service checklists are historical detail, not evidence that the approved accuracy redesign has shipped. Future runtime work must be registered before execution.

This roadmap defines the implementation phases, actionable task checklists, and verification criteria for `wikime-db` (`wikime_db` package + forward-only migrations `0001`–`0004`), aligned with `V1_026`–`V1_032`.

---

## 1. Completed Auth & Foundation Migrations (`0001`–`0003`)

- [x] `0001_initial_auth_schema.sql` — Organizations, workspaces, users, `user_credentials`, `refresh_sessions`, `workspace_members`, `items`, and tamper-evident `audit_logs`.
- [x] `0002_signup_oauth_and_outbox.sql` — `signup_challenges`, `oauth_identities`, `oauth_states`, `auth_exchange_codes`, `email_outbox`.
- [x] `0003_outbox_worker_lease_and_delivery.sql` — `email_outbox` worker lease columns and `idx_email_outbox_worker_due`.

---

## 2. Phase 2 (`V1_026`): Shared `wikime_db` Package & Knowledge Migration (`0004`)

### Overview & Scope
Establishes the installable `wikime_db` package (`pyproject.toml`), forward-only migration `0004_knowledge_ingestion_and_recall.sql`, the 2,048-dim Cosine Qdrant collection (`wikime_memories_v1_2048` for `nvidia/nemotron-3.5-embed-1b`), weighted `simple`+`english` PostgreSQL FTS on `memory_chunks`, lease-based PostgreSQL `knowledge_jobs`, and `pg_advisory_xact_lock` workspace serialization.

### Implementation Checklist
- [ ] **Migration `0004_knowledge_ingestion_and_recall.sql` & `schemas/schema.sql`**:
  - Extend `items` (`workspace_id`, `source_kind`, `lifecycle_status`, `current_version_id`, `normalized_content_hash`, `deleted_at`) and `audit_logs` cleanly via `ADD COLUMN IF NOT EXISTS`.
  - Create `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (generated weighted `simple` + `english` `TSVECTOR` + GIN index), `knowledge_jobs` (`FOR UPDATE SKIP LOCKED` + lease + heartbeat), `conflicts`, `conversations`, `conversation_messages`, and `api_idempotency_keys`.
  - Maintain forward-only SQL compatibility (`0001`–`0004`, `pgcrypto`, `memory_chunks` generated `tsvector` + GIN indexes) across local PostgreSQL 16.16 and live Neon **PostgreSQL 18.7** (`alpha-home-01-wikime-postgres` / `flat-brook-78326106`, cut over `2026-12-11`), with least-privilege Neon roles (`wikime_migrate` DDL owner, `wikime_app` runtime DML, `wikime_backup` read-only export; `wikime-postgres` held frozen until `2026-12-25`).
- [ ] **Installable `wikime_db` Package (`pyproject.toml`)**:
  - Define narrow `Protocol` interfaces (`VectorIndex`, `JobStore`) following Dependency Inversion & Interface Segregation.
  - Implement PostgreSQL Repository Pattern DAOs (`items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks`, `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`).
  - Implement `QdrantStore` supporting `wikime_memories_v1_2048` (`size=2048`, Cosine distance), startup dimension guard, deterministic UUIDv5 point IDs (`summary` + `chunk`), and strict `workspace_id`/`user_id`/`status=INDEXED` payload filters. *(Note: target Qdrant Cloud production cutover is subject to free single-node tier capacity limits and passing DataOps snapshot/restore verification; until then, local `wikime-qdrant` / derived vectors remain deterministically rebuildable via `REBUILD_VECTORS`.)*
  - Implement `pg_advisory_xact_lock(hashtextextended(workspace_id || ':' || user_id, 0))` helper for serialized workspace/user publication.
- [ ] **One-Shot Migrator & Qdrant Init (`wikime-db-migrate`)**:
  - Apply `0001`–`0004` idempotently, provision `wikime_memories_v1_2048` and payload indexes when Qdrant is configured, preserve existing users/seeded owner, and exit `0`.
- [ ] **Verification**:
  - Verify migration idempotency, existing user preservation, weighted `simple`+`english` FTS queries, `FOR UPDATE SKIP LOCKED` job claiming/lease recovery, deterministic UUIDv5 Qdrant upserts, and cross-tenant isolation.

---

## 3. Deferred for Later Evaluation & Store Governance

The following items from earlier drafts are **deferred** and out of scope for v1:
- Redis RediSearch semantic query cache (`idx:semantic_cache`) and `ebrain:cache:dep:*` invalidation (if evaluated later, runs strictly in a disposable, non-canonical per-application local Redis instance where restarts/cold-misses safely fall back to Qdrant/Neon).
- Synthetic HyDE (`vector_role: "hyde"`) vectors.
- Automated URL scraping (`canonical_url` URL-idempotency scraping stubs / `SCRAPE_FAILED`).
- MongoDB Atlas document storage (deferred and inactive until an owning feature starts; governed by [`docs/database/atlas-contract.md`](../../../docs/database/atlas-contract.md)).

> **Cloud Cutover & DataOps Gate (`V1_033`):** Production PostgreSQL migration from local PostgreSQL 16.16 to Neon **PostgreSQL 18** (`alpha-home-01-wikime-postgres`, `flat-brook-78326106`, `aws-ap-southeast-1`, `sslmode=verify-full`, matching PG 18 `pg_dump`/`pg_restore`; `wikime-outbox-worker` + `wikime-knowledge-worker` using `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff up to `360s` max on Neon for Free auto-suspend) and DataOps + Pulse encrypted backup/restore verification are governed by [`docs/database/neon-migration-runbook.md`](../../../docs/database/neon-migration-runbook.md).

---

## 4. Test Verification & Quality Gates

| Verification Suite | Target Component | Success Criteria |
| :--- | :--- | :--- |
| **Migration Idempotency** | `0001`–`0004` + `schema_migrations` | Repeated runs succeed with zero errors and preserve seeded users/workspaces. |
| **FTS Integration Tests** | `memory_chunks.tsv` | Weighted `simple` + `english` search ranks exact identifiers and stemmed keywords accurately within tenant scope. |
| **Job Lease & Locking** | `knowledge_jobs` + advisory lock | `FOR UPDATE SKIP LOCKED` avoids double-claims; stale leases reclaim; advisory lock serializes same-tenant writes. |
| **QdrantStore Guard & UUIDv5** | `wikime_db.vector.QdrantStore` | Rejects non-2,048 vector dimensions; repeated upserts produce identical deterministic UUIDv5 point IDs. |
| **Audit Ledger & Tenant Bleed** | `audit_logs` + tenant queries | SHA-256 chain validates; triggers block `UPDATE`/`DELETE`; queries from User B return zero items from Workspace A. |
