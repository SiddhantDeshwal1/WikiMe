# WikiMe Database Layer Architecture

## Approved evidence and index-build architecture — target

The [canonical design](../../../docs/architecture/text-knowledge-design.md) adds immutable source revisions/blocks, verified assertions with evidence spans, typed relationships and explicit supersession, and processing-version manifests. Qdrant summaries route to child retrieval; original evidence remains in PostgreSQL. Validate index builds before atomically switching the PostgreSQL active pointer; enforce tenant, version, deletion, and build checks on every lookup. **In `V1_044` Phases 2–6, migration `0007_v2_source_evidence_and_builds.sql`, `wikime_db.contracts`, `wikime_db.hashing`, `KnowledgeEvidenceRepository` (source revisions, short advisory-locked `atomic_activate_version_and_build`, shared-source retention & source-wide deletion propagation), `AssertionConflictRepository`, `IngestRepository`, and `wikime_db.vector_store` (`make_v2_build_point_id`, `BuildAwareVectorIndex`) are implemented behind `KNOWLEDGE_ACCURACY_V2_ENABLED=false`.** The sections below describe the baseline and shared storage architecture.

This document defines the architectural principles, data access patterns, storage models, concurrency controls, and engine-level security mechanisms implemented by `wikime-db` (`wikime_db` package).

---

## 1. Architectural Boundaries & System Role

`wikime-db` is an installable shared Python library (`wikime_db` via `pyproject.toml`) plus a one-shot migration runner (`wikime-db-migrate`) providing unified access to **PostgreSQL** (`16.16` local -> `18` on Neon `alpha-home-01-wikime-postgres` / `flat-brook-78326106`, canonical state, weighted FTS, job queue, and audit ledger) and **Qdrant** (2,048-dim Cosine HNSW vector index `wikime_memories_v1_2048`).

```text
+---------------------------------------------------------------------------------------------------+
|                                     IN-PROCESS ARCHITECTURE                                       |
+---------------------------------------------------------------------------------------------------+
|  [wikime-backend] (FastAPI)    [wikime-knowledge-worker] (PG Jobs)    [wikime-ai] (RAG Engine)    |
|         |                                  |                                   |                  |
|         +----------------------------------+-----------------------------------+                  |
|                                            | imports                                              |
|                                            v                                                      |
|  +---------------------------------------------------------------------------------------------+  |
|  |                                 wikime_db (Shared Library)                                  |  |
|  |  ├── protocols: VectorIndex, JobStore (Dependency Inversion / ISP)                          |  |
|  |  ├── postgres/: asyncpg pool, Repository DAOs, FTS search, FOR UPDATE SKIP LOCKED jobs,     |  |
|  |  │              pg_advisory_xact_lock workspace serializer, SHA-256 chained audit logs      |  |
|  |  └── vector/:   QdrantStore HTTP adapter (2,048-dim schema guard, UUIDv5 point IDs,         |  |
|  |                 tenant/version payload filters)                                             |  |
|  +---------------------------------------------------------------------------------------------+  |
|                 | (asyncpg TCP / TLS :5432)                   | (HTTPS / TLS + QDRANT_API_KEY)    |
|                 v                                             v                                   |
|  [PostgreSQL (16.16 Local -> 18 Neon)]                  [Qdrant Cloud (ap-northeast-2)]            |
|  - Canonical Relational State & Auth                   - 2,048-dim Cosine HNSW Vector Store       |
|  - Weighted simple+english FTS (memory_chunks)         - Collection: wikime_memories_v1_2048      |
|  - Durable Job Queue (knowledge_jobs)                  - Strict Pre-Filtered Tenant/Version ACLs  |
|  - Cryptographic Audit Ledger (audit_logs)                                                        |
+---------------------------------------------------------------------------------------------------+
```

### Strict Non-Negotiable Boundaries

1. **No Standalone HTTP / REST API Server (`Shared Library + One-Shot Migration Runner`)**:
   - `wikime-db` does **NOT** run an independent Uvicorn, Gunicorn, or HTTP CRUD microservice.
   - `wikime-backend`, `wikime-knowledge-worker`, and `wikime-ai` import `wikime_db` directly as an installed Python package.
   - In containerized deployments, `wikime-db-migrate` runs strictly as a one-shot initialization & migration runner (`migrate` and `seed-owner`) that executes forward-only SQL migrations (`0001`–`0004`), provisions Qdrant collection `wikime_memories_v1_2048` and payload indexes, and exits cleanly (`exit 0`).
