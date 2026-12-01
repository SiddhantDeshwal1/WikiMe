# Development Roadmap & Implementation Checklists: `wikime-backend`

This roadmap defines the implementation deliverables, phase-by-phase actionable steps, and verification acceptance criteria for the `wikime-backend` service. Checklists are drawn directly from the master [WikiMe Progress Specification](../../docs/PROGRESS.md).

---

## 1. Phase Checklists

### 1.1 Phase 02: Ingestion Edge, API Gateway & Message Queue Broker (`PHASE_02`)

Establishes the synchronous entry point of WikiMe: fast URL normalization, vector database idempotency bypass, Redis queuing, and non-blocking client acknowledgments.

- [ ] **Step 2.1 [STEP_02_01]**: Initialize API Gateway service (FastAPI) with CORS headers, rate-limiting guards, and JWT authentication middleware.
  - Implement FastAPI application factory with life-span event management.
  - Configure CORS middleware allowing configured `CORS_ORIGINS`.
  - Add Redis-backed token-bucket rate limiter middleware.
  - Wire JWT authentication dependency validating token claims (`user_id`, `org_id`, `workspace_id`).
- [ ] **Step 2.2 [STEP_02_02]**: Implement `URLSanitizer` utility to normalize incoming URLs into clean `canonical_url` representations.
  - Strip tracking queries (`igsh`, `utm_source`, `utm_medium`, `utm_campaign`, `si`, `fbclid`, `gclid`).
  - Strip seek/timestamp queries (`t=12s`).
  - Strip URL fragments and anchor tags (`#...`).
  - Canonicalize mobile and short URLs (`youtu.be/...` $\rightarrow$ `youtube.com/watch?v=...`, `m.youtube.com` $\rightarrow$ `youtube.com`).
- [ ] **Step 2.3 [STEP_02_03]**: Implement `IdempotencyGuard` in the gateway:
  - Query PostgreSQL (via `wikime-db` models) or VectorStore metadata filter `(user_id, canonical_url)`.
  - Return `200 OK (Already Indexed)` immediately if previously indexed, bypassing queue and worker extraction.
  - Implement Redis distributed lock (`idempotency:lock:{canonical_url_hash}`) for concurrency protection.
- [ ] **Step 2.4 [STEP_02_04]**: Configure Redis message broker hosting `media-ingestion-queue` and `dlq-failed-ingestion` using BullMQ or Celery/Redis with persistent storage (AOF/RDB).
  - Implement async Redis connection pool.
  - Define queue producer abstractions for atomic `LPUSH`.
  - Set up dead-letter queue routing and retry headers.
- [ ] **Step 2.5 [STEP_02_05]**: Implement `POST /api/v1/ingest` endpoint:
  - Handle manual text notes (`raw_text`), routing directly to AI structuring.
  - Enqueue unindexed URL job envelopes (`QueueJobMessage`) with `canonical_url` into Redis and immediately return `202 Accepted` (`{"job_id": "...", "status": "queued"}`).
- [ ] **Step 2.6 [STEP_02_06]**: Write integration tests:
  - Test duplicate URL submissions returning `200 OK`.
  - Test sanitization edge cases against Instagram, YouTube, TikTok, and standard web links.
  - Verify Redis queue insertion latency (< 100ms).

---

### 1.2 Phase 06: Memory Management & Triage Dashboard APIs (`PHASE_06`)

Delivers natural-language memory maintenance and administrative control. Enables users to forget or delete saved memories via LLM tool calling with confirmation handshakes, and provides endpoints for retrieving and resolving failed scrapes via the Dead Reports dashboard.

- [ ] **Step 6.1 [STEP_06_01]**: Define `delete_memory` function calling schema in Synthesizer model / coordinator to detect user intent to remove or forget saved memories.
- [ ] **Step 6.2 [STEP_06_02]**: Implement Confirmation Handshake in API Gateway:
  - Intercept `delete_memory` tool call from `wikime-ai`.
  - Pause text generation stream.
  - Emit structured `confirm_action` SSE event with action token and target details.
- [ ] **Step 6.3 [STEP_06_03]**: Implement `POST /api/v1/actions/{id}/confirm` endpoint:
  - Validate action token signature and user ownership.
  - Purge all child and parent vector records matching target `item_id` in `wikime-db` and Qdrant.
  - Return confirmation status `executed`.
