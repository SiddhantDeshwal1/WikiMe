# Interface & Contract Specifications: `wikime-backend`

This document defines all external network protocols, REST/SSE schemas, internal message queue envelopes, Redis data structures, and inter-service gRPC contracts governing `wikime-backend`.

---

## 1. Ingress HTTP & SSE Endpoints

All public endpoints reside under the `/api/v1` namespace and require a valid `HS256` Bearer Access JWT (`15m` default TTL, held strictly in browser memory) unless explicitly marked public or cookie-authenticated:

```http
Authorization: Bearer <JWT_ACCESS_TOKEN>
```

Long-lived session continuity uses an opaque CSPRNG refresh token stored as a SHA-256 `token_hash` in PostgreSQL `refresh_sessions` (with `family_id` rotation and reuse detection) and transmitted exclusively via the `HttpOnly; SameSite=Lax; Path=/api/v1/auth` cookie `wikime_refresh` (`Secure` controlled by `COOKIE_SECURE`).

### 1.1 `POST /api/v1/ingest`
Submits content (URL or manual text) into the knowledge capture pipeline.

- **Request Headers**:
  - `Content-Type: application/json`
  - `Authorization: Bearer <token>`
- **Request Body**:
  ```json
  {
    "source_url": "https://www.instagram.com/reel/C8xYz12345/?igsh=NzBmMjdhZWRiYQ==",
    "raw_text": null,
    "collection_id": "col_01h8x9p3q7"
  }
  ```
- **Responses**:
  - **`202 Accepted`** (URL enqueued for asynchronous extraction):
    ```json
    {
      "job_id": "job_01h8x9p3q7",
      "canonical_url": "https://www.instagram.com/reel/C8xYz12345/",
      "status": "queued",
      "enqueued_at": "2026-10-11T13:30:01Z"
    }
    ```
  - **`200 OK`** (URL already indexed; idempotency bypass triggered):
    ```json
    {
      "status": "already_indexed",
      "item_id": "itm_98a7f6c2",
      "canonical_url": "https://www.instagram.com/reel/C8xYz12345/",
      "message": "Resource is already present in your knowledge base."
    }
    ```
  - **`400 Bad Request`**: Neither `source_url` nor `raw_text` was provided.
  - **`401 Unauthorized`**: Missing or invalid authentication token.
  - **`429 Too Many Requests`**: Per-user rate limit exceeded.

---

### 1.2 `POST /api/v1/chat`
Conversational retrieval over personal memories with Server-Sent Events (SSE) streaming.

- **Request Headers**:
  - `Content-Type: application/json`
  - `Accept: text/event-stream`
  - `Authorization: Bearer <token>`
- **Request Body**:
  ```json
  {
    "session_id": "ses_01h8xa1b2c",
    "query": "What was the frontend component library I saved recently?",
    "workspace_id": "wsp_main_01"
  }
  ```
- **Response**: `200 OK` streaming chunks formatted as SSE:
  ```text
  event: token
  data: {"token": "You "}

  event: token
  data: {"token": "previously "}

  event: token
  data: {"token": "saved Shadcn UI."}

  event: citation
  data: {"source_url": "https://ui.shadcn.com", "title": "Shadcn UI Docs", "item_id": "itm_45a1"}

  event: done
  data: {"session_id": "ses_01h8xa1b2c", "finish_reason": "stop"}
  ```

- **SSE Event Types**:
  | Event Name | Payload Schema | Description |
  | :--- | :--- | :--- |
  | `token` | `{"token": string}` | Single text token from reasoning model. |
  | `citation` | `{"source_url": string, "title": string, "item_id": string}` | Verified grounding source citation. |
  | `confirm_action` | `{"action_id": string, "action_type": string, "target_id": string, "summary": string}` | Human-in-the-loop action handshake required. |
  | `error` | `{"code": string, "message": string}` | Stream-level error notification. |
  | `done` | `{"session_id": string, "finish_reason": string}` | Terminal event closing connection. |

---

### 1.3 `GET /api/v1/dead-reports`
Retrieves failed scraping and extraction records for user triage (Dead Reports Dashboard).

- **Query Parameters**:
  - `page`: integer (default: 1)
  - `limit`: integer (default: 20)
- **Response**: `200 OK`
  ```json
  {
    "total": 1,
    "page": 1,
    "limit": 20,
    "failed_items": [
      {
        "id": "dlq_01j7abc",
        "job_id": "job_01h8x9p3q7",
        "source_url": "https://example.com/private-post",
        "canonical_url": "https://example.com/private-post",
        "error_code": "RESOURCE_PRIVATE",
        "error_message": "Post requires authentication or has been deleted.",
        "failed_at": "2026-10-11T14:02:10Z",
        "retry_count": 3
      }
    ]
  }
  ```