2. **Zero LLM Inference or Tool Execution**:
   - `wikime_db` never makes calls to NVIDIA NIM or any external LLM provider.
   - Vector embeddings (2,048 floats from `nvidia/nemotron-3.5-embed-1b`) and structured summaries are computed upstream by `wikime-ai` and passed into `wikime_db` repositories/`QdrantStore`.
3. **No Gateway Routing or Business Protocol Logic**:
   - Authentication token validation (JWT decoding) and API route dispatching belong strictly to `wikime-backend`. `wikime_db` receives already-authenticated context claims (`org_id`, `workspace_id`, `user_id`, `roles`).
4. **Deferred & Disposable Store Governance**:
   - **Redis Stack (`idx:semantic_cache`, `ebrain:cache:dep:*`, sliding chat cache)** and HyDE vectors are **deferred for later evaluation** and are not required in v1. If Redis is ever introduced later, it must run strictly as a single **disposable, non-canonical per-application in-memory instance** (never durable `--appendonly yes` or `vault:pii:*` vault; durable jobs live in PostgreSQL/Neon `knowledge_jobs`, and encrypted reversible PII mappings must live in canonical Neon PostgreSQL or future MongoDB Atlas).
   - **MongoDB Atlas** is deferred and inactive until an owning feature starts, governed by [`docs/database/atlas-contract.md`](../../../docs/database/atlas-contract.md).

---

## 2. 2,048-Dim Summary + Chunk Vector Storage & Hybrid FTS Model

### 2.1 Embedding & Chunking Design

WikiMe v1 embeds documents and chunks using **`nvidia/nemotron-3.5-embed-1b`** (`2048` dimensions, Cosine distance) stored in Qdrant collection **`wikime_memories_v1_2048`**:

1. **Summary Vector (`vector_role: "summary"`)**:
   - Embeds the approved memory title + summary (`input_type: "passage"`).
   - Used for upload overlap detection (`<0.80`, `0.80..0.90`, `>=0.90`), pre-publish recheck, and summary-level semantic recall.
2. **Chunk Vectors (`vector_role: "chunk"`)**:
   - Embeds deterministic 400-token chunks with 50-token overlap (`memory_chunks`) computed during analysis/indexing.
   - Deterministic Qdrant point IDs generated via **UUIDv5** (`uuid5(NAMESPACE, f"{item_id}:{item_version_id}:{vector_role}:{chunk_index}")`) guarantee retry-safe idempotent upserts.
   - Carries lightweight tenant/version payload metadata (`org_id`, `workspace_id`, `user_id`, `item_id`, `item_version_id`, `chunk_id`, `chunk_index`, `vector_role`, `status: "INDEXED"`). Full passage text and authoritative ownership/active-version state live in PostgreSQL (`memory_chunks` + `items`).
3. **Weighted PostgreSQL Full-Text Search (`memory_chunks.tsv`)**:
   - Stored generated `TSVECTOR` combining `'simple'` (weight `A`/`B` for exact identifiers, code symbols, filenames, and proper nouns) and `'english'` (stemmed recall for natural-language phrasing).
   - Paired with Qdrant dense search (`limit=20` each) and fused via **Reciprocal Rank Fusion (RRF)** before NVIDIA reranking (`nvidia/nemotron-3.5-rerank-1b`).

*(Note: Synthetic HyDE vectors are deferred for later evaluation and are not generated in v1.)*

### 2.2 Authoritative PostgreSQL Verification & Crash-Safe Sync

