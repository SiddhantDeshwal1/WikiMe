# API Contracts & Schemas: `wikime-web`

## Additive v2 DTOs (`V1_044` Phase 5) & baseline contracts

See the [canonical design](../../../docs/architecture/text-knowledge-design.md). Under `V1_044` Phase 5, `lib/{constants,dtos,apiClient}.ts`, `hooks/useIngest.ts`, and `components/ingest/IngestReviewCard.tsx` now support additive `IngestDraftDTO` inspection fields (`source_revision_id`, `analysis_status`, `assertion_previews`, `extraction_warnings`, `expires_at`), paginated assertion/excerpt fetching (`GET /api/v1/ingest/{id}/assertions`), explicit draft/memory correction helpers (`POST /api/v1/ingest/{id}/corrections`, `POST /api/v1/memories/{id}/corrections`), and `target_scope` resolution options. The backend resolves Unicode source excerpts; do not interpret Python code-point offsets directly as JavaScript UTF-16 offsets. Chat citation spans and `clarification` / verification SSE stages remain pending (`Phases 7–11`). **Baseline contracts below remain default until rollout.**

**Client-to-Gateway API Specifications & Data Transfer Objects**

This document specifies the Data Transfer Objects (DTOs), REST protocols, and Server-Sent Events (SSE) contracts consumed by `wikime-web` when communicating with `wikime-backend` (`/api/v1/*`).

---

## 1. Global Gateway Conventions

- **Base URL**: Set by `NEXT_PUBLIC_API_GATEWAY_URL` (same-origin `/api/v1/*` via Caddy in production).
- **Authentication**:
  - Short-lived `HS256` Access JWT (`15m` default) passed via `Authorization: Bearer <access_token>` and held strictly in JavaScript memory (`stores/authStore.ts`).
  - Opaque CSPRNG refresh cookie `wikime_refresh` (`HttpOnly; SameSite=Lax; Path=/api/v1/auth`) transmitted via `credentials: "include"`.
- **Context Headers**:
  - `X-Workspace-Id`: UUID of the active workspace.
  - `X-Org-Id`: UUID of the active organization.
  - `X-Request-Id`: Client-generated UUID for tracing.

---

## 2. Data Transfer Objects (DTOs)

### 2.1 Bounded Ingestion & Draft Review DTOs (`/api/v1/ingest*`)

```typescript
export type IngestStatus =
  | "QUEUED"
  | "EXTRACTING"
  | "ANALYZING"
  | "AWAITING_REVIEW"
  | "INDEXING"
  | "INDEXED"
  | "DISCARDED"
  | "FAILED";

export interface IngestQueuedResponseDTO {
  ingest_id: string;
  job_id: string;
  status: "QUEUED";
  review_revision: number;
  message: string; // "Upload received—processing."
}

export interface UploadSourceDTO {
  source_id: string;
  original_filename: string | null;
  detected_mime: string | null;
  byte_size: number;
  char_count: number;
}

export interface OverlapWarningDTO {
  kind: "SIMILARITY_OVERLAP";
  similarity_score: number; // 0.80 .. < 0.90
  existing_item_id: string;
  existing_title: string;
}

export type ConflictAction = "KEEP_BOTH" | "REPLACE_EXISTING" | "MERGE" | "DISCARD_NEW";

export interface ConflictRecordDTO {
  conflict_id: string;
  ingest_id: string;
  existing_item_id: string;
  existing_title: string;
  existing_summary: string;
  conflict_scope: "upload_review" | "publish_recheck";
  match_kind: string; // e.g., "EXACT_HASH_DUPLICATE" | "HIGH_SIMILARITY"
  similarity_score: number; // >= 0.90 or exact hash
  requires_resolution: boolean;
  claim_comparison: {
    summary_comparison?: string;
    overlapping_claims?: string[];
    contradicting_claims?: Array<{ existing: string; incoming: string }>;
    complementary_claims?: string[];
    recommended_action?: ConflictAction;
  };
  resolution_status: "PENDING" | "RESOLVED" | "SUPERSEDED_BY_EDIT" | "DISCARDED";
  resolution_action: ConflictAction | null;
}

export interface IngestDraftDTO {
  ingest_id: string;
  status: IngestStatus;
  review_revision: number;
  title: string | null;
  summary: string | null;
  topics: string[];
  entities: string[];
  claims: string[];
  sources: UploadSourceDTO[];
  extracted_text_preview: string | null;
  warnings: OverlapWarningDTO[];
  conflicts: ConflictRecordDTO[];
  failure: {
    stage: string | null;
    code: string | null;
    message: string | null;
    retryable: boolean;
  } | null;
  created_at: string;
  updated_at: string;
}
```

### 2.2 Memories, Search & Conversations DTOs