- [ ] **Step 6.4 [STEP_06_04]**: Implement `GET /api/v1/dead-reports` endpoint:
  - Query database for records with `status: "SCRAPE_FAILED"` under the authenticated `user_id`.
  - Support pagination (`page`, `limit`).
- [ ] **Step 6.5 [STEP_06_05]**: Implement `POST /api/v1/dead-reports/{id}/resolve` endpoint:
  - Accept user-pasted manual text/transcripts.
  - Route directly to `wikime-ai` document structurer.
  - Re-index memory as `status: "INDEXED"` and purge failure record.
- [ ] **Step 6.6 [STEP_06_06]**: Implement Conflict Triage & Resolution APIs:
  - `GET /api/v1/conflicts`: Query database for items flagged with `status: "PENDING_CONFLICT_RESOLUTION"`.
  - `POST /api/v1/conflicts/{id}/resolve`: Accept resolution strategy (`OVERWRITE_OLD`, `STORE_DUPLICATE`, `SYNTHESIZE_MERGE`, `DISCARD_NEW`) and apply mutation.
- [ ] **Step 6.7 [STEP_06_07]**: Write automated integration tests:
  - Flow C: Delete confirmation cycle (SSE handshake $\rightarrow$ confirmation POST $\rightarrow$ vector purge).
  - Flow D: DLQ dead report recovery via manual text submission.
  - Flow E: Conflict resolution strategy application.

---

### 1.3 Phase 10: Multi-Tenant RBAC & Organization Collaboration (`PHASE_10`)

Scales WikiMe into an enterprise collaborative knowledge base with 4-tier tenancy, granular RBAC, and tamper-evident audit logging.

- [ ] **Step 10.1 [STEP_10_01]**: Implement PostgreSQL Relational Schemas and Models for Organizations, Workspaces, Memberships, Collections, and Audit Logs (leveraging `wikime-db`).
- [ ] **Step 10.2 [STEP_10_02]**: Extend request context with mandatory tenancy attributes: `org_id`, `workspace_id`, `collection_id`, `user_id`, `roles`.
- [ ] **Step 10.3 [STEP_10_03]**: Implement FastAPI Role Guard middleware:
  - Verify JWT token claims.
  - Dynamically inject unforgeable ACL filters into all downstream service requests.
- [ ] **Step 10.4 [STEP_10_04]**: Enforce RBAC permission matrix:
  - Restrict `Viewer` role to read-only retrieval (`GET`).
  - Require `Editor` or `Owner` role for ingestion and note mutations (`POST /api/v1/ingest`, resolve endpoints).
  - Restrict workspace administration to `Admin` or `Owner`.
- [ ] **Step 10.5 [STEP_10_05]**: Implement Immutable Cryptographic Audit Logging Engine:
  - Stream security and mutation events asynchronously via `LPUSH audit-events-queue`.
  - Compute SHA-256 hash chains (`prev_hash` + `record_hash`).
  - Persist tamper-evident logs to PostgreSQL `audit_logs`.
- [ ] **Step 10.6 [STEP_10_06]**: Execute multi-tenant penetration tests:
  - Verify zero cross-organization or cross-workspace data bleed across all ingress endpoints.
  - Verify rejection of forged tenant claims in JWT tokens.

---

## 2. Milestones & Definition of Done

| Milestone | Target Scope | Acceptance Criteria |
| :--- | :--- | :--- |
| **M1: Ingestion Edge & Broker** | `PHASE_02` | Ingress gateway runs on port 8000; URLs are sanitized; duplicate URLs return `200 OK` in < 25ms; new URLs enqueue to Redis and return `202 Accepted` in < 50ms; unit/integration test coverage > 85%. |
| **M2: Memory Triage & Confirmation** | `PHASE_06` | Chat stream supports SSE `confirm_action` handshake; `POST /actions/{id}/confirm` purges memories; dead reports and conflicts endpoints operate with full test verification. |
| **M3: Enterprise Multi-Tenancy & RBAC** | `PHASE_10` | 4-tier tenancy enforced; Role Guard blocks unauthorized operations; audit logger writes cryptographic hash-chained records with zero cross-tenant leakage. |