- **PostgreSQL as Single Source of Truth**: Qdrant is a **derived vector index**. During recall, candidate chunk IDs from Qdrant and PG FTS are verified against PostgreSQL (`items.lifecycle_status = 'INDEXED'`, `items.deleted_at IS NULL`, `item_versions.id = items.current_version_id`, matching `workspace_id` and `user_id`) so deleted, superseded, or unconfirmed memories can never leak into answers. For v2 knowledge retrieval (`KnowledgeEvidenceRepository`), `search_active_chunks_fts` (dual `tsv_simple` + `tsv_english` strict & relaxed OR), `search_exact_identifiers` (`exact_identifier` preferred over `folded_identifier`), `search_child_chunks_for_versions`, `verify_v2_chunks`, `search_historical_assertions`, `fetch_neighbor_chunks`, `fetch_parent_blocks_for_chunks`, `fetch_chunk_assertions_and_conflicts`, `list_scoped_items_or_assertions_page`, lock-free `recheck_evidence_revisions`, `get_evidence_inspection`, and Phase 12 legacy backfill / safe rollback (`list_legacy_items_for_backfill`, `create_backfill_source_revision`, `get_backfill_checkpoint`, `save_backfill_checkpoint`, `rollback_build_safely`) enforce active-build, current-version, non-deleted source/item, and tenant scoping directly in PostgreSQL. Add-ons A1/A2 (`0008`, `0009`) add canonical editable `knowledge_item_tags` + idempotent `knowledge_vector_sync_jobs` (`KnowledgeTagSyncRepository`), live `workspace_members` enforcement inside `_V2_ACTIVE_CHUNK_WHERE`, optional `required_tags` PG re-verification, and `EmbeddingFingerprint` columns/guards on `knowledge_index_builds`. Migration `0010` adds `email_webhook_inbox` and `email_outbox` webhook ordering/audit columns.
- **Startup Schema Guard**: `QdrantStore` verifies that `wikime_memories_v1_2048` exists with `size == 2048` and `distance == Cosine`, failing fast on any dimension mismatch.

---

## 3. Multi-Tenant Isolation, Keyed Causal Ordering & Lease Recovery

### 3.1 Hard Pre-Filtering in Qdrant HNSW

All vector queries enforce strict payload filters directly inside Qdrant HNSW before scoring:

```json
{
  "filter": {
    "must": [
      { "key": "workspace_id", "match": { "value": "f47ac10b-58cc-4372-a567-0e02b2c3d479" } },
      { "key": "user_id", "match": { "value": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3" } },
      { "key": "status", "match": { "value": "INDEXED" } }
    ]
  }
}
```

### 3.2 Keyed Causal Ordering (`pg_advisory_xact_lock`)

To prevent concurrent confirmation/publication races within the same tenant while never blocking other users or workspaces:
- Both `POST /api/v1/ingest/{ingest_id}/confirm` and the `PUBLISH_MEMORY` job in `wikime-knowledge-worker` acquire:
  ```sql
  SELECT pg_advisory_xact_lock(hashtextextended($1 || ':' || $2, 0));
  ```
  keyed on `(workspace_id, user_id)`.
- Under this lock, the system verifies `review_revision` concurrency, checks newly indexed memories since `analyzed_at`, swaps `items.current_version_id` atomically, and cleans up superseded Qdrant vectors.

### 3.3 Durable PostgreSQL Job Queue (`knowledge_jobs`)

- `wikime-knowledge-worker` claims queued jobs atomically via `FOR UPDATE SKIP LOCKED` with explicit `claim_owner`, `claimed_at`, `lease_expires_at`, and periodic `heartbeat_at`.
- Expired leases from crashed workers are automatically reclaimed up to `max_attempts`, and exhausted jobs transition to `dead_letter`.
- Supported `job_type` values: `PROCESS_UPLOAD`, `PUBLISH_MEMORY`, `REBUILD_VECTORS`, `CLEANUP_EXPIRED_DRAFTS`.

---

## 4. Connection Pooling & Resource Lifecycle Design

### 4.1 PostgreSQL Connection Pooling (`asyncpg`)

- **Driver**: `asyncpg` utilizing PostgreSQL's native binary protocol with TLS `sslmode=verify-full` support for Neon.
- **Scale-to-Zero Connection Pools (`create_pool`)**: `wikime_db.pool.create_pool` defaults to `min_size=0`, `max_size=10`, `max_inactive_connection_lifetime=60.0`s, `command_timeout=60.0`s so idle services release PostgreSQL connections cleanly between real requests or jobs and allow Neon compute suspension.
- **Event-Driven Workers (`wikime-outbox-worker` & `wikime-knowledge-worker`)**: Both background workers configure `min_size=0`, `max_inactive_connection_lifetime=60s`, listen on disposable Redis wake channels (`wikime:wake:outbox`, `wikime:wake:knowledge`), schedule local in-memory timers for known retries/leases, and run a single daily recovery scan at `03:00 UTC` with zero idle database polling.