---

### 1.4 `POST /api/v1/dead-reports/{id}/resolve`
Manually recovers a dead report by injecting user-pasted text/transcripts.

- **Request Body**:
  ```json
  {
    "manual_text": "Full text of the article or transcript copied manually by the user..."
  }
  ```
- **Response**: `200 OK`
  ```json
  {
    "status": "requeued",
    "item_id": "itm_01j7abc",
    "message": "Manual text received and routed to AI structuring pipeline."
  }
  ```

---

### 1.5 `GET /api/v1/conflicts`
Retrieves memories flagged with semantic contradictions (`status: "PENDING_CONFLICT_RESOLUTION"`).

- **Response**: `200 OK`
  ```json
  {
    "conflicts": [
      {
        "conflict_id": "cfl_01h9y",
        "new_item_id": "itm_new_02",
        "existing_item_id": "itm_old_01",
        "new_statement": "Daily standup is at 10:00 AM PST.",
        "existing_statement": "Daily standup is at 9:00 AM PST.",
        "detected_at": "2026-10-12T09:15:00Z"
      }
    ]
  }
  ```

---

### 1.6 `POST /api/v1/conflicts/{id}/resolve`
Applies a conflict resolution action to reconcile conflicting knowledge.

- **Request Body**:
  ```json
  {
    "resolution_strategy": "OVERWRITE_OLD",
    "custom_synthesis": null
  }
  ```
  *(Allowed strategies: `OVERWRITE_OLD`, `STORE_DUPLICATE`, `SYNTHESIZE_MERGE`, `DISCARD_NEW`)*
- **Response**: `200 OK`
  ```json
  {
    "status": "resolved",
    "conflict_id": "cfl_01h9y",
    "strategy_applied": "OVERWRITE_OLD"
  }
  ```

---

### 1.7 `POST /api/v1/actions/{id}/confirm`
Executes an authorized destructive tool action (e.g., `delete_memory`) initiated via chat.

- **Request Body**:
  ```json
  {
    "confirmed": true
  }
  ```
- **Response**: `200 OK`
  ```json
  {
    "status": "executed",
    "action_id": "act_88f912c3",
    "action_type": "delete_memory",
    "target_id": "itm_45a1"
  }
  ```

---

### 1.8 `GET /api/v1/health`
Kubernetes liveness and readiness health probe.

- **Response**: `200 OK`
  ```json
  {
    "status": "healthy",
    "timestamp": "2026-10-11T13:30:00Z",
    "services": {
      "database": "connected",
      "redis": "connected",
      "extractor_grpc": "ready",
      "ai_grpc": "ready"
    }
  }
  ```

---

