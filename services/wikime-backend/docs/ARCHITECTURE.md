# System Architecture: `wikime-backend`

## Approved text accuracy orchestration target

Follow the [approved design](../../../docs/architecture/text-knowledge-design.md) for source revisions, analysis freshness, explicit user-authored corrections, safe merges, and index-build activation. The backend continues to enforce auth/tenant boundaries; workers checkpoint durable stages and rerun conflict checks before publication. PostgreSQL and Qdrant do not share a transaction: validate a build before switching the canonical active pointer, then clean old vectors. Chat relays progress while a complete answer is generated and verified, then delivers approved text. **Target behavior is pending; the sections below describe the implemented baseline.**

This document outlines the internal architecture, component design, runtime workflows, and strict operational boundaries of `wikime-backend` and its companion worker processes (`wikime-outbox-worker`, `wikime-knowledge-worker`).

---

## 1. Architectural Role & Topology

`wikime-backend` functions as the **edge API gateway, auth/RBAC controller, bounded upload ingress, and PostgreSQL job orchestrator** for WikiMe. It delegates AI structuring, overlap claim comparison, embeddings, reranking, and grounded synthesis to `wikime-ai` over internal HTTP (`/internal/v1/*`, authenticated via `X-Internal-Service-Token`).

```mermaid
flowchart TD
    Client["Client Applications\n(wikime-web)"]

    subgraph BackendGateway["wikime-backend (FastAPI / ASGI :8000)"]
        APIGateway["API Gateway\n(FastAPI / ASGI)"]
        AuthRBAC["Auth & Tenancy Guard\n(JWT, Cookie Refresh, OAuth, RBAC)"]
        UploadIngress["Upload Ingress & Validator\n(Magic Bytes, Limits, Streaming)"]
        Idempotency["API Idempotency Guard\n(api_idempotency_keys)"]
        DraftState["Draft & Conflict Coordinator\n(Review-Before-Index, Advisory Lock)"]
        ChatProxy["Chat SSE Proxy\n(Conversations + Client Disconnect)"]
        AuditLog["AuditLogger\n(SHA-256 Chained audit_logs)"]
    end

    subgraph Workers["Background Workers (Backend Image)"]
        KnowledgeWorker["wikime-knowledge-worker\n(app.knowledge.worker, SKIP LOCKED)"]
        OutboxWorker["wikime-outbox-worker\n(app.auth.worker, Resend Outbox)"]
    end

    subgraph StorageAndInternal["Persistence & Internal AI"]
        Postgres[("wikime-postgres\nCanonical State, FTS & knowledge_jobs")]
        Uploads[("wikime_uploads_data\nPrivate Upload Volume")]
        Qdrant[("wikime-qdrant\n2,048-dim wikime_memories_v1_2048")]
        AIService["wikime-ai :8080\nInternal HTTP / SSE (/internal/v1/*)"]
    end

    Client -->|HTTP REST / Multipart / SSE| APIGateway
    APIGateway --> AuthRBAC
    AuthRBAC --> UploadIngress
    UploadIngress -->|Stream Validated Bytes| Uploads
    UploadIngress -->|Insert Draft + knowledge_jobs| Postgres
    APIGateway --> Idempotency
    Idempotency --> Postgres
    APIGateway --> DraftState
    DraftState -->|pg_advisory_xact_lock + Confirm| Postgres
    DraftState -->|POST /internal/v1/ingest/recheck & merge-draft| AIService
    APIGateway --> ChatProxy
    ChatProxy -->|Persist User/Assistant Turns| Postgres
    ChatProxy -->|POST /internal/v1/rag/stream| AIService
    KnowledgeWorker -->|FOR UPDATE SKIP LOCKED| Postgres
    KnowledgeWorker -->|Subprocess Extract| Uploads
    KnowledgeWorker -->|Internal HTTP| AIService
    KnowledgeWorker -->|UUIDv5 Upsert / Cleanup| Qdrant
    OutboxWorker -->|FOR UPDATE SKIP LOCKED| Postgres
```

*(Note: Redis queues/caches, gRPC transports, and automated URL scraping (`wikime-extractor`) are deferred for later evaluation.)*

---

## 2. Core Components Deep Dive

