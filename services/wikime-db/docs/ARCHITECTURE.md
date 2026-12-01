# WikiMe Database Layer Architecture

This document defines the architectural principles, data access patterns, storage models, and engine-level security mechanisms implemented by `wikime-db`.

---

## 1. Architectural Boundaries & System Role

`wikime-db` is an internal, high-throughput data access library designed to provide unified access to PostgreSQL (relational metadata & audit ledger), Qdrant (HNSW vector store), and Redis (queues & semantic cache).

```
+---------------------------------------------------------------------------------------------------+
|                                     IN-PROCESS ARCHITECTURE                                       |
+---------------------------------------------------------------------------------------------------+
|  [wikime-backend] (FastAPI Gateway)           [wikime-ai] (RAG & Reasoning Engine)               |
|         |                                             |                                           |
|         | imports                                     | imports                                   |
|         v                                             v                                           |
|  +---------------------------------------------------------------------------------------------+  |
|  |                                  wikime-db (Shared Library)                                 |  |
|  |  ├── postgres/ (asyncpg pool, DDL models, SHA-256 chained audit repository)                 |  |
|  |  ├── vector/   (Qdrant gRPC adapter, Parent-Child store, Tenant ACL filter builders)       |  |
|  |  └── redis/    (Redis connection pool, RediSearch idx:semantic_cache, reverse dependency)   |  |
|  +---------------------------------------------------------------------------------------------+  |
|         | (asyncpg TCP)              | (gRPC / HTTP/2)             | (RESP3 TCP)                  |
|         v                            v                             v                              |
|  [PostgreSQL 16]              [Qdrant v1.12]               [Redis Stack 7.4]                      |
|  - Relational Metadata        - Parent-Child Vector Store  - RediSearch Semantic Cache            |
|  - Cryptographic Audit Ledger - Pre-Filter HNSW Search     - Message Queues & Vault               |
+---------------------------------------------------------------------------------------------------+
```

### Strict Non-Negotiable Boundaries

1. **No Standalone HTTP / REST API Server (`Shared Library + One-Shot Migration Runner`)**:
   - `wikime-db` does **NOT** run an independent Uvicorn, Gunicorn, or HTTP CRUD microservice.
   - Running an HTTP CRUD microservice would inject a **20–40ms latency penalty** into every conversational turn and write path. Upstream services (`wikime-backend` and `wikime-ai`) import `wikime-db` directly as a Python module.
   - In containerized deployments, the `wikime-db` container acts solely as a **one-shot initialization & migration runner** (`wikime-db-migrate`) that executes idempotent DDL/Alembic migrations, creates Qdrant collections/indexes, provisions RediSearch indexes, and exits cleanly (`exit 0`) without serving runtime traffic.
2. **Zero LLM Inference or Tool Execution**:
   - `wikime-db` never makes calls to OpenAI, LiteLLM, Groq, Anthropic, or local SLMs.
   - Vector embeddings and summary generation are computed upstream by `wikime-ai` and passed into `wikime-db` as raw vector arrays (`list[float]`) and structured payloads.
3. **No Gateway Routing or Business Protocol Logic**:
   - Authentication token validation (JWT decoding) and API route dispatching belong strictly to `wikime-backend`. `wikime-db` receives already-authenticated context claims (`org_id`, `workspace_id`, `user_id`, `roles`).

---

## 2. Parent-Child (Small-to-Big) Multi-Vector Storage Schema

### 2.1 The Vector Dilution Problem

Traditional RAG systems generate a single embedding vector for an entire document or transcript. In practice, embedding a 4,000-word article into a single 1536-dimensional vector flattens granular details, causing severe **vector dilution** where specific technical nuances and facts cannot trigger cosine matches during semantic search.

Conversely, chunking a document into tiny fragments (e.g., 200 tokens) creates high semantic specificity for vector matching, but retrieving only that tiny fragment robs the synthesizing LLM of the surrounding conversational context, structure, and intent.

