# Interface & Contract Specifications: `wikime-backend`

## Additive v2 APIs (`V1_044` Phases 5–6) & baseline contracts

Under `V1_044` Phases 5–6, `app/knowledge/{schemas,service,router}.py` and `app/chat/router.py` install additive review, assertion inspection (`GET /api/v1/ingest/{ingest_id}/assertions`), ingest/memory correction endpoints (`POST /api/v1/ingest/{ingest_id}/corrections`, `POST /api/v1/memories/{item_id}/corrections`), v2 read-only `claims[]` enforcement on `PATCH`, `ANALYSIS_STALE` / `MEMORY_VERSION_CONFLICT` guards on confirmation, assertion-scoped `target_scope="assertion"` conflict resolutions, confirmation-gated `DELETE /api/v1/sources/{source_revision_id}`, shared-source retention on memory deletion, and dynamic deletion/authorization rechecks on historical conversation citations. Planned chat/SSE query citations and `clarification` / verification stages (`Phases 7–11`) remain pending. **Baseline schemas below remain active while `KNOWLEDGE_ACCURACY_V2_ENABLED` is `false`.**

This document defines all public HTTP REST/SSE contracts under `/api/v1`, PostgreSQL `knowledge_jobs` envelopes, and internal HTTP contracts between `wikime-backend` and `wikime-ai`.

---

## 1. Ingress HTTP & SSE Endpoints (`/api/v1/*`)

All protected endpoints require a valid `HS256` Bearer Access JWT (`15m` default TTL, held in browser memory) unless marked public or cookie-authenticated:

```http
Authorization: Bearer <JWT_ACCESS_TOKEN>
```

Session refresh continuity uses the opaque CSPRNG cookie `wikime_refresh` (`HttpOnly; SameSite=Lax; Path=/api/v1/auth`) backed by PostgreSQL `refresh_sessions` rotation.

---

### 1.1 Knowledge Ingestion & Draft Review (`/api/v1/ingest*`)

#### `POST /api/v1/ingest`
Accepts bounded Text, Markdown (`.txt`, `.md`), PDF (`.pdf`, <=100 pages), or DOCX (`.docx`) uploads (`multipart/form-data` with `text`, `files[]`, OR `application/json` `{ text }`). Limits: `<= 5` files, `<= 10 MiB` per file, `<= 25 MiB` total.

V1_053 web uploads send `multi_source_batch=true` (boolean for JSON, string for multipart) and `allow_partial=true` for multipart. Each accepted text/file source gets its own draft. The `202` batch response is `{ "batch_id": "...", "items": [IngestSubmitResponse...], "rejected_files": [...] }`; each item includes `source_kind`, `source_filename`, and `source_byte_size` for draft presentation. Requests without the batch flag keep the legacy single-draft response during rollout.

- **Response (`202 Accepted`)**:
  ```json
  {
    "ingest_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "job_id": "7fa85f64-5717-4562-b3fc-2c963f66afa9",
    "status": "QUEUED",
    "review_revision": 1,
    "message": "Upload received—processing."
  }
  ```
- **Errors**: `400` (empty input / invalid magic bytes / unsupported MIME / >100 PDF pages), `401` (unauthorized), `413` (exceeds 5 files / 10 MiB / 25 MiB limits), `429` (rate limited).

#### `GET /api/v1/ingest`
Lists drafts (`?status=active|failed|all`) for the active user and workspace.
- **Response (`200 OK`)**: `{ "items": [IngestDraftDTO...] }`