### 4.2 Qdrant HTTP Client (`QdrantStore`)

- **Transport**: Qdrant HTTP/HTTPS REST API (local `:6333`, or Qdrant Cloud `ap-northeast-2` TLS endpoint `https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`, authenticated with `QDRANT_API_KEY` header `api-key` from OCI Vault `alpha-home-01-wikime-qdrant-01` in production) with pooled async HTTP connections, deterministic UUIDv5 point IDs, and bounded retries on transient connection errors.

---

## 5. Polyglot Persistence, Crash Safety & Deployment Strategy

### 5.1 Single Source of Truth & Derived Stores
- **PostgreSQL (Live System of Record — Neon `alpha-home-01-wikime-postgres` / `flat-brook-78326106` PG 18.7; `wikime-postgres` 16.16 on 14-day hold until `2026-12-25`)**: Owns `organizations`, `workspaces`, `users`, `workspace_members`, `items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks`, `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`, and `audit_logs`. Production runs on **Neon PostgreSQL 18.7** in `aws-ap-southeast-1` (`wikime` database, cut over from PG 16.16 on `2026-12-11` via PG 18 `pg_dump`/`pg_restore`, direct TLS `sslmode=verify-full`, least-privilege roles `wikime_app`, `wikime_migrate`, `wikime_backup`). Any future encrypted (`AES-256-GCM`) reversible PII token mappings must likewise live in canonical Neon PostgreSQL or future MongoDB Atlas ([`docs/database/atlas-contract.md`](../../../docs/database/atlas-contract.md)).
- **Qdrant (Derived Vector Index — Qdrant Cloud `ap-northeast-2`)**: Stores 2,048-dim `summary` and `chunk` Cosine HNSW embeddings in `wikime_memories_v1_2048` (`https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`, `QDRANT_PROVIDER=cloud`, `QDRANT_ENABLED=true`, `QDRANT_API_KEY` mapped via OCI Vault `alpha-home-01-wikime-qdrant-01` to `migrate`, `backend`, `ai`, and `knowledge_worker`; no local `wikime-qdrant` container). Free single-node Qdrant Cloud tier over TLS + API key remains gated on DataOps snapshot/restore verification before holding any non-rebuildable production state; all vectors remain strictly derived and deterministically rebuildable from PostgreSQL via `REBUILD_VECTORS`.
- **Private Upload Volume (`wikime_uploads_data`)**: Stores raw validated upload binaries for `PROCESS_UPLOAD` extraction and authenticated `/api/v1/memories/{item_id}/sources/{source_id}` downloads, cleaned up on discard/expiration (`CLEANUP_EXPIRED_DRAFTS` after 7 days) or memory deletion.
- **Deferred Disposable Local Redis**: Not deployed in v1; if ever enabled for semantic/session caching, it carries zero durability guarantees (no `--appendonly yes` / RDB reliance) and is excluded from backups.