```typescript
export interface MemorySummaryDTO {
  item_id: string;
  title: string;
  summary: string;
  source_kind: string;
  lifecycle_status: string;
  updated_at: string;
}

export interface MemoryDetailDTO extends MemorySummaryDTO {
  version_number: number;
  topics: string[];
  entities: string[];
  claims: string[];
  extracted_text: string;
  chunks_count: number;
  sources: UploadSourceDTO[];
}

export interface SearchResultDTO {
  kind: "memory" | "chat";
  id: string;
  title: string;
  snippet: string;
  score: number;
  updated_at: string;
}

export interface ChatRequestDTO {
  conversation_id?: string | null;
  query: string;
  client_request_id?: string;
  temporary?: boolean;
  think_mode?: boolean;
}

export interface CitationItemDTO {
  item_id: string;
  title: string;
  source_filename: string | null;
  source_id: string | null;
  chunk_index: number;
  excerpt: string;
  score: number;
}
```

### 2.3 Authentication, Signup & OAuth DTOs

```typescript
export type OAuthProvider = "google" | "github";
export type OAuthIntent = "authenticate" | "link";

export interface AuthUserDTO {
  id: string;
  email: string;
  display_name: string;
  is_active: boolean;
}

export interface AuthWorkspaceDTO {
  id: string;
  org_id: string;
  name: string;
  role: "OWNER" | "ADMIN" | "EDITOR" | "VIEWER";
}

export interface TokenResponseDTO {
  access_token: string;
  token_type: "bearer";
  expires_in: number; // 900 seconds (15m default)
  user: AuthUserDTO;
  workspace: AuthWorkspaceDTO;
}

export interface SignupStartPayloadDTO {
  display_name: string;
  email: string;
  password: string;
}

export interface SignupChallengeResponseDTO {
  status: "verification_required";
  email: string;
  expires_in: number;
  resend_cooldown_seconds: number;
}

export interface SignupResendPayloadDTO {
  email: string;
}

export interface SignupVerifyPayloadDTO {
  email: string;
  otp: string;
}

export interface OAuthLinkStartResponseDTO {
  authorization_url: string;
}

export interface OAuthExchangePayloadDTO {
  code: string;
}

export interface ConnectedIdentityDTO {
  provider: OAuthProvider;
  provider_email: string | null;
  created_at: string;
}

export interface IdentitiesResponseDTO {
  has_password: boolean;
  can_unlink: boolean;
  identities: ConnectedIdentityDTO[];
}

export interface AuthCapabilitiesDTO {
  email_signup: { enabled: boolean };
  oauth: {
    google: { enabled: boolean };
    github: { enabled: boolean };
  };
}
```

---

## 3. Endpoints & Protocol Specifications

### 3.1 Ingestion & Draft Review (`/api/v1/ingest*`)

- **`POST /api/v1/ingest`**: Web uploads send `multi_source_batch=true` and multipart `allow_partial=true`; text and each accepted file receive separate drafts. `202 Accepted` returns `{ batch_id, items: IngestSubmitResponseDTO[], rejected_files: RejectedFileDTO[] }`. The client wraps a legacy single-draft response for mixed-version rollout. Older clients without the flag retain the single-draft contract.
- **`GET /api/v1/ingest?status=active|failed|all`**: `200 OK` `{ items: IngestDraftDTO[] }`.
- **`GET /api/v1/ingest/{ingest_id}`**: `200 OK` `IngestDraftDTO`.
- **`PATCH /api/v1/ingest/{ingest_id}`**: `{ review_revision, title?, summary? }` -> `200 OK` `IngestDraftDTO` (or `409` with `latest_draft`).
- **`POST /api/v1/ingest/{ingest_id}/confirm`**: `{ review_revision, title?, summary?, resolutions?: [{ conflict_id, action }] }` -> `202` (`INDEXING` -> `INDEXED` `"Saved and searchable"`), `200` (`AWAITING_REVIEW` after `MERGE`, or `DISCARDED`), or `409` (`latest_draft`).
- **`POST /api/v1/ingest/{ingest_id}/discard`**: `{ review_revision? }` -> `200 OK` `{ ingest_id, status: "DISCARDED" }`.
- **`POST /api/v1/ingest/{ingest_id}/retry`**: `202 Accepted` `IngestDraftDTO` (`status: "QUEUED"`).

### 3.2 Conversational Chat Streaming (SSE) & Conversations

- **`POST /api/v1/chat`**: `ChatRequestDTO` (including optional `model_profile`, `effort`, and `history` for `temporary=true` browser-memory continuation) -> `200 OK` (`text/event-stream`) emitting:
  - `event: conversation` (`{ conversation_id, chat_id, request_id }`)
  - `event: intent` (`{ intent, response_mode, show_progress }`)
  - `event: status`
  - `event: save_proposal` (`{ request_id, text }`)
  - `event: clarification` (`ClarificationPromptDTO`: `{ request_id, question, options? }`, followed by `done` `finish_reason="clarification"` with zero answer tokens)
  - `event: token`
  - `event: citation`
  - `event: no_answer` (`"Nothing found in your saved knowledge."`)
  - `event: error`
  - `event: done` (unknown additive SSE events are ignored safely)
- **`GET /api/v1/chat/capabilities`**: Authenticated capability discovery (enabled NVIDIA model profiles, effort defaults, upload limits, and supported extensions/filenames including source code, Markdown, PDF, DOCX, `Dockerfile`, and `Makefile`).
- **`GET /api/v1/conversations`**, **`GET /api/v1/conversations/{chat_ref}`** (UUID or 32-hex `chat_id`, hydrating `messages` and `ingests`), **`DELETE /api/v1/conversations/{chat_ref}`**.

