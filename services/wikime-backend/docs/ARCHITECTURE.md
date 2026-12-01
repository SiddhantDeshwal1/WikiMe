# System Architecture: `wikime-backend`

This document outlines the internal architecture, component design, runtime workflows, and strict operational boundaries of the `wikime-backend` service.

---

## 1. Architectural Role & Topology

`wikime-backend` functions as the **synchronous edge gateway and orchestration coordinator** for the WikiMe personal knowledge base. It handles network ingress, authorizes requests, ensures payload idempotency, manages chat sessions, buffers background jobs, and coordinates destructive tool actions.

```mermaid
flowchart TD
    Client["Client Applications\n(wikime-web / Mobile)"]

    subgraph BackendGateway["wikime-backend (Edge Gateway & Broker)"]
        APIGateway["API Gateway\n(FastAPI / ASGI)"]
        AuthRBAC["Auth & Tenancy Guard\n(JWT & RBAC Middleware)"]
        Sanitizer["URLSanitizer\n(Parameter Stripper)"]
        Idempotency["IdempotencyGuard\n(PostgreSQL Fast Lookup)"]
        QueueDisp["QueueDispatcher\n(LPUSH / Broker Client)"]
        SessionMgr["SessionManager\n(Sliding History)"]
        AuditLog["AuditLogger\n(Cryptographic Events)"]
        ToolCoord["ToolCoordinator\n(Human Confirmation Handshake)"]
    end

    subgraph Persistence["Storage & Broker"]
        Postgres[(PostgreSQL 16+\nwikime-db)]
        RedisCache[(Redis 7.2+\nCache & History)]
        RedisQueue[(Redis Message Broker)]
    end

    subgraph Downstream["Internal Microservices"]
        Extractor["wikime-extractor\n(gRPC HTTP/2)"]
        AIService["wikime-ai\n(gRPC / SSE Stream)"]
    end

    Client -->|HTTP REST / SSE| APIGateway
    APIGateway --> AuthRBAC
    AuthRBAC --> Sanitizer
    Sanitizer --> Idempotency
    Idempotency -->|Query Canonical URL| Postgres
    Idempotency -->|Unindexed Job| QueueDisp
    QueueDisp -->|LPUSH media-ingestion-queue| RedisQueue
    QueueDisp -->|gRPC ExtractMedia| Extractor
    QueueDisp -->|DLQ on Max Failures| RedisQueue
    APIGateway --> SessionMgr
    SessionMgr -->|chat:history:{uid}:{sid}| RedisCache
    APIGateway --> ToolCoord
    ToolCoord -->|Confirm Action / Stream| AIService
    AuthRBAC -.-> AuditLog
    ToolCoord -.-> AuditLog
    AuditLog -->|LPUSH audit-events-queue| RedisQueue
```

---

## 2. Core Components Deep Dive

### 2.1 API Gateway (`APIGateway`)
- **Transport**: Exposes HTTP/1.1 and HTTP/2 endpoints with asynchronous ASGI handlers via FastAPI.
- **Middleware Pipeline**:
  1. **CORS Middleware**: Validates origins, allowed methods (`GET`, `POST`, `OPTIONS`), and headers.
  2. **Security Headers**: Injects `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Strict-Transport-Security`, and CSP.
  3. **Rate Limiting**: Enforces token-bucket rate limits per `user_id` / `client_ip` using Redis (`rate_limit:{uid}:{endpoint}`).
  4. **Authentication & RBAC Guard**: Verifies JWT signatures, extracts user claims (`user_id`, `org_id`, `workspace_id`, `roles`), and injects tenancy context into the request scope.
  5. **SSE Stream Transport**: Handles persistent chunked connections for conversational query streaming (`/api/v1/chat`).

---

### 2.2 URL Sanitizer (`URLSanitizer`)
Social and web links frequently contain ephemeral session tokens, UTM tracking tags, and platform-specific referrers that cause cache misses and duplicate extractions. `URLSanitizer` computes a deterministic `canonical_url`:

1. **Parameter Stripping**:
   - Strips Instagram/Meta tracking: `igsh`, `fbclid`, `mid`, `utm_*`.
   - Strips YouTube tracking: `si`, `feature`, timestamp seeking parameter `t=...` (transcripts index the full video).
   - Strips generic tracking: `gclid`, `mc_eid`, `ref`, `source`, `session_id`, `client_token`.
