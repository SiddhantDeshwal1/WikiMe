# Development Roadmap & Implementation Checklists: `wikime-backend`

## Approved text accuracy roadmap (implementation pending)

The [canonical design](../../../docs/architecture/text-knowledge-design.md) and [prompt catalog](../../../docs/architecture/text-knowledge-prompts.md) supersede older target assumptions. Implement sequentially: baseline evaluation and correctness repairs; source provenance/verified assertions/correction and merge semantics; contextual hybrid retrieval and query planning; evidence sufficiency and pre-display verification; separate-generation backfill and gated rollout. No new runtime task is completed by this documentation update.

Historical service milestones below must be read against the [master task registry](../../../docs/PROGRESS.md). V1_026–V1_032 are recorded complete there; older unchecked service checklists are historical detail, not evidence that the approved accuracy redesign has shipped. Future runtime work must be registered before execution.

This roadmap defines the implementation deliverables and verification acceptance criteria for `wikime-backend` and its workers (`wikime-outbox-worker`, `wikime-knowledge-worker`), aligned with `V1_026`–`V1_032`.

---

## 1. Completed Foundation: Auth, Signup, OAuth & Outbox Worker

- [x] FastAPI gateway with JWT `HS256` auth, PostgreSQL `refresh_sessions` rotation, RBAC context, and security headers.
- [x] Email OTP signup (`/api/v1/auth/signup/{start,resend,verify}`), Google OIDC & GitHub OAuth (`/api/v1/auth/oauth/*`), and account linking (`/api/v1/auth/identities`).
- [x] Lease-based `wikime-outbox-worker` (`python -m app.auth.worker`) with `FOR UPDATE SKIP LOCKED` and Resend delivery reconciliation.

---

## 2. Phase 4 (`V1_028`): Upload, Extraction, Summarization, Conflict Comparison & Review

- [ ] **Streaming Upload Ingress (`POST /api/v1/ingest`)**:
  - Accept multipart (`text`, `files[]`) or JSON `{ text }` with strict limits (`<= 5` files, `<= 10 MiB`/file, `<= 25 MiB` total).
  - Stream to private `wikime_uploads_data` volume and validate real magic bytes (`.txt`, `.md`, `.pdf`, `.docx`).
  - Transactionally insert `ingest_drafts` (`QUEUED`, `review_revision=1`), `upload_sources`, and `knowledge_jobs` (`PROCESS_UPLOAD`), returning `202 Accepted` (`"Upload received—processing."`).
- [ ] **Isolated Subprocess Extractors (`ExtractorFactory` in `wikime-knowledge-worker`)**:
  - `TextMarkdownExtractor` (`.txt`, `.md`), `PdfExtractor` (`pypdf`, `<= 100` pages, encrypted/scanned detection), `DocxExtractor` (`python-docx`, ZIP-bomb guard), capped at `<= 200k` extracted characters.
- [ ] **Analysis, Summarization & Overlap/Claim Evaluation**:
  - Map-reduce summarization for long documents, 400-token/50-overlap chunking, 2,048-dim `nvidia/nemotron-3.5-embed-1b` summary embedding, deterministic `OverlapRuleEngine` (`EXACT_HASH_DUPLICATE`, `<0.80` none, `0.80..0.90` non-blocking warning, `>=0.90` mandatory comparison via `CONFLICT_MODEL`; v1 limitation: semantic contradictions below `0.90` similarity may be missed).
- [ ] **Draft Review Endpoints**:
  - `GET /api/v1/ingest`, `GET /api/v1/ingest/{ingest_id}`, `PATCH /api/v1/ingest/{ingest_id}` (`409` with `latest_draft` on stale `review_revision`), `POST /api/v1/ingest/{ingest_id}/discard`, `POST /api/v1/ingest/{ingest_id}/retry`.

---

## 3. Phase 5 (`V1_029`): Serialized Publication, Conflict Decisions & Qdrant Indexing

- [ ] **Confirmation & Conflict Resolution**:
  - `POST /api/v1/ingest/{ingest_id}/confirm` and `POST /api/v1/conflicts/{conflict_id}/resolve` (`KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE` returning to `AWAITING_REVIEW`, `DISCARD_NEW`).
  - Acquire `pg_advisory_xact_lock(hashtextextended(workspace_id || ':' || user_id, 0))`, run pre-publish recheck via `wikime-ai` `/internal/v1/ingest/recheck`, return `409` on stale `review_revision` or newly discovered mandatory conflict.
- [ ] **`PUBLISH_MEMORY` & `CLEANUP_EXPIRED_DRAFTS` Worker Flows**:
  - Deterministic UUIDv5 Qdrant upserts into `wikime_memories_v1_2048`, atomic PostgreSQL `items.current_version_id` swap, superseded Qdrant vector cleanup, partial-write reconciliation, and 7-day draft/file expiration cleanup.

---

## 4. Phase 6 (`V1_030`): Hybrid RAG Chat SSE, Memories, Sources & Conversations

- [ ] **Chat SSE & Conversations**:
  - `POST /api/v1/chat` proxying `wikime-ai` `/internal/v1/rag/stream` (`status`, `token`, `citation`, `no_answer`, `error`, `done`), handling client disconnect cancellation, `temporary` mode, and `conversations` / `conversation_messages` persistence.
  - `GET /api/v1/conversations`, `GET /api/v1/conversations/{conversation_id}`, `DELETE /api/v1/conversations/{conversation_id}`.
- [ ] **Memories, Source Downloads, Search & Dead Reports**:
  - `GET /api/v1/memories`, `GET /api/v1/memories/{item_id}`, `DELETE /api/v1/memories/{item_id}`, `GET /api/v1/memories/{item_id}/sources/{source_id}` (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`).
  - `GET /api/v1/search` (`?q=&category=all|memories|chats&limit=20`).
  - `GET /api/v1/dead-reports` (backward-compatible failed ingest extraction list or `[]`).

---

## 5. Deferred for Later Evaluation

- Redis message queues, RediSearch semantic cache, and sliding-window Redis chat cache.
- gRPC service transports (`wikime-extractor`, `AIService.proto`) and automated URL scraping.
- Tool-call `delete_memory` SSE handshake (deferred until interactive chat tool calling is enabled).