### 2.2 The Parent-Child Resolution

WikiMe resolves this trade-off using the **Parent-Child (Small-to-Big) Retrieval Model**:

```
                                  [Document Ingestion]
                                           |
                                           v
                        +-------------------------------------+
                        |          AI Structurer              |
                        +-------------------------------------+
                                           |
            +------------------------------+------------------------------+
            | (1x Summary Vector)          | (Nx Chunk Vectors)           | (3-5x HyDE Vectors)
            v                              v                              v
+-----------------------+      +-----------------------+      +-----------------------+
|  vector_role: summary |      |  vector_role: chunk   |      |  vector_role: hyde    |
|  Payload: FULL PARENT |      |  Payload: lightweight |      |  Payload: lightweight |
|  JSON (title, summary,|      |  (chunk_index, text,  |      |  (question,           |
|  entities, context)   |      |  item_id)             |      |  item_id)             |
+-----------------------+      +-----------------------+      +-----------------------+
            |                              |                              |
            +------------------------------+------------------------------+
                                           |
                                           v
                       Stored in Qdrant with identical:
                       item_id, canonical_url, user_id, org_id, workspace_id
```

### 2.3 Vector Roles & Representation

1. **Summary Vector (`vector_role: "summary"`)**:
   - Embeds the comprehensive semantic summary of the item.
   - Carries the complete, authoritative **Parent JSON payload**: `title`, `summary`, `key_entities`, `primary_topic`, `raw_context` (markdown or full transcript), `hyde_questions`, and `metadata`.
2. **Chunk Child Vectors (`vector_role: "chunk"`)**:
   - Embeds overlapping 300–500 token windows of the raw text/transcript.
   - Carries minimal metadata: `item_id`, `chunk_index`, `chunk_text`, `canonical_url`, and `status`.
   - Optimized for precise technical, keyword, and factual cosine matching.
3. **HyDE Child Vectors (`vector_role: "hyde"`)**:
   - Embeds 3–5 hypothetical questions synthesized during ingestion (Hypothetical Document Embeddings).
   - Carries: `item_id`, `question`, `canonical_url`, and `status`.
   - Aligns conversational user queries with indexed knowledge.

### 2.4 Deduplication & Retrieval Mechanics

During similarity search, queries execute against all child vectors within the tenant's namespace:

1. **Similarity Probe**: Qdrant returns top-$K$ candidate vectors (matches may span chunks, HyDE questions, or summaries).
2. **Grouping & Deduplication by `item_id`**: Hits are grouped by their common `item_id`. Multiple chunk hits from the same document collapse into a single candidate with the highest similarity score.
3. **Parent Payload Resolution**:
   - Because the Parent summary vector shares the exact same `item_id`, the system retrieves the full Parent JSON payload either directly from the summary match or via a primary-key payload lookup in Qdrant.
   - **Zero Relational Latency**: Upstream LLMs receive the full contextual document without performing a secondary relational SQL query.

---

## 3. Multi-Tenant Isolation & Engine-Level ACL Filtering

WikiMe supports collaborative enterprise organizations through a 4-tier hierarchical tenancy model:

$$\text{Organization} \longrightarrow \text{Workspace} \longrightarrow \text{Collection} \longrightarrow \text{Memory Item (Parent-Child)}$$

### 3.1 Hard Pre-Filtering in Qdrant HNSW

To guarantee zero cross-tenant vector leakage and prevent unauthorized memory exposure, all vector operations enforce strict metadata filtering directly inside the Qdrant HNSW search index.

Qdrant executes filters **before** exploring graph links, ensuring that vectors belonging to other tenants are never traversed or scored.

### 3.2 Query Filter Construction

Every similarity search query built by `wikime-db` combines hard `must` boundaries with contextual `should` access controls:

```json
{
  "filter": {
    "must": [
      { "key": "org_id", "match": { "value": "org_a1b2c3d4" } },
      { "key": "workspace_id", "match": { "value": "ws_f47ac10b" } },
      { "key": "status", "match": { "value": "INDEXED" } }
    ],
    "should": [
      { "key": "access_level", "match": { "value": "PUBLIC" } },
      { "key": "owner_id", "match": { "value": "usr_98a7f6c2" } },
      { "key": "allowed_users", "match": { "value": "usr_98a7f6c2" } }
    ]
  }
}
```

- **`must` clause (Hard Boundaries)**: Ensures strict isolation to the caller's organization, active workspace, and verified indexed status (`status = "INDEXED"`). Records flagged as `SCRAPE_FAILED` or `PENDING_CONFLICT_RESOLUTION` are excluded from standard recall.
- **`should` clause (RBAC & Privacy)**: Permits recall if the item is public to the workspace, owned by the querying user, or explicitly granted via `allowed_users`.

---

## 4. Redis RediSearch Semantic Query Cache (`idx:semantic_cache`)

### 4.1 Index Architecture & Cosine Distance

To eliminate redundant LLM token costs and achieve sub-15ms response times for repeated questions, `wikime-db` manages an in-memory vector index hosted on Redis Stack using RediSearch:

- **Index Name**: `idx:semantic_cache`
- **Key Prefix**: `ebrain:cache:{user_id}:entry:{cache_id}`
- **Vector Metric**: Cosine Distance ($D = 1 - \cos(\theta)$), 1536 dimensions (`FLOAT32`).
- **Hit Decision Threshold**: $D \le 0.05$ ($\text{Cosine Similarity} \ge 0.95$).

When a query embedding matches an existing entry with $D \le 0.05$, the pre-computed synthesized answer, verified sources, and citations are returned immediately in **< 15ms** at **$0 token cost**.

### 4.2 $O(1)$ Reverse Dependency Invalidation Graph

A critical challenge in semantic caching is stale data. If a user deletes or modifies a saved memory, any cached query that relied on that memory must be invalidated immediately.

`wikime-db` implements an $O(1)$ reverse dependency tracking graph:

```
[Memory Item: item_88fbc12a]
           |
           v
Redis Set Key: "ebrain:cache:dep:usr_98a7f6c2:item_88fbc12a"
           |
           +---> "ebrain:cache:usr_98a7f6c2:entry:c_01"
           +---> "ebrain:cache:usr_98a7f6c2:entry:c_02"
```

1. **Cache Insertion**: Whenever a conversational synthesis response is cached, each `item_id` in the verified source list is recorded in Redis:
   ```redis
   SADD ebrain:cache:dep:{user_id}:{item_id} "ebrain:cache:{user_id}:entry:{cache_id}"
   ```
2. **Memory Mutation / Deletion (Flow C & Flow E)**: When a memory is deleted or overwritten:
   ```python
   async def invalidate_memory_dependencies(user_id: str, item_id: str):
       dep_key = f"ebrain:cache:dep:{user_id}:{item_id}"
       dependent_cache_keys = await redis.smembers(dep_key)
       if dependent_cache_keys:
           await redis.delete(*dependent_cache_keys)
       await redis.delete(dep_key)
   ```
   This purges all stale answers in **< 2ms**, maintaining strict cache coherence.

---

## 5. Connection Pooling & Resource Lifecycle Design

### 5.1 PostgreSQL Connection Pooling (`asyncpg`)

- **Driver**: `asyncpg` utilizing PostgreSQL's native binary protocol.
- **Pool Sizing**:
  - `min_size`: 5 connections (pre-warmed for immediate query readiness).
  - `max_size`: 20 connections per process instance.
- **Statement Caching**: Automatic statement preparation caching (`statement_cache_size=100`) to minimize query plan re-evaluations.
- **Health Checks & Keep-Alives**: `command_timeout=10.0` seconds, with connection validation queries (`SELECT 1`) executed periodically to prune zombie sockets.

### 5.2 Qdrant gRPC Multiplexing