2. **Path & Fragment Normalization**:
   - Strips deep-link fragments (`#section-2`, `#comments`).
   - Normalizes host domains (e.g., `m.youtube.com` $\rightarrow$ `youtube.com`, `youtu.be/<id>` $\rightarrow$ `youtube.com/watch?v=<id>`).
   - Removes trailing slashes on standard resource paths.
3. **Deterministic Output**: Guarantees identical canonical hash generation across repeated client submissions.

---

### 2.3 Idempotency Guard (`IdempotencyGuard`)
Protects extraction and AI infrastructure from processing duplicate content:

1. **Fast-Path Verification**:
   - Queries PostgreSQL (via `wikime-db` models) or vector metadata for `(user_id, canonical_url)`.
2. **Instant Response Logic**:
   - **Match Found (`INDEXED` or `PROCESSING`)**: The gateway bypasses Redis queues and extraction entirely, returning:
     ```http
     HTTP/1.1 200 OK
     Content-Type: application/json

     {
       "status": "already_indexed",
       "canonical_url": "https://...",
       "message": "Resource is already present in your knowledge base."
     }
     ```
   - **No Match**: Generates unique `job_id`, constructs the `QueueJobMessage`, enqueues to Redis, and immediately returns:
     ```http
     HTTP/1.1 202 Accepted
     Content-Type: application/json

     {
       "job_id": "job_01h8x9p3q7",
       "status": "queued",
       "canonical_url": "https://..."
     }
     ```
3. **In-Flight Lock**: Sets a short-lived Redis lock `idempotency:lock:{canonical_url_hash}` (`SET NX EX 30`) to block identical concurrent submissions during queue insertion.

---

### 2.4 Queue Dispatcher (`QueueDispatcher`)
Decouples public network requests from long-running web scraping and extraction:

1. **Job Enqueuing**: Uses atomic `LPUSH` into Redis list `media-ingestion-queue` with a standardized `QueueJobMessage` payload.
2. **Task Execution**:
   - Background worker processes pull tasks via `BRPOP` or managed BullMQ / Celery consumers.
   - Dispatches gRPC requests to `wikime-extractor` invoking `rpc ExtractMedia (MediaExtractRequest)`.
3. **Retry & Backoff**:
   - Transient network or rate-limiting errors (`RATE_LIMITED`, `UNREACHABLE`) trigger retries with exponential backoff (`delay = base * 2 ^ retry_count`).
   - Maximum retries: 3.
4. **Dead-Letter Routing (`DLQ`)**:
   - Permanent errors (e.g., `RESOURCE_PRIVATE`, `CONTENT_DELETED`, or exhausted retries) trigger an `LPUSH` to `dlq-failed-ingestion`.
   - Persists a dead report record in the database with status `SCRAPE_FAILED` for user triage.

---

### 2.5 Session Manager (`SessionManager`)
Maintains conversational continuity across multi-turn interactions:

1. **Storage Topology**: Stored in Redis under key `chat:history:{user_id}:{session_id}`.
2. **Sliding Window**:
   - Retains the **last 5 conversational turns** (up to 10 serialized messages: 5 user queries + 5 assistant responses).
   - Enforces window size via atomic `LTRIM chat:history:{uid}:{sid} -10 -1`.
3. **Time-To-Live (TTL)**:
   - Sets a sliding expiration of 24 hours (`86,400` seconds) on every turn write (`EXPIRE`).
4. **Serialization**: Messages are stored as compact JSON objects:
   ```json
   { "role": "user", "content": "...", "timestamp": "2026-10-11T13:30:00Z" }
   ```

---

### 2.6 Audit Logger (`AuditLogger`)
Ensures compliance, observability, and non-repudiation for sensitive tenant operations:

1. **Non-Blocking Emission**: Captures security-critical events (auth failure, role modification, memory deletion, tenant escalation) and pushes them asynchronously via `LPUSH audit-events-queue`.
2. **Cryptographic Chaining**: Each audit entry contains:
   - `prev_hash`: SHA-256 hash of the preceding entry in the tenant workspace.
   - `record_hash`: SHA-256 of `(prev_hash + timestamp + user_id + action + payload)`.
3. **Persistence Worker**: Consumes `audit-events-queue` and commits immutable records to PostgreSQL `audit_logs`.

---

### 2.7 Tool Coordinator (`ToolCoordinator`)
Bridges conversational tool-calling with security-critical system mutations:

1. **Tool Invocation Interception**:
   - When `wikime-ai` streams a tool call intent requiring authorization (specifically `delete_memory`), the stream pauses.