### 5.2 Container Isolation, Safe Rollouts & Off-Host DR (`DataOps + Pulse`)
- `wikime-postgres` (`wikime-postgres.service`, `wikime_postgres_data`, PostgreSQL 16.16) was stopped and disabled after `V1_033` Phase 3 cutover to Neon PostgreSQL 18.7 (`2026-12-11`) and is held untouched for 14 days (until `2026-12-25`) per [`docs/database/neon-migration-runbook.md`](../../../docs/database/neon-migration-runbook.md). Production Qdrant (`V1_045`) targets **Qdrant Cloud** (`ap-northeast-2`, `QDRANT_PROVIDER=cloud`, `QDRANT_ENABLED=true`, `alpha-home-01-wikime-qdrant-01`, no local `wikime-qdrant` container), while `V1_047` enables v1 AI/RAG (`AI_ENABLED=true`, `KNOWLEDGE_RAG_ENABLED=true`) with `NVIDIA_API_KEY` (`alpha-home-01-wikime-nvidia-api-key`) and `AI_INTERNAL_TOKEN` (`alpha-home-01-wikime-ai-internal-token`); `KNOWLEDGE_ACCURACY_V2_ENABLED=false` remains off pending `V1_044` release acceptance.
- **Migrations `0012`–`0013` (V1_053 three-layer ingestion model):**
  - `0012_knowledge_sections_and_parity.sql`: adds `line_start`/`line_end`/`metadata` to `knowledge_blocks`, creates `knowledge_sections` (exact char/line provenance, `heading_path`, `sibling_headings`, structural honesty JSON, dual `simple` + `english` heading `tsvector`s), and adds build parity counters (`expected_section_count`, `expected_chunk_count`, `expected_unit_count`, `expected_identifier_count`).
  - `0013_ingestion_three_layer_model.sql`: adds `ingest_batches` (independent multi-source batch membership and `rejected_files_json`), extends `ingest_drafts` (`batch_id`, 5-state `source_state`, `enrichment_status`, `needs_review_reasons`, `suggested_tags`), `upload_sources`, and `knowledge_source_revisions` (extraction completeness/partial-source honesty), creates Layer 2 `knowledge_units` (attribution, `subject_scope`, `epistemic_status`, 4-way temporal separation, `publication_state`, dual `tsvector`s), and creates Layer 3 `knowledge_section_summaries` (enforcing `is_retrieval_aid = TRUE` via `chk_kss_retrieval_aid_only`).
- **V1_053 repositories & parity verification:**
  - `KnowledgeSectionsRepository` (`wikime_db/repositories/sections_and_units.py`): manages canonical sections, linkage, and **4-count `verify_build_parity_pg`** (verifying `sections`, `chunks`, `units`, and `identifiers` against `knowledge_index_builds` expected counts plus section-chunk and span/line invariants).
  - `KnowledgeUnitsRepository` (`wikime_db/repositories/sections_and_units.py`): manages Layer 2 source-linked units, review state transitions, and supersession chains.
  - `QdrantStore.verify_build_vector_parity` (`wikime_db/vector_store.py`): verifies Qdrant point count, point presence, tenant/build payload, status, and section linkage prior to build promotion/activation.
- Migrations (`0001`–`0013`) are strictly forward-only (`ADD COLUMN IF NOT EXISTS`, additive tables/indexes), compatible with both PostgreSQL 16.16 and Neon PostgreSQL 18 as well as least-privilege Neon roles (`wikime_migrate` DDL owner, `wikime_app` DML runtime, `wikime_backup` read-only export), so application rollbacks require zero down-migrations.
- **Off-Host Disaster Recovery (`DataOps + Pulse`)**: Independent DataOps backups on `alpha-home-01` run 24h client-side encrypted exports of registered cloud databases (`wikime_backup` on Neon PG 18 over direct TLS `sslmode=verify-full` using matching PG 18 `pg_dump`/`pg_restore` client tools) to OCI Object Storage `alpha-database-backups` (5 retained generations) and prove isolated clean restores before Pulse marks a target protected. Pulse consumes only DataOps's local read-only status contract with zero credentials or backup/restore authority.
- **Local Testing Rule**: Never clone raw production databases onto developer laptops; use `docker compose up -d` and deterministic test fixtures.

## V1_055 Internal Module Boundaries

`wikime_db/repositories/evidence.py` (323 lines) is a backward-compatible facade over cohesive collaborators under `wikime_db/repositories/_evidence/`:
- `errors.py`: `BUILD_STATE_TRANSITIONS` and evidence/build exceptions.
- `sql.py`: shared SQL fragments, active-chunk gates, query builders, and row mappers.
- `sources.py` (`SourceRevisionsRepository`), `assertions.py` (`AssertionsEvidenceRepository`), `builds.py` (`IndexBuildsRepository`), `activation.py` (`BuildActivationRepository`), `retention.py` (`SourceRetentionRepository`), `retrieval.py` (`EvidenceRetrievalRepository`), `verification.py` (`EvidenceVerificationRepository`), and `backfill.py` (`LegacyBackfillRepository`).
- Shared `in_tx(db)` helper lives in `wikime_db/repositories/_base.py` (re-exported as `_in_tx` on `evidence.py`).
- No schema migrations, public export changes, or locking changes were introduced.