### 3.3 Conflicts, Memories, Search & Dead Reports

- **`GET /api/v1/conflicts`** -> `200 OK` `{ conflicts: ConflictRecordDTO[] }`.
- **`POST /api/v1/conflicts/{conflict_id}/resolve`** `{ action: ConflictAction, review_revision? }` -> `200 OK` `{ conflict_id, status, ingest_id, draft }`.
- **`GET /api/v1/memories?q=&limit=&offset=`** -> `200 OK` `{ items: MemorySummaryDTO[], total: number }`.
- **`GET /api/v1/memories/{item_id}`** -> `200 OK` `MemoryDetailDTO`.
- **`DELETE /api/v1/memories/{item_id}`** -> `200 OK` `{ item_id, status: "DELETED" }`.
- **`GET /api/v1/memories/{item_id}/sources/{source_id}`** -> Authenticated binary attachment download.
- **`GET /api/v1/memories/{item_id}/evidence/{evidence_id}`** (`?version_id=&source_revision_id=`) -> `200 OK` `EvidenceInspectionDTO` (authoritative excerpt, revision/date, `source_spans`, linked assertions; `404 EVIDENCE_UNAVAILABLE` when deleted/inaccessible).
- **`GET /api/v1/search?q=&category=all|memories|chats&limit=20`** -> `200 OK` `{ results: SearchResultDTO[], total: number }`.
- **`GET /api/v1/dead-reports`** -> Returns failed ingest extractions if any, or honest empty list `[]`.

### 3.4 Authentication, Email OTP Signup, OAuth & Connected Identities (`/api/v1/auth/*`)

All session-issuing routes (`login`, `refresh`, `signup/verify`, `oauth/exchange`) require `credentials: "include"`, set the `HttpOnly; SameSite=Lax; Path=/api/v1/auth` cookie `wikime_refresh`, and return `TokenResponseDTO`.

| Endpoint | Auth | Request Body | Success Response | Key Error States |
| :--- | :--- | :--- | :--- | :--- |
| `GET /api/v1/auth/capabilities` | Public | — | `200 OK` `AuthCapabilitiesDTO` | — |
| `POST /api/v1/auth/login` | Public | `{ email, password }` | `200 OK` `TokenResponseDTO` + `wikime_refresh` cookie | `401 INVALID_CREDENTIALS`, `429` (`Retry-After` on 5-attempt lockout) |
| `POST /api/v1/auth/refresh` | `wikime_refresh` cookie | — | `200 OK` `TokenResponseDTO` + rotated `wikime_refresh` cookie | `401` expired/missing/reused session |
| `POST /api/v1/auth/logout` | Cookie / Bearer | — | `200 OK` `{ "status": "logged_out" }` + cleared cookie | — |
| `GET /api/v1/auth/me` | Bearer JWT | — | `200 OK` `{ user: AuthUserDTO, workspace: AuthWorkspaceDTO }` | `401` |
| `POST /api/v1/auth/signup/start` | Public | `SignupStartPayloadDTO` | `200 OK` `SignupChallengeResponseDTO` | `409 EMAIL_ALREADY_EXISTS`, `429` daily cap, `503 EMAIL_DELIVERY_FAILED` |
| `POST /api/v1/auth/signup/resend` | Public | `SignupResendPayloadDTO` | `200 OK` `SignupChallengeResponseDTO` | `429 RESEND_COOLDOWN` / daily cap, `503 EMAIL_DELIVERY_FAILED` |
| `POST /api/v1/auth/signup/verify` | Public | `SignupVerifyPayloadDTO` | `200 OK` `TokenResponseDTO` + `wikime_refresh` cookie | `400 OTP_INVALID`, `400 OTP_EXPIRED`, `429 OTP_MAX_ATTEMPTS` |
| `GET /api/v1/auth/oauth/{provider}/start` | Public navigation | — | `302 Found` to Google or GitHub + `wikime_oauth_state` cookie | `400` invalid provider |
| `POST /api/v1/auth/oauth/{provider}/link/start` | Bearer JWT | — | `200 OK` `OAuthLinkStartResponseDTO` + `wikime_oauth_state` cookie | `401`, `400` |
| `GET /api/v1/auth/oauth/{provider}/callback` (and `/link/callback`) | Public redirect | Query `code`, `state` | `302 Found` to `{PUBLIC_WEB_URL}/auth/callback?code=...` | `?error=email_collision` / provider/state errors |
| `POST /api/v1/auth/oauth/exchange` | Public | `OAuthExchangePayloadDTO` | `200 OK` `TokenResponseDTO` + `wikime_refresh` cookie | `400` / `401` |
| `GET /api/v1/auth/identities` | Bearer JWT | — | `200 OK` `IdentitiesResponseDTO` | `401` |
| `DELETE /api/v1/auth/identities/{provider}` | Bearer JWT | — | `200 OK` `IdentitiesResponseDTO` | `400 LAST_SIGN_IN_METHOD`, `404` |