2. **Human-in-the-Loop Handshake**:
   - Emits a structured `confirm_action` SSE event to the client:
     ```json
     {
       "event": "confirm_action",
       "action_id": "act_88f912c3",
       "action_type": "delete_memory",
       "target_id": "item_01j7abc",
       "summary": "Confirm deletion of memory 'React 19 Server Components'?"
     }
     ```
3. **Execution Endpoint**:
   - Client sends user confirmation to `POST /api/v1/actions/{id}/confirm`.
   - `ToolCoordinator` validates the cryptographically signed `action_id`, executes the database and vector purge across `wikime-db`, logs the audit trail, and returns status `deleted`.

---

## 3. Strict Operational Boundaries

`wikime-backend` strictly enforces the architectural division of labor:

```
[Forbidden Responsibilities for wikime-backend]
├── ❌ NO LLM Inference Calls (No OpenAI, Anthropic, or Groq API invocations)
├── ❌ NO Vector Embedding Calculations (No SentenceTransformers, Voyage, or OpenAI embeddings)
├── ❌ NO Deep HTML Parsing or Scraping (No Playwright, Puppeteer, or yt-dlp child processes)
├── ❌ NO Direct Vector Space Math (No cosine distance calculations or HNSW index tweaks)
└── ❌ NO Synthetic Prompt Generation (No HyDE query synthesis or answer condensation)
```

**Why these boundaries exist:**
- **Zero Process Starvation**: Parsing large HTML trees or running local embedding models on the gateway event loop blocks ASGI worker threads, increasing p99 latency for all users.
- **Independent Scaling**: Vector indexing, AI token generation, and scraping require distinct hardware profiles (GPU/High-RAM) compared to stateless I/O-bound API gateways.
- **Least-Privilege Security**: Public-facing gateways should not hold master LLM API keys with reasoning authority over system prompts.

---

## 4. Ingress Workflows

### 4.1 Ingestion Workflow (Flow A)
```mermaid
sequenceDiagram
    autonumber
    actor User as Client (Web/Mobile)
    participant GW as API Gateway
    participant Sanitizer as URLSanitizer
    participant DB as Postgres (wikime-db)
    participant Redis as Redis Queue Broker
    participant Extractor as wikime-extractor

    User->>GW: POST /api/v1/ingest {source_url}
    GW->>Sanitizer: Sanitize URL
    Sanitizer-->>GW: canonical_url
    GW->>DB: Query Item by (user_id, canonical_url)
    alt Already Indexed
        DB-->>GW: Existing Item Found
        GW-->>User: 200 OK {status: "already_indexed"}
    else Unindexed
        DB-->>GW: Not Found
        GW->>Redis: LPUSH media-ingestion-queue (QueueJobMessage)
        GW-->>User: 202 Accepted {job_id, status: "queued"}
        Redis->>Extractor: gRPC ExtractMedia(MediaExtractRequest)
    end
```

### 4.2 Conversational Chat Workflow (Flow B)
```mermaid
sequenceDiagram
    autonumber
    actor User as Client (Web/Mobile)
    participant GW as API Gateway
    participant Session as SessionManager
    participant AI as wikime-ai (gRPC / Stream)

    User->>GW: POST /api/v1/chat {session_id, query}
    GW->>Session: Get last 5 turns (chat:history:{uid}:{sid})
    Session-->>GW: [Turn 1..Turn 5]
    GW->>AI: gRPC StreamChat(ChatQueryRequest + History)
    loop Stream Chunks
        AI-->>GW: Token Chunk / Citation
        GW-->>User: SSE event: token {token: "..."}
    end
    GW->>Session: Append new turn & LTRIM (last 5 turns)
    GW-->>User: SSE event: done {}
```

### 4.3 Destructive Confirmation Workflow (Flow C)
```mermaid
sequenceDiagram
    autonumber
    actor User as Client (Web/Mobile)
    participant GW as API Gateway
    participant AI as wikime-ai
    participant Tool as ToolCoordinator
    participant DB as Postgres & Qdrant

    User->>GW: POST /api/v1/chat "Delete my note on React 19"
    GW->>AI: StreamChat
    AI-->>GW: ToolCall: delete_memory(item_id)
    GW->>Tool: Generate signed action token
    GW-->>User: SSE confirm_action {action_id, summary}
    User->>GW: POST /api/v1/actions/{action_id}/confirm
    GW->>Tool: Verify action token
    Tool->>DB: Purge item records & vectors
    Tool->>GW: Confirmation complete
    GW-->>User: 200 OK {status: "deleted"}
```