### 2.1 API Gateway (`APIGateway`)
- **Transport**: Exposes HTTP/1.1 and HTTP/2 endpoints with asynchronous ASGI handlers via FastAPI (`min_size=0`, `max_size=10`, `max_inactive_connection_lifetime=60.0`s PostgreSQL pooling, DB-free `GET /healthz`, DB-backed `GET /readyz`, `PUT /api/v1/memories/{item_id}/tags`, and pre-DB Svix-verified `POST /api/v1/webhooks/resend` writing to `email_webhook_inbox`).
- **Event-Driven Workers**: Post-commit disposable Redis wake signals (`wikime:wake:outbox`, `wikime:wake:knowledge`) wake `wikime-outbox-worker` and enabled `wikime-knowledge-worker` on durable commits; `wikime-outbox-worker` stops `GET /emails` status polling and reconciles accepted emails > 24h without a terminal event to `needs_reconciliation` during startup/`03:00 UTC` recovery scans.
- **Middleware Pipeline**:
  1. **CORS Middleware**: Validates origins, allowed methods (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`), and credentials.
  2. **Security Headers**: Injects `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Strict-Transport-Security`, and `Content-Disposition: attachment` on authenticated source file downloads.
  3. **Authentication & RBAC Guard**: Verifies `HS256` Bearer Access JWTs, extracts claims (`user_id`, `org_id`, `workspace_id`, `role`), enforces workspace membership, and locks auth sessions via `wikime_refresh` cookies backed by PostgreSQL `refresh_sessions`.
  4. **SSE Stream Transport**: Proxies `POST /api/v1/chat` (`text/event-stream`) from `wikime-ai` `/internal/v1/rag/stream`, propagating client disconnect cancellation cleanly and persisting completed grounded messages & citations to PostgreSQL `conversations` / `conversation_messages`.

### 2.2 Bounded Upload Ingress & Validation (`UploadIngress`)
Accepts pasted text (`{ text }`) and/or multipart files (`text`, `files[]`) via `POST /api/v1/ingest`:
- **Strict Limits**: Maximum **5 files** per upload, **10 MiB per file**, **25 MiB total** upload envelope, and **200,000** extracted characters.
- **Magic-Byte Validation (Never Trust Filename/Browser MIME)**: Streams chunks to `wikime_uploads_data` while verifying genuine file signatures for `.txt`, `.md` (UTF-8 text), `.pdf` (`%PDF-`), and `.docx` (`PK\x03\x04` OpenXML package with ZIP-bomb guard).
- **Transactional Enqueue (`202 Accepted`)**: Atomically inserts `ingest_drafts` (`status = 'QUEUED'`, `review_revision = 1`), `upload_sources`, and a `knowledge_jobs` (`PROCESS_UPLOAD`) row in PostgreSQL, returning `202 Accepted` (`"Upload received—processing."`).

### 2.3 Knowledge Worker (`wikime-knowledge-worker`, `app.knowledge.worker`)
Claims `knowledge_jobs` rows atomically using `FOR UPDATE SKIP LOCKED` with lease expiration (`lease_expires_at`) and periodic heartbeats (`heartbeat_at`):
1. **`PROCESS_UPLOAD`**:
   - Transitions draft `QUEUED -> EXTRACTING`.
   - Uses `ExtractorFactory` (Strategy + Factory) to run `TextMarkdownExtractor`, `PdfExtractor` (`pypdf`, `<=100` pages, encrypted/scanned PDF rejection), or `DocxExtractor` (`python-docx`, ZIP-bomb guard) inside an **isolated subprocess** with memory/time limits.
   - Transitions draft `EXTRACTING -> ANALYZING` and invokes `wikime-ai` to run map-reduce summarization (for long documents), 400-token/50-overlap chunking, 2,048-dim summary embedding (`nvidia/nemotron-3.5-embed-1b`), and deterministic overlap/conflict analysis:
     - **Identical normalized SHA-256 hash**: Deterministic `EXACT_HASH_DUPLICATE`.
     - **`< 0.80` cosine similarity**: No overlap warning.
     - **`0.80 .. 0.90`**: Non-blocking warning surfaced with similarity score.
     - **`>= 0.90`**: Mandatory comparison & resolution (`CONFLICT_MODEL` claim comparison).
   - Transitions draft `ANALYZING -> AWAITING_REVIEW` (or `FAILED` with `failure_stage`, `failure_code`, `retryable`).
2. **`PUBLISH_MEMORY`**:
   - Acquires `pg_advisory_xact_lock(hashtextextended(workspace_id || ':' || user_id, 0))`.
   - Verifies `target_revision == ingest_drafts.review_revision` and rechecks newly indexed memories since `analyzed_at` via `wikime-ai` `/internal/v1/ingest/recheck`.
   - Upserts deterministic UUIDv5 `summary` + `chunk` vectors into Qdrant `wikime_memories_v1_2048`, swaps `items.current_version_id` and `memory_chunks` atomically in PostgreSQL, cleans up superseded vectors, and transitions draft `INDEXING -> INDEXED` (`"Saved and searchable"`).
3. **`REBUILD_VECTORS`**:
   - Rebuilds Qdrant `wikime_memories_v1_2048` points deterministically from canonical PostgreSQL `items` / `item_versions` / `memory_chunks`.
4. **`CLEANUP_EXPIRED_DRAFTS`**:
   - Removes expired (`7-day`) unconfirmed drafts and their raw files from `wikime_uploads_data`.

### 2.4 Review, Conflict Resolution & Advisory Lock Serialization
- Users inspect and optionally edit `title` / `summary` (`PATCH /api/v1/ingest/{ingest_id}`), then confirm via `POST /api/v1/ingest/{ingest_id}/confirm` or resolve mandatory conflicts via `POST /api/v1/conflicts/{conflict_id}/resolve` (`KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE` generating a merged draft via `/internal/v1/conflicts/merge-draft` and returning to `AWAITING_REVIEW`, or `DISCARD_NEW`).
- Confirmation acquires `pg_advisory_xact_lock(hashtextextended(workspace_id || ':' || user_id, 0))` to serialize same-tenant writes, checks `review_revision` (`409 Conflict` with `latest_draft` if stale or if a new mandatory conflict appeared), and queues `PUBLISH_MEMORY` (`202` `INDEXING`).

---

## 3. Strict Operational Boundaries

```text
[Forbidden Responsibilities for wikime-backend]
├── ❌ NO Direct NVIDIA / LLM API Calls (delegated to wikime-ai over internal HTTP)
├── ❌ NO Direct Vector Embedding / Rerank Math (delegated to wikime-ai)
├── ❌ NO In-Process Heavy PDF/DOCX Parsing on the ASGI Event Loop (isolated subprocesses in wikime-knowledge-worker)
└── ❌ NO Automated URL Scraping / CAPTCHA Bypassing (deferred; v1 accepts bounded uploads only)
```

---

## 4. Core Ingress Workflows

### 4.1 Bounded Upload & Review-Before-Index Workflow
```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Web as wikime-web
    participant GW as wikime-backend
    participant Vol as wikime_uploads_data
    participant PG as wikime-postgres
    participant Worker as wikime-knowledge-worker
    participant AI as wikime-ai

    User->>Web: Pastes text or uploads .txt/.md/.pdf/.docx
    Web->>GW: POST /api/v1/ingest (multipart)
    GW->>Vol: Stream & magic-byte validate files
    GW->>PG: Insert ingest_drafts (QUEUED) + knowledge_jobs (PROCESS_UPLOAD)
    GW-->>Web: 202 Accepted { ingest_id, status: "QUEUED", message: "Upload received—processing." }

    Worker->>PG: Claim job (FOR UPDATE SKIP LOCKED)
    Worker->>Vol: Subprocess extract text
    Worker->>AI: Summarize, embed (2048-dim), check overlaps/claims
    Worker->>PG: Update draft -> AWAITING_REVIEW (+ warnings/conflicts)

    Web->>GW: Poll GET /api/v1/ingest/{ingest_id}
    User->>Web: Reviews/edits & clicks Save
    Web->>GW: POST /api/v1/ingest/{ingest_id}/confirm
    GW->>PG: Acquire workspace advisory lock + verify revision & recheck
    GW->>PG: Enqueue PUBLISH_MEMORY & set INDEXING
    Worker->>AI: Embed confirmed summary/chunks
    Worker->>PG: Atomic swap + Qdrant UUIDv5 upsert -> INDEXED
```

### 4.2 Grounded Chat SSE Workflow
```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Web as wikime-web
    participant GW as wikime-backend
    participant PG as wikime-postgres
    participant AI as wikime-ai

    User->>Web: Submits query in /chat
    Web->>GW: POST /api/v1/chat { conversation_id?, query, client_request_id?, temporary?, think_mode? }
    GW->>PG: Validate workspace & persist user message (unless temporary)
    GW->>AI: POST /internal/v1/rag/stream (X-Internal-Service-Token)
    loop SSE Events
        AI-->>GW: status | token | citation | no_answer | error | done
        GW-->>Web: Relay SSE frames
    end
    GW->>PG: Persist assistant message & verified citations (unless temporary)
```

## V1_055 Internal Module Boundaries

- `app/knowledge/service.py` (261 lines) is a compatibility facade preserving `IngestService`, `MemorySearchService`, `get_qdrant_store`, `close_qdrant_store`, `_QDRANT_SINGLETON`, and `_draft_to_dto`. Workflow implementations live in:
  - `mappers.py` (pure DTO projection helpers; imported directly by `app/chat/router.py`), `conflict_strategies.py`, `ingest_submission.py`, `draft_review.py`, `corrections.py`, `conflict_resolution.py`, `confirmation.py`, and `memory_search.py`.
- `app/chat/router.py` (614 lines) retains all `/api/v1/*` routes and call-time resolution of `get_db_pool`, `ConversationRepository`, and `TokenUsageRepository`, delegating to:
  - `telemetry.py`, `citations.py`, `replay.py`, `turn_setup.py`, `stream_proxy.py`, and `audio.py`.
- `app/auth/router.py` and `app/auth/worker.py` remain decoupled and unchanged. All 46 OpenAPI paths and SSE event contracts are unchanged.