#### `GET /api/v1/ingest/{ingest_id}`
Retrieves full draft state (`QUEUED | EXTRACTING | ANALYZING | AWAITING_REVIEW | INDEXING | INDEXED | DISCARDED | FAILED`):
```json
{
  "ingest_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "status": "AWAITING_REVIEW",
  "review_revision": 1,
  "title": "PostgreSQL Advisory Locks",
  "summary": "Summary of workspace-scoped publication serialization...",
  "topics": ["PostgreSQL", "Concurrency"],
  "entities": ["pg_advisory_xact_lock"],
  "claims": ["Publication acquires a workspace-and-user advisory lock."],
  "sources": [
    {
      "source_id": "11a85f64-5717-4562-b3fc-2c963f66afa1",
      "original_filename": "advisory-locks.md",
      "detected_mime": "text/markdown",
      "byte_size": 4210,
      "char_count": 4120
    }
  ],
  "extracted_text_preview": "...",
  "warnings": [
    {
      "kind": "SIMILARITY_OVERLAP",
      "similarity_score": 0.84,
      "existing_item_id": "88fbc12a-3341-449e-b52a-9238e818b2a1",
      "existing_title": "PG Locking Notes"
    }
  ],
  "conflicts": [],
  "failure": null,
  "created_at": "2026-12-10T07:30:00Z",
  "updated_at": "2026-12-10T07:30:04Z"
}
```

#### `PATCH /api/v1/ingest/{ingest_id}`
Updates draft `title` and/or `summary` prior to confirmation (optimistic concurrency via `review_revision`).
- **Request**: `{ "review_revision": 1, "title"?: string, "summary"?: string }`
- **Response**: `200 OK` updated `IngestDraftDTO`, or `409 Conflict` with `{ "detail": "...", "latest_draft": IngestDraftDTO }`.

#### `POST /api/v1/ingest/{ingest_id}/confirm`
Confirms review and resolves any mandatory conflicts (`>= 0.90` similarity or deterministic exact hash duplicate) under `pg_advisory_xact_lock`.
- **Request**: `{ "review_revision": 1, "title"?: string, "summary"?: string, "resolutions"?: [{ "conflict_id": string, "action": "KEEP_BOTH"|"REPLACE_EXISTING"|"MERGE"|"DISCARD_NEW" }] }`
- **Responses**:
  - `202 Accepted` `IngestDraftDTO` (`status: "INDEXING"`, proceeding to Qdrant + atomic PG swap -> `"INDEXED"`).
  - `200 OK` `IngestDraftDTO` (`status: "AWAITING_REVIEW"` if `MERGE` produced a merged draft for final review, OR `status: "DISCARDED"` if `DISCARD_NEW`).
  - `409 Conflict` (stale `review_revision` or newly discovered mandatory conflict from pre-publish recheck, returning `latest_draft`).

#### `POST /api/v1/ingest/{ingest_id}/discard` & `POST /api/v1/ingest/{ingest_id}/retry`
- `POST /api/v1/ingest/{ingest_id}/discard` `{ "review_revision"?: number }` -> `200 OK` `{ "ingest_id": string, "status": "DISCARDED" }`.
- `POST /api/v1/ingest/{ingest_id}/retry` -> `202 Accepted` `IngestDraftDTO` (`status: "QUEUED"`).

---

### 1.2 Memories, Source Downloads & Search