### 1.9 Authentication, Signup & OAuth Endpoints (`/api/v1/auth/*`)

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
| `POST /api/v1/auth/signup/start` | Public | `{ display_name, email, password (>=8 chars) }` -> transactional `signup_challenges` persistence + 6-digit OTP via Resend (`WikiMe <no-reply@wikime.dev>` / `RESEND_FROM_EMAIL`, idempotency key); OTP never reaches user without valid DB challenge | `200 OK` `{ status: "verification_required", email, expires_in: 600, resend_cooldown_seconds: 60 }` | `409 EMAIL_ALREADY_EXISTS`, `429` daily cap, `503 EMAIL_DELIVERY_FAILED` (leaves no usable OTP challenge) |
| `POST /api/v1/auth/signup/resend` | Public | `{ email }` -> dispatches fresh OTP via `WikiMe <no-reply@wikime.dev>` (`RESEND_FROM_EMAIL`) and rotates challenge only on confirmed send (failed resend never invalidates existing active valid code); generic `200` if no pending challenge exists | `200 OK` generic verification metadata | `429 RESEND_COOLDOWN` (60s) / daily cap, `503 EMAIL_DELIVERY_FAILED` |
| `POST /api/v1/auth/signup/verify` | Public | `{ email, otp }` -> atomic `FOR UPDATE` check, creates `users` + org/workspace + `user_credentials`, enqueues `welcome:{user_id}` in `email_outbox` for `wikime-outbox-worker` (`WikiMe <welcome-no-reply@wikime.dev>` / `RESEND_WELCOME_FROM_EMAIL`) | `200 OK` `TokenResponse` + `wikime_refresh` cookie | `400 OTP_INVALID`, `400 OTP_EXPIRED` (10m), `429 OTP_MAX_ATTEMPTS` (5 attempts) |
| `GET /api/v1/auth/oauth/{provider}/start` | Public | `provider` in `google \| github`; sets `HttpOnly` `wikime_oauth_state` cookie, stores PKCE (`S256`) + `nonce` in `oauth_states` | `302 Found` redirect to Google (`openid email profile`) or GitHub (`read:user user:email`) | `400` unsupported provider |
| `POST /api/v1/auth/oauth/{provider}/link/start` | Bearer JWT | Binds `oauth_states` (`intent = 'link'`) to authenticated `user_id` & sets `wikime_oauth_state` cookie | `200 OK` `{ authorization_url }` | `401`, `400` |
| `GET /api/v1/auth/oauth/{provider}/callback` (and `/link/callback`) | Public | Validates state + `wikime_oauth_state` cookie, verifies Google RS256 ID token + `email_verified` or GitHub `/user` numeric ID + `/user/emails` verified email; refuses auto-link on email collision | `302 Found` to `{PUBLIC_WEB_URL}/auth/callback?code=<60s_one_use_code>&provider=...&intent=...` (or `?error=email_collision...`) | Redirect query `error` (`email_collision`, `invalid_state`, `provider_error`, `already_linked`) |
| `POST /api/v1/auth/oauth/exchange` | Public | `{ code }` -> consumes 60s one-use `auth_exchange_codes` row | `200 OK` `TokenResponse` + `wikime_refresh` cookie | `400` / `401` invalid, expired, or consumed code |
| `GET /api/v1/auth/identities` | Bearer JWT | — | `200 OK` `{ identities, has_password, can_unlink }` | `401` |
| `DELETE /api/v1/auth/identities/{provider}` | Bearer JWT | Unlinks `google` or `github` when another sign-in method exists | `200 OK` updated identities payload | `400 LAST_SIGN_IN_METHOD`, `404` |

### 1.10 Transactional Email Outbox Worker (`wikime-outbox-worker`)

Welcome emails queued into `email_outbox` (`welcome:{user_id}`) are processed asynchronously by the dedicated `wikime-outbox-worker` process (`python -m app.auth.worker`) using `RESEND_WELCOME_FROM_EMAIL` (`WikiMe <welcome-no-reply@wikime.dev>`):

- **Atomic Multi-Instance Claim:** Polls due rows via `idx_email_outbox_worker_due` and claims batches atomically using `FOR UPDATE SKIP LOCKED`, recording `claim_owner`, `claimed_at`, and `lease_expires_at`.
- **Lease Recovery:** Stale `'sending'` rows whose `lease_expires_at` has elapsed are automatically reclaimed by healthy worker instances.
- **Accepted vs. Confirmed Delivery:** Initial Resend API acceptance records `resend_message_id`, `accepted_at`, `provider_delivery_status`, `last_event_type`, and status `'accepted'`; confirmed inbox delivery transitions to `'delivered'` (`delivered_at`).
- **Bounded Exponential Backoff & Dead-Lettering:** Transient send failures schedule `next_attempt_at` with bounded exponential backoff (`delivery_status = 'failed'`) and move permanently exhausted entries to `'dead_letter'`.
- **24-Hour Idempotency Reconciliation:** Tracks `idempotency_window_expires_at` (24h Resend idempotency window) and transitions overdue/unresolved rows to `'needs_reconciliation'` instead of issuing duplicate un-idempotent sends.

---

## 2. Internal Message Queue Schemas

### 2.1 Ingestion Job Message (`QueueJobMessage`)
Pushed to Redis `media-ingestion-queue`:

```json
{
  "job_id": "job_01h8x9p3q7",
  "user_id": "usr_98a7f6c2",
  "org_id": "org_default",
  "workspace_id": "wsp_personal",
  "collection_id": "col_01h8x9p3q7",
  "payload": {
    "source_url": "https://www.instagram.com/reel/C8xYz12345/?igsh=NzBmMjdhZWRiYQ==",
    "canonical_url": "https://www.instagram.com/reel/C8xYz12345/",
    "raw_text": null,
    "content_type": "url"
  },
  "retry_count": 0,
  "max_retries": 3,
  "enqueued_at": "2026-10-11T13:30:01Z"
}
```

### 2.2 Dead-Letter Queue Message (`DLQJobMessage`)
Pushed to Redis `dlq-failed-ingestion` upon failure:

```json
{
  "dlq_id": "dlq_01h8z7a9b0",
  "original_job": {
    "job_id": "job_01h8x9p3q7",
    "user_id": "usr_98a7f6c2",
    "canonical_url": "https://www.instagram.com/reel/C8xYz12345/"
  },
  "error_code": "RESOURCE_PRIVATE",
  "error_message": "HTTP 403 Forbidden: Account is private.",
  "failed_at": "2026-10-11T13:32:15Z",
  "retry_attempts": 3
}
```

