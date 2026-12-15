# WikiMe Database Layer (`wikime-db`)

## Approved text accuracy storage target (implementation pending)

The [canonical design](../../docs/architecture/text-knowledge-design.md) adds logical source revisions, evidence-linked assertions, source spans, correction/conflict lineage, and validated index generations through forward-only migrations (`0007_v2_source_evidence_and_builds.sql` added in `V1_044` Phase 2 alongside `0001`–`0006` baseline tables). PostgreSQL stays canonical and Qdrant stays derived. New vector builds activate only after validation, with rollback to the prior active build. The baseline schema summary below remains intact while `KNOWLEDGE_ACCURACY_V2_ENABLED=false`.

`wikime-db` provides WikiMe's datastore schemas, forward-only migrations (`0001`–`0004`), Qdrant collection initialization (`wikime_memories_v1_2048`), and the installable shared Python data-access package (`wikime_db`) across **PostgreSQL** (`16` local / `18` Neon) and **Qdrant** (local dev or **Qdrant Cloud** `ap-northeast-2`).

> **Architectural Role:** `wikime-db` serves a dual role:
> 1. **One-Shot Init / Migration Runner (`wikime-db-migrate` / `main.py`):** Probes PostgreSQL (and Qdrant when enabled), applies forward-only migrations (`0001`–`0004`) under advisory lock `849201736`, ensures the 2,048-dim Cosine HNSW Qdrant collection `wikime_memories_v1_2048` and payload indexes exist, runs idempotent owner seeding, and exits `0`.
> 2. **Installable Shared Python Package (`wikime_db`):** Installed via `pyproject.toml` into `wikime-backend`, `wikime-knowledge-worker`, and `wikime-ai` for `asyncpg` pools, Repository Pattern DAOs, `QdrantVectorStore` (2,048-dim schema guard + UUIDv5 deterministic point IDs, TLS `https://` Qdrant Cloud support), and per-workspace advisory-lock serialization. *(Redis semantic caching / queues are deferred for later evaluation; Redis read-through cache in `wikime-backend` is disposable.)*

> **Production Qdrant Cloud & Feature-Flag Status (`V1_045` + `V1_047`):** Production targets **Qdrant Cloud** (`ap-northeast-2`, `https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`, collection `wikime_memories_v1_2048`, `EMBEDDING_DIMENSION=2048`, `QDRANT_PROVIDER=cloud`, `QDRANT_ENABLED=true`, `QDRANT_API_KEY` mapped via OCI Vault `alpha-home-01-wikime-qdrant-01` to `migrate`, `backend`, `ai`, `knowledge_worker`; no local `wikime-qdrant` container). v1 AI/RAG flags are enabled (`AI_ENABLED=true`, `KNOWLEDGE_RAG_ENABLED=true`), while `KNOWLEDGE_ACCURACY_V2_ENABLED=false` remains off. All Qdrant vectors remain strictly **derived and deterministically rebuildable** from canonical PostgreSQL (`REBUILD_VECTORS`), and holding any non-rebuildable production state remains gated on DataOps snapshot/restore verification.

For complete architectural boundaries, schemas, and roadmap details, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/SCHEMAS_AND_DDL.md](docs/SCHEMAS_AND_DDL.md), and [docs/ROADMAP.md](docs/ROADMAP.md).

---

## Capabilities & Architecture

1. **Datastore Readiness Handshake**:
   - Performs asynchronous retry probes with exponential backoff against PostgreSQL and Qdrant before applying migrations or starting application services.
2. **Forward-Only PostgreSQL Migrations (`0001`–`0004`)**:
   - Tracks applied migrations by SHA-256 checksum in `schema_migrations` (`0001_initial_auth_schema.sql`, `0002_signup_oauth_and_outbox.sql`, `0003_outbox_worker_lease_and_delivery.sql`, `0004_knowledge_ingestion_and_recall.sql`).
3. **Qdrant 2,048-Dim Collection Provisioning**:
   - Provisions `wikime_memories_v1_2048` (`size: 2048`, `distance: Cosine`, `nvidia/nemotron-3.5-embed-1b`) and required payload indexes (`workspace_id`, `user_id`, `item_id`, `item_version_id`, `status`, `vector_role`), validating dimension compatibility on startup.
4. **Shared `wikime_db` Repository & Lock Layer**:
   - Provides narrow `Protocol` interfaces (`VectorIndex`, `JobStore`), `QdrantStore`, PostgreSQL repositories (`items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks`, `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`), and `pg_advisory_xact_lock` workspace serialization.

---