| Method & Path | Query / Body | Response | Notes |
| :--- | :--- | :--- | :--- |
| `GET /api/v1/memories` | `?q=&limit=&offset=` | `200 OK` `{ "items": MemorySummaryDTO[], "total": number }` | Lists `INDEXED` workspace memories for the authenticated user. |
| `GET /api/v1/memories/{item_id}` | — | `200 OK` `MemoryDetailDTO` | Includes `sources[]`, `chunks_count`, `version_number`, `topics`, `entities`, `claims`, `extracted_text`. |
| `DELETE /api/v1/memories/{item_id}` | — | `200 OK` `{ "item_id": string, "status": "DELETED" }` | Soft-deletes in PG, purges Qdrant vectors, cleans up `wikime_uploads_data` files. |
| `GET /api/v1/memories/{item_id}/sources/{source_id}` | — | `200 OK` Binary file stream | Authenticated `FileResponse` / stream with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`. |
| `GET /api/v1/memories/{item_id}/evidence/{evidence_id}` | `?version_id=&source_revision_id=` | `200 OK` `EvidenceInspectionResponse` | UUID-only authorized evidence excerpt, revision/date, `source_spans`, and assertion inspection (`400 INVALID_EVIDENCE_ID` on path/non-UUID, `404 EVIDENCE_UNAVAILABLE` if deleted/inaccessible). |
| `GET /api/v1/search` | `?q=&category=all\|memories\|chats&limit=20` | `200 OK` `{ "results": SearchResultDTO[], "total": number }` | Unified search across saved memories (PG FTS + optional `/internal/v1/search/semantic`) and chats. |

---

### 1.3 Conflicts & Dead Reports

- **`GET /api/v1/conflicts`** -> `200 OK` `{ "conflicts": ConflictRecordDTO[] }` (active pending conflicts requiring mandatory resolution, `similarity_score >= 0.90` or `EXACT_HASH_DUPLICATE`).
- **`POST /api/v1/conflicts/{conflict_id}/resolve`**:
  - **Request**: `{ "action": "KEEP_BOTH" | "REPLACE_EXISTING" | "MERGE" | "DISCARD_NEW", "review_revision"?: number }`
  - **Response**: `200 OK` `{ "conflict_id": string, "status": string, "ingest_id": string, "draft": IngestDraftDTO }`
- **`GET /api/v1/dead-reports`**:
  - Kept backward-compatible: returns failed ingest extractions (`ingest_drafts` where `status = 'FAILED'`) if any exist, or an honest empty list `[]` otherwise.

---

### 1.4 Conversational Grounded Chat SSE & Conversations

#### `POST /api/v1/chat`
- **Headers**: `Authorization: Bearer <token>`, `Content-Type: application/json`, `Accept: text/event-stream`
- **Request Body**:
  ```json
  {
    "conversation_id": "conv_optional_uuid",
    "query": "How does WikiMe serialize memory publication?",
    "client_request_id": "req_optional_uuid",
    "temporary": false,
    "think_mode": false
  }
  ```
- **Response**: `200 OK` (`text/event-stream`) emitting:
  | Event Name | Description |
  | :--- | :--- |
  | `status` | Pipeline progress status (`"Retrieving saved knowledge..."`, `"Reranking passages..."`, `"Generating answer..."`). |
  | `token` | Incremental answer token chunk (`{"token": string}`). |
  | `citation` | Verified source passage citation grounded in PostgreSQL (`item_id`, `title`, `source_filename`, `chunk_index`, `excerpt`, `score`). |
  | `no_answer` | Emitted when no saved memory supports the query (`"Nothing found in your saved knowledge."`). |
  | `error` | Real provider or internal error (`{"code": string, "message": string, "retryable": boolean}`). |
  | `done` | Terminal event with `conversation_id` and `message_id` (`{"conversation_id": string|null, "message_id": string|null, "finish_reason": string}`). |

#### Conversation Management
- `GET /api/v1/conversations` -> Lists persisted conversations for the authenticated user & workspace.
- `GET /api/v1/conversations/{conversation_id}` -> Returns conversation metadata and ordered `conversation_messages` with citations.
- `DELETE /api/v1/conversations/{conversation_id}` -> Soft-deletes conversation history.

---

### 1.5 Health Probe (`GET /healthz`)

- `GET /healthz` -> FastAPI & PostgreSQL health probe (`{"status": "ok", "database": "ok"}`).

---

### 1.6 V1_049 Chat Capabilities, Model Preferences, Canonical Chat IDs & Public Ingest Projection

- **`GET /api/v1/chat/capabilities`** (authenticated): Returns enabled NVIDIA model profiles (`everyday`: `"Nemotron 3.5 Lightning 30B"`, `reasoning`: `"Nemotron 3.5 Super VL 120B"`), effort levels (`low`, `medium`, `high`), and upload limits/allowed extensions (`47` text/code/document extensions + `Dockerfile`, `Makefile`).
- **`PATCH /api/v1/auth/preferences`** & `UserSummary`: Persists `preferred_model_profile`, `preferred_effort_everyday`, and `preferred_effort_reasoning` per user.
- **`POST /api/v1/chat`**: Accepts optional `model_profile` (`everyday | reasoning`), `effort` (`low | medium | high`, falling back to `think_mode` when omitted), and either UUID or 32-char lowercase hex `conversation_id`. Uses `IdempotencyRepository` (`scope="chat_start"`) for first-request conversation creation safety, emits `conversation` immediately (`{conversation_id, chat_id, request_id}`), emits `intent` (`{intent, response_mode, show_progress}`), supports `save_proposal` (`{request_id, text}`), and includes effective `model_profile`/`effort`/`effective_model` in `done`.
- **`POST /api/v1/ingest` & `GET /api/v1/ingest` / `GET /api/v1/conversations/{chat_ref}`**:
  - `POST /api/v1/ingest` accepts optional `conversation_id` (UUID or 32-hex) and `chat_origin` (`bool`) to associate chat-origin uploads atomically with a conversation timeline entry while keeping Quick Capture/triage unassociated.
  - `IngestSubmitResponse` & `IngestDraftDTO` expose server-projected `display_stage` (`Parsing | Review | Saving | Done | Could not finish | Discarded`), `display_message`, `can_review`, `can_retry`, `conversation_id`, and `chat_id`.
  - `GET /api/v1/conversations/{chat_ref}` accepts UUID or 32-hex `chat_id` and includes conversation-scoped `ingests[]`.

---

### 1.6 Authentication, Signup & OAuth Endpoints (`/api/v1/auth/*`)

All session-issuing endpoints (`login`, `refresh`, `signup/verify`, `oauth/exchange`) set `Set-Cookie: wikime_refresh=<OPAQUE_TOKEN>; HttpOnly; SameSite=Lax; Path=/api/v1/auth` (`Secure` per `COOKIE_SECURE`) and return the shared `TokenResponse` contract:

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer",
  "expires_in": 900,
  "user": {
    "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "email": "user@example.com",
    "display_name": "Man37",
    "is_active": true
  },
  "workspace": {
    "id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "name": "Personal Workspace",
    "role": "OWNER"
  }
}
```

| Method & Path | Auth | Request Summary | Success Response | Error Codes |
| :--- | :--- | :--- | :--- | :--- |
| `GET /api/v1/auth/capabilities` | Public | Nonsecret auth provider & email signup availability probe | `200 OK` `{"email_signup": {"enabled": bool}, "oauth": {"google": {"enabled": bool}, "github": {"enabled": bool}}}` | — |
| `POST /api/v1/auth/login` | Public | `{ email, password }` (constant-time dummy Argon2id check for unknown/passwordless users) | `200 OK` `TokenResponse` + `wikime_refresh` cookie | `401 INVALID_CREDENTIALS`, `429` (`Retry-After` on 5-attempt lockout) |
| `POST /api/v1/auth/refresh` | `wikime_refresh` cookie | Rotates `wikime_refresh` cookie & `refresh_sessions` row; revokes entire `family_id` on token reuse | `200 OK` `TokenResponse` + rotated `wikime_refresh` cookie | `401` missing/expired/reused refresh session |
| `POST /api/v1/auth/logout` | Cookie / Bearer | Revokes `refresh_sessions` row and clears `wikime_refresh` cookie (`Max-Age=0`) | `200 OK` `{ "status": "logged_out" }` | — |
| `GET /api/v1/auth/me` | Bearer JWT | — | `200 OK` `{ user, workspace }` | `401` invalid/expired Bearer token |
| `POST /api/v1/auth/signup/start` | Public | `{ display_name, email, password (>=8 chars) }` -> transactional `signup_challenges` persistence + 6-digit OTP via Resend (`WikiMe <no-reply@wikime.dev>` / `RESEND_FROM_EMAIL`, idempotency key) | `200 OK` `{ status: "verification_required", email, expires_in: 600, resend_cooldown_seconds: 60 }` | `409 EMAIL_ALREADY_EXISTS`, `429` daily cap, `503 EMAIL_DELIVERY_FAILED` |
| `POST /api/v1/auth/signup/resend` | Public | `{ email }` -> dispatches fresh OTP via `WikiMe <no-reply@wikime.dev>` (`RESEND_FROM_EMAIL`) and rotates challenge only on confirmed send | `200 OK` generic verification metadata | `429 RESEND_COOLDOWN` (60s) / daily cap, `503 EMAIL_DELIVERY_FAILED` |
| `POST /api/v1/auth/signup/verify` | Public | `{ email, otp }` -> atomic `FOR UPDATE` check, creates `users` + org/workspace + `user_credentials`, enqueues `welcome:{user_id}` in `email_outbox` for `wikime-outbox-worker` | `200 OK` `TokenResponse` + `wikime_refresh` cookie | `400 OTP_INVALID`, `400 OTP_EXPIRED` (10m), `429 OTP_MAX_ATTEMPTS` |
| `GET /api/v1/auth/oauth/{provider}/start` | Public | `provider` in `google \| github`; sets `HttpOnly` `wikime_oauth_state` cookie, stores PKCE (`S256`) + `nonce` in `oauth_states` | `302 Found` redirect to Google or GitHub | `400` unsupported provider |
| `POST /api/v1/auth/oauth/{provider}/link/start` | Bearer JWT | Binds `oauth_states` (`intent = 'link'`) to authenticated `user_id` & sets `wikime_oauth_state` cookie | `200 OK` `{ authorization_url }` | `401`, `400` |
| `GET /api/v1/auth/oauth/{provider}/callback` (and `/link/callback`) | Public | Validates state + `wikime_oauth_state` cookie, verifies ID token / verified email; refuses auto-link on email collision | `302 Found` to `{PUBLIC_WEB_URL}/auth/callback?code=...` | Redirect query `error` (`email_collision`, `invalid_state`, `provider_error`, `already_linked`) |
| `POST /api/v1/auth/oauth/exchange` | Public | `{ code }` -> consumes 60s one-use `auth_exchange_codes` row | `200 OK` `TokenResponse` + `wikime_refresh` cookie | `400` / `401` invalid, expired, or consumed code |
| `GET /api/v1/auth/identities` | Bearer JWT | — | `200 OK` `{ identities, has_password, can_unlink }` | `401` |
| `DELETE /api/v1/auth/identities/{provider}` | Bearer JWT | Unlinks `google` or `github` when another sign-in method exists | `200 OK` updated identities payload | `400 LAST_SIGN_IN_METHOD`, `404` |

### 1.7 Transactional Email Outbox Worker (`wikime-outbox-worker`)

Welcome emails queued into `email_outbox` (`welcome:{user_id}`) are processed asynchronously by `wikime-outbox-worker` (`python -m app.auth.worker`) using `FOR UPDATE SKIP LOCKED`, lease recovery, bounded exponential backoff, and 24h Resend idempotency reconciliation.

---

## 1.8 V1_053 Multi-Source Batch, Unit Review & Knowledge-First Chat Contracts

- **Multi-source / partial-tolerant ingestion (`POST /api/v1/ingest`):** Multipart requests accept boolean form fields `multi_source_batch` and `allow_partial`. When either is enabled, the endpoint creates an `ingest_batches` row with one independent draft and `INGEST_SOURCE_INDEX` job per source (never concatenating sibling files) and returns `IngestBatchSubmitResponse` (`batch_id`, `items[]`, `rejected_files[]`). Oversized form text parts fail with HTTP `413` (`code: "TEXT_TOO_LARGE"`).
- **Draft unit inspection & review decisions:**
  - `GET /api/v1/ingest/{ingest_id}/units` (`?publication_state=&limit=50&offset=0`) -> `200 OK` `UnitListResponse` listing source-linked `knowledge_units` for the draft.
  - `POST /api/v1/ingest/{ingest_id}/units/{unit_id}/decision` `{ "action": "confirm"|"reject"|"mark_not_personal"|"edit_correction", "corrected_text"?: string, "review_revision"?: number }` -> `200 OK` `UnitDecisionResponse`.
  - `GET /api/v1/ingest/{ingest_id}/assertions` remains available for backward compatibility and emits HTTP header `Deprecation: true`.
- **Editable draft tags (`PATCH /api/v1/ingest/{ingest_id}`):** Accepts optional `tags: string[]` alongside `review_revision`, `title`, `summary`, `topics`, `entities`, and `claims`.
- **Chat correlation & Knowledge-First metadata (`POST /api/v1/chat`):** Propagates `client_request_id` (and idempotent duplicate handling/replay) across the `conversation` and `done` SSE events, and reports `knowledge_status` (`supported`, `partial`, `none`, `general_fallback`, `search_degraded`) and `outside_notes: boolean` on `done` and persisted assistant message metadata.

---

## 2. PostgreSQL Job Queue (`knowledge_jobs`)

Replaces Redis lists in v1. Claimed atomically by `wikime-knowledge-worker` (`python -m app.knowledge.worker`) via `FOR UPDATE SKIP LOCKED`:

- **`PROCESS_UPLOAD`**: Extracts text in isolated subprocess, invokes `wikime-ai` structuring/chunking/embedding/overlap comparison, updates `ingest_drafts` to `AWAITING_REVIEW`.
- **`PUBLISH_MEMORY`**: Acquires `pg_advisory_xact_lock`, rechecks overlaps, upserts deterministic UUIDv5 vectors to Qdrant `wikime_memories_v1_2048`, swaps `items.current_version_id`, cleans up superseded vectors, transitions draft to `INDEXED`.
- **`REBUILD_VECTORS`**: Deterministically re-embeds and upserts Qdrant vectors from PostgreSQL `items` / `item_versions` / `memory_chunks`.
- **`CLEANUP_EXPIRED_DRAFTS`**: Purges expired (`7-day`) unconfirmed drafts and raw files from `wikime_uploads_data`.

---

## 3. Internal HTTP Contracts with `wikime-ai` (`:8080`)

All `/internal/v1/*` requests include `X-Internal-Service-Token: <AI_INTERNAL_TOKEN>`:

- `GET /healthz` -> Returns `200` when `wikime-ai` is ready.
- `POST /internal/v1/rag/stream` -> Streams `status`, `clarification` (`{request_id, question, options?}` -> `done` `finish_reason="clarification"` when enabled, stored on persistent assistant turns via `retrieval_metadata.interaction_kind="clarification"` and kept in browser memory for `temporary=true` with sanitized `history` continuation), post-verification `token`, `citation`, `no_answer`, distinct `error` codes (`KNOWLEDGE_CHANGED`, `VERIFICATION_FAILED`, `PROVIDER_UNAVAILABLE`, `RETRIEVAL_FAILED`, `GENERATION_INCOMPLETE` preserved across replay), and `done` (carrying `snapshot_disclaimer`, `delivery_status`, and atomic `claim_evidence_map` persistence) SSE frames for `/api/v1/chat`.
- `POST /internal/v1/ingest/recheck` -> Re-embeds edited/confirming summary (`2048`-dim), checks Qdrant against memories indexed since `analyzed_at`, runs `CONFLICT_MODEL` if similarity `>= 0.90`.
- `POST /internal/v1/conflicts/merge-draft` -> Generates merged `title`, `summary`, `topics`, `entities`, `claims`, and `merged_text` for `AWAITING_REVIEW` confirmation.
- `POST /internal/v1/search/semantic` -> Optional semantic query embedding + Qdrant vector hits for `/api/v1/search`.

*(gRPC `MediaExtractor.proto` / `AIService.proto` and Redis key topologies are deferred for later evaluation and not used in v1.)*