### 2.3 Cryptographic Audit Event Message (`AuditEventMessage`)
Pushed to Redis `audit-events-queue`:

```json
{
  "event_id": "aud_01j7k9m2",
  "timestamp": "2026-10-11T13:30:01Z",
  "org_id": "org_enterprise_01",
  "workspace_id": "wsp_engineering",
  "user_id": "usr_98a7f6c2",
  "action": "MEMORY_DELETED",
  "resource_type": "memory_item",
  "resource_id": "itm_45a1",
  "client_ip": "198.51.100.42",
  "prev_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "record_hash": "a591a6d40bf420404a011733cfb7b190d62c65bf0bcda32b57b277d9ad9f146e"
}
```

---

## 3. Redis Key Topology & Data Structures

| Key Pattern | Redis Type | TTL | Purpose |
| :--- | :--- | :--- | :--- |
| `chat:history:{uid}:{sid}` | `LIST` | 86,400s (24h) | Sliding window storing last 5 conversation turns (10 items max, managed via `LTRIM`). |
| `rate_limit:{uid}:{endpoint}` | `STRING` | 60s | Token-bucket sliding counter for per-user request throttling. |
| `idempotency:lock:{url_hash}` | `STRING` | 30s | Distributed mutex lock ensuring zero duplicate in-flight enqueues (`SET NX EX 30`). |
| `media-ingestion-queue` | `LIST` | None (Persistent) | FIFO queue for incoming ingestion tasks consumed by worker dispatchers. |
| `dlq-failed-ingestion` | `LIST` | None (Persistent) | Queue holding failed ingestion tasks for dead report triage. |
| `audit-events-queue` | `LIST` | None (Persistent) | Asynchronous buffer for security audit log events. |

---

## 4. Inter-Service gRPC Contracts

### 4.1 Interface to `wikime-extractor` (`MediaExtractor.proto`)

`wikime-backend` acts as the gRPC client invoking format-specific extraction workers:

```protobuf
syntax = "proto3";

package ebrain.extractor;

service MediaExtractor {
  // Extracts clean text, transcript, and metadata from a target URL
  rpc ExtractMedia (MediaExtractRequest) returns (MediaExtractResponse);
}

message MediaExtractRequest {
  string job_id = 1;
  string user_id = 2;
  string source_url = 3;
  int32 retry_count = 4;
}

message MediaMetadata {
  string author = 1;
  string platform = 2; // "youtube", "instagram", "tiktok", "web"
  string raw_title = 3;
  int64 duration_seconds = 4;
  string published_timestamp = 5;
}

message MediaExtractResponse {
  string job_id = 1;
  bool success = 2;
  string extracted_text = 3; // Full transcript or clean markdown
  MediaMetadata metadata = 4;
  string error_code = 5;     // E.g., "RATE_LIMITED", "RESOURCE_PRIVATE", "UNREACHABLE"
  string error_message = 6;
}
```

---

### 4.2 Interface to `wikime-ai` (`AIService.proto`)

`wikime-backend` acts as the gRPC client invoking cognitive structuring, intent routing, and conversational streaming:

```protobuf
syntax = "proto3";

package ebrain.ai;

service AIService {
  // Conversational streaming pipeline with RAG retrieval
  rpc StreamChat (ChatQueryRequest) returns (stream ChatStreamChunk);

  // Directly structures manual text or scraped transcripts
  rpc StructureDocument (StructureRequest) returns (StructureResponse);
}

message ChatMessage {
  string role = 1;    // "user" or "assistant"
  string content = 2;
}

message ChatQueryRequest {
  string session_id = 1;
  string user_id = 2;
  string org_id = 3;
  string workspace_id = 4;
  string user_query = 5;
  repeated ChatMessage history = 6;
}

message ToolCallDirective {
  string tool_name = 1; // "delete_memory"
  string action_id = 2;
  string target_id = 3;
  string confirmation_prompt = 4;
}

message ChatStreamChunk {
  oneof payload {
    string token = 1;
    string citation_json = 2;
    ToolCallDirective tool_call = 3;
    string finish_reason = 4;
  }
}

message StructureRequest {
  string item_id = 1;
  string user_id = 2;
  string raw_text = 3;
  string canonical_url = 4;
}

message StructureResponse {
  string item_id = 1;
  string title = 2;
  string summary = 3;
  repeated string key_entities = 4;
  string primary_topic = 5;
}
```
