# WikiMe Database Layer Architecture

This document defines the architectural principles, data access patterns, storage models, concurrency controls, and engine-level security mechanisms implemented by `wikime-db` (`wikime_db` package).

---

## 1. Architectural Boundaries & System Role

`wikime-db` is an installable shared Python library (`wikime_db` via `pyproject.toml`) plus a one-shot migration runner (`wikime-db-migrate`) providing unified access to **PostgreSQL 16** (canonical state, weighted FTS, job queue, and audit ledger) and **Qdrant** (2,048-dim Cosine HNSW vector index `wikime_memories_v1_2048`).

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
|                 | (asyncpg TCP :5432)                         | (HTTP :6333 + QDRANT_API_KEY)     |
|                 v                                             v                                   |
|  [PostgreSQL 16]                                       [Qdrant]                                   |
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
4. **Deferred Stores**:
   - Redis (`idx:semantic_cache`, Redis job lists, sliding chat cache) and HyDE vectors are **deferred for later evaluation** and are not required in v1.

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

- **PostgreSQL as Single Source of Truth**: Qdrant is a **derived vector index**. During recall, candidate chunk IDs from Qdrant and PG FTS are verified against PostgreSQL (`items.lifecycle_status = 'INDEXED'`, `items.deleted_at IS NULL`, `item_versions.id = items.current_version_id`, matching `workspace_id` and `user_id`) so deleted, superseded, or unconfirmed memories can never leak into answers.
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

- **Driver**: `asyncpg` utilizing PostgreSQL's native binary protocol.
- **Pool Sizing**: `min_size=5`, `max_size=20` per process instance, `command_timeout=10.0`s, `statement_cache_size=100`.

### 4.2 Qdrant HTTP Client (`QdrantStore`)

- **Transport**: Qdrant HTTP REST API (`:6333`, authenticated with `QDRANT_API_KEY` header `api-key` in production) with pooled async HTTP connections, deterministic UUIDv5 point IDs, and bounded retries on transient connection errors.

---

## 5. Polyglot Persistence, Crash Safety & Deployment Strategy

### 5.1 Single Source of Truth & Derived Stores
- **PostgreSQL 16 (System of Record)**: Owns `organizations`, `workspaces`, `users`, `workspace_members`, `items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks`, `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`, and `audit_logs`.
- **Qdrant (Derived Vector Index)**: Stores 2,048-dim `summary` and `chunk` embeddings in `wikime_memories_v1_2048`. If Qdrant data is dropped or corrupted, vectors can be deterministically rebuilt from PostgreSQL via `REBUILD_VECTORS`.
- **Private Upload Volume (`wikime_uploads_data`)**: Stores raw validated upload binaries for `PROCESS_UPLOAD` extraction and authenticated `/api/v1/memories/{item_id}/sources/{source_id}` downloads, cleaned up on discard/expiration (`CLEANUP_EXPIRED_DRAFTS` after 7 days) or memory deletion.

### 5.2 Container Isolation & Safe Rollouts
- `wikime-postgres` (`wikime-postgres.service`, `wikime_postgres_data`) and `wikime-qdrant` (`wikime-qdrant.service`, `wikime_qdrant_data`) run as independent rootless Podman Quadlets on `wikime-net` with no published host ports.
- Migrations (`0001`–`0004`) are strictly forward-only (`ADD COLUMN IF NOT EXISTS`, additive tables/indexes) so application rollbacks require zero down-migrations.
- **Local Testing Rule**: Never clone raw production databases onto developer laptops; use `docker compose up -d` and deterministic test fixtures.