## Schema Overview (`0001`–`0004` + `schemas/schema.sql`)

| Table Name | Key Columns | Purpose |
| :--- | :--- | :--- |
| `organizations`, `workspaces` | `id UUID PK`, `org_id`, `name`, `slug` | Multi-tenant organization & workspace boundaries. |
| `users`, `user_credentials`, `refresh_sessions`, `signup_challenges`, `oauth_identities`, `oauth_states`, `auth_exchange_codes`, `email_outbox` | `id UUID PK`, `email`, `family_id`, `event_key` | Authentication, OTP signup, OAuth linking, and transactional welcome email outbox. |
| `items` | `id UUID PK`, `workspace_id`, `user_id`, `source_kind`, `lifecycle_status`, `current_version_id`, `normalized_content_hash` | Canonical saved memory registry (active version pointer + lifecycle state). |
| `item_versions` | `id UUID PK`, `item_id`, `version_number`, `title`, `summary`, `topics`, `entities`, `claims`, `extracted_text` | Immutable versioned memory snapshots. |
| `ingest_drafts` | `id UUID PK`, `status`, `review_revision`, `proposed_title`, `proposed_summary`, `warnings`, `failure_stage`, `expires_at` | Bounded review-before-index drafts (`QUEUED -> EXTRACTING -> ANALYZING -> AWAITING_REVIEW -> INDEXING -> INDEXED`). |
| `upload_sources` | `id UUID PK`, `ingest_id`, `detected_mime`, `byte_size`, `sha256_hash`, `storage_key`, `page_count`, `char_count` | Validated uploaded file metadata stored in private `wikime_uploads_data`. |
| `memory_chunks` | `id UUID PK`, `item_id`, `item_version_id`, `chunk_index`, `chunk_text`, `tsv TSVECTOR`, `qdrant_point_id` | Chunked passages with weighted `simple` + `english` FTS and deterministic Qdrant point IDs. |
| `knowledge_jobs` | `id UUID PK`, `job_type`, `status`, `target_revision`, `claim_owner`, `lease_expires_at`, `heartbeat_at` | Lease-based PostgreSQL job queue (`FOR UPDATE SKIP LOCKED`) for `PROCESS_UPLOAD`, `PUBLISH_MEMORY`, `REBUILD_VECTORS`, `CLEANUP_EXPIRED_DRAFTS`. |
| `conflicts` | `id UUID PK`, `ingest_id`, `existing_item_id`, `conflict_scope`, `similarity_score`, `requires_resolution`, `resolution_action` | Overlap warnings (`0.80..0.90`) and mandatory conflicts (`>=0.90` / hash duplicate). |
| `conversations`, `conversation_messages` | `id UUID PK`, `conversation_id`, `role`, `content`, `citations`, `retrieval_metadata`, `client_request_id` | Durable grounded chat history and source citations. |
| `api_idempotency_keys` | `id UUID PK`, `scope`, `idempotency_key`, `request_hash`, `response_status`, `response_body` | Replay-safe API idempotency storage. |
| `audit_logs` | `id BIGSERIAL PK`, `action`, `prev_hash`, `current_hash` | Append-only SHA-256 hash-chained audit ledger. |

---

## Configuration Variables

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `POSTGRES_URL` | `postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime` | PostgreSQL connection string. |
| `QDRANT_URL` | `http://qdrant:6333` | Qdrant HTTP/HTTPS REST base URL (production Qdrant Cloud `ap-northeast-2`: `https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`). |
| `QDRANT_API_KEY` | *(secret / empty in local dev)* | Qdrant API key (`alpha-home-01-wikime-qdrant-01` in OCI Vault `alpha-vault-01` when `QDRANT_ENABLED=true`). |
| `QDRANT_COLLECTION_NAME` | `wikime_memories_v1_2048` | 2,048-dim Cosine HNSW vector collection name. |
| `EMBEDDING_DIMENSION` | `2048` | Required embedding vector dimension (`nvidia/nemotron-3.5-embed-1b`). |
| `MAX_RETRIES` | `60` | Maximum number of probe retries during initialization. |
| `RETRY_DELAY_SECONDS` | `2.0` | Delay between retry attempts during boot. |

---

## Running Locally

### With Docker / Podman Compose
From the monorepo root:
```bash
docker compose up -d postgres qdrant wikime-db-migrate
```

### Direct Python Execution & Tests
```bash
cd services/wikime-db
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

export POSTGRES_URL="postgresql://wikime_dev:wikime_dev_secret@localhost:5432/wikime"
export QDRANT_URL="http://localhost:6333"

python main.py migrate
pytest
```