- **Transport**: Binary gRPC over HTTP/2.
- **Channel Multiplexing**: A single persistent gRPC channel handles concurrent vector searches and batch upserts via asynchronous HTTP/2 streams.
- **Keep-Alive Configuration**:
  - `grpc.keepalive_time_ms = 30000` (30s)
  - `grpc.keepalive_timeout_ms = 10000` (10s)
  - `grpc.http2.max_pings_without_data = 0`

### 5.3 Redis Connection Pooling (`redis.asyncio`)

- **Protocol**: RESP3 over TCP.
- **Pool Management**: `redis.asyncio.ConnectionPool` managing up to 50 active socket connections.
- **Socket Options**: `socket_keepalive=True`, `socket_connect_timeout=2.0`, `socket_timeout=5.0`.
- **Automatic Reconnection**: Exponential backoff retry logic for transient network disconnects.

---

## 6. Polyglot Persistence, Crash Safety & Deployment Strategy

### 6.1 Single Source of Truth & Derived Stores
- **PostgreSQL 16 (System of Record)**: Owns canonical transactional state—`organizations`, `workspaces`, `users`, `workspace_members`, `items`, `conflicts`, and `audit_logs`.
- **Qdrant (Derived Vector Index)**: Stores Parent-Child embeddings (`summary`, `chunk`, `hyde`). If Qdrant data is ever dropped or corrupted, vectors can be deterministically re-indexed from PostgreSQL/raw content.
- **Redis Stack (Ephemeral State, Queues & Cache)**: Stores ingestion queues, sliding chat windows, revoked JWT JTIs, reversible PII vault tokens, and RediSearch semantic cache entries.
- **No Distributed 2PC**: State transitions commit in PostgreSQL first alongside an async queue/outbox event, then propagate asynchronously to Qdrant and Redis cache invalidation (`ebrain:cache:dep:*`).

### 6.2 Container Isolation & Crash / OOM Resilience
- **One Isolated Container per Engine**: `postgres`, `redis`, and `qdrant` run in separate containers with dedicated named volumes (`postgres_data`, `redis_data`, `qdrant_data`), memory caps (`mem_limit`), and log rotation (`max-size`) so an application RAM/disk spike in `wikime-ai` or `wikime-backend` cannot trigger an OOM kill against the database engines.
- **Crash Persistence**:
  - **PostgreSQL**: WAL (`fsync`) guarantees committed transactions survive host reboots.
  - **Qdrant**: Segment WAL replays uncommitted flushes on container restart.
  - **Redis**: Must run with AOF persistence (`--appendonly yes`, `appendfsync everysec`) so queued ingestion jobs and PII vault tokens survive unexpected restarts.
- **Off-Host Disaster Recovery**: Single-VPS volumes do not protect against host disk loss or accidental `DELETE`/`DROP` statements. Production deployments require automated daily snapshots (`pg_dump`, Qdrant snapshot API, Redis RDB) pushed to off-VPS object storage (e.g., Oracle Object Storage / S3) and, at higher SLAs, migration of PostgreSQL to a managed multi-AZ cluster.

### 6.3 Decoupled CI/CD & Safe Local Development
- **Infra vs. App Compose Split**: Stateful engines (`postgres`, `redis`, `qdrant`) are managed in `docker-compose.infra.yml` on an external `wikime-net` network with localhost-only bindings (`127.0.0.1`), while stateless app containers (`wikime-web`, `wikime-backend`, `wikime-ai`, `wikime-db-migrate`) deploy via `docker-compose.app.yml`. Code pushes rebuild/restart app containers without ever touching or recreating DB containers/volumes.
- **Forward-Only Expand-and-Contract Migrations**: Schema updates add nullable columns or new tables first before removing deprecated fields, preventing downtime during rolling deploys.
- **Local Testing Rule**: Never clone raw production databases onto developer laptops. Spin up local containers via root `docker-compose.yml`, apply migrations, and load deterministic dev seed fixtures (or anonymized staging snapshots when reproducing production bugs).
