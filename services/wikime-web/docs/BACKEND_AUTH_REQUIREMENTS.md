# Backend Authentication Requirements & Implementation Specification

> **Service Target:** `wikime-backend` (FastAPI API Gateway & Identity Broker)  
> **Client Consumer:** `wikime-web` (Presentation Edge)  
> **Status:** Implemented Specification for Password Auth, Email OTP Signup, OAuth 2.0 / OIDC & Connected Accounts  
> **Document Location:** `services/wikime-web/docs/BACKEND_AUTH_REQUIREMENTS.md`

---

## 1. Required Secrets & Environment Variables

### 1.1 Session, JWT & Cookie Configuration (`wikime-backend`)

| Variable Name | Type | Example / Default | Purpose |
| :--- | :--- | :--- | :--- |
| `JWT_SECRET_KEY` | String (64+ hex) | `openssl rand -hex 32` | Signs and verifies short-lived `HS256` Access JWTs. |
| `JWT_ALGORITHM` | String | `HS256` | Access JWT signature algorithm. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Integer | `15` | Lifetime of in-memory Access JWT (`expires_in = 900`). |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Integer | `7` | Lifetime of opaque CSPRNG `wikime_refresh` cookie & `refresh_sessions` row. |
| `COOKIE_SECURE` | Boolean | `false` (dev HTTP) / `true` (prod HTTPS) | Controls the `Secure` attribute on `wikime_refresh` and `wikime_oauth_state` cookies (`HttpOnly; SameSite=Lax; Path=/api/v1/auth`). |
| `PUBLIC_WEB_URL` | URI | `http://localhost:3000` | Frontend origin used for CORS whitelisting and `/auth/callback` redirects. |

### 1.2 Email OTP & Transactional Outbox Secrets

| Variable Name | Type | Example / Default | Purpose |
| :--- | :--- | :--- | :--- |
| `RESEND_ENABLED` | Boolean | `true` / `false` | Enables transactional Resend OTP & welcome email delivery. |
| `RESEND_API_KEY` | String | `re_...` | Resend transactional email API key for 6-digit signup OTPs and welcome emails. |
| `RESEND_FROM_EMAIL` | String | `WikiMe <no-reply@wikime.dev>` | Verified sender identity for signup OTP verification codes. |
| `RESEND_WELCOME_FROM_EMAIL` | String | `WikiMe <welcome-no-reply@wikime.dev>` | Verified sender identity used by `wikime-outbox-worker` for post-signup welcome emails. |
| `SIGNUP_OTP_SECRET` | String (64+ hex) | `openssl rand -hex 32` | Secret key for HMAC-SHA256 hashing of 6-digit OTP codes (`signup_challenges.otp_hash`). |

### 1.3 OAuth 2.0 / OIDC Provider Credentials

| Variable Name | Provider | Purpose |
| :--- | :--- | :--- |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Google OIDC | Authorization Code + PKCE (`S256`) + `nonce` + RS256 ID token verification (`openid email profile`). |
| `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` | GitHub OAuth | Authorization Code + PKCE (`S256`) + `/user` numeric ID & `/user/emails` verified email lookup (`read:user user:email`). |

### 1.4 Data & Inference Infrastructure Variables

| Variable Name | Connection Target | Purpose |
| :--- | :--- | :--- |
| `DATABASE_URL` | PostgreSQL (`postgresql+asyncpg://...`) | Persistence for `users`, `user_credentials`, `refresh_sessions`, `signup_challenges`, `oauth_identities`, `oauth_states`, `auth_exchange_codes`, `email_outbox`, and tenancy tables. |
| `REDIS_URL` | Redis (`redis://localhost:6379/0`) | Ingestion queues, chat turn cache, and semantic cache (not used for refresh JWT blacklisting). |
| `QDRANT_URL` / `QDRANT_API_KEY` | Qdrant (`http://localhost:6333`) | Vector memory search and storage. |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` | `wikime-ai` | Embeddings and RAG reasoning models. |

---

## 2. PostgreSQL Authentication Schema (`0001_initial_auth_schema.sql` + `0002_signup_oauth_and_outbox.sql` + `0003_outbox_worker_lease_and_delivery.sql`)

Authentication state is persisted across PostgreSQL with strict separation between user identity, optional password credentials, stateful refresh sessions, staged OTP signups, OAuth identities, and retryable welcome emails:

- **`users`:** Core account identity (`id`, `email`, `display_name`, `is_active`, `email_verified_at TIMESTAMPTZ`, `created_at`, `updated_at`) with case-insensitive `UNIQUE INDEX` on `LOWER(email)`. Existing/seeded users are backfilled as verified. Does **not** store `password_hash`; OAuth-created users have no row in `user_credentials`.
- **`user_credentials`:** Separated password table (`user_id PK/FK`, Argon2id `password_hash`, `failed_attempts`, `locked_until`, `created_at`, `updated_at`).
- **`organizations`, `workspaces`, `workspace_members`:** Multi-tenant RBAC (`OWNER`, `ADMIN`, `EDITOR`, `VIEWER`); every verified signup or new OAuth registration provisions a personal org and workspace (`OWNER`).
- **`refresh_sessions`:** Stateful opaque refresh token store (`id`, `user_id`, `family_id`, SHA-256 `token_hash UNIQUE`, `expires_at`, `revoked_at`, `replaced_by_id`, `ip_address`, `user_agent`, `created_at`) powering rotation and family-wide token reuse revocation.
- **`signup_challenges`:** Pending email OTP signups (`id`, `email`, `display_name`, Argon2id `password_hash`, HMAC-SHA256 `otp_hash`, `expires_at` 10m, `resend_available_at` 60s, `attempt_count`, `max_attempts` 5, `consumed_at`, `invalidated_at`, `ip_address`, `user_agent`) guarded by a partial unique index on active challenges (`WHERE consumed_at IS NULL AND invalidated_at IS NULL`). Pending challenges receive no `users` row, workspace, or session.
- **`oauth_identities`:** Linked external providers (`user_id`, `provider`, `provider_subject`, `provider_email`) with `UNIQUE (provider, provider_subject)` and `UNIQUE (user_id, provider)`. Stores only immutable subject IDs (Google `sub`, GitHub numeric `id`), never mutable handles or provider access tokens.
- **`oauth_states`:** Short-lived one-use OAuth state (`state_hash`, `browser_binding_hash` paired with `HttpOnly` `wikime_oauth_state` cookie, `provider`, `intent IN ('authenticate', 'link')`, `user_id` bound when `intent = 'link'`, PKCE `code_verifier`, OIDC `nonce`, `expires_at`, `consumed_at`).
- **`auth_exchange_codes`:** 60-second one-use session handoff codes (`code_hash`, `user_id`, `provider`, `intent`, `expires_at`, `consumed_at`) redeemed by `/auth/callback`.
- **`email_outbox`:** Durable welcome email outbox (`event_key` unique `welcome:{user_id}`, `delivery_status` in `pending | sending | accepted | delivered | sent | failed | needs_reconciliation | dead_letter`, `attempt_count`, `resend_message_id`, `provider_delivery_status`, `last_event_type`, `last_error`, `claim_owner`, `claimed_at`, `lease_expires_at`, `next_attempt_at`, `accepted_at`, `delivered_at`, `sent_at`, `idempotency_window_expires_at`) indexed via `idx_email_outbox_worker_due` for multi-instance `wikime-outbox-worker` polling and stale-lease recovery.

---

## 3. Backend Auth Endpoints (`/api/v1/auth/*`)

All session-issuing routes return `TokenResponse`:

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer",
  "expires_in": 900,
  "user": {
    "id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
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

### 3.1 Core Session & Capabilities Endpoints
- **`GET /api/v1/auth/capabilities`:** Public nonsecret endpoint returning `{"email_signup": {"enabled": bool}, "oauth": {"google": {"enabled": bool}, "github": {"enabled": bool}}}` so `wikime-web` only advertises enabled signup/OAuth options.
- **`POST /api/v1/auth/login`:** Verifies email/password (`user_credentials`), performs a constant-time dummy Argon2id check for unknown or OAuth-only accounts, enforces 5-attempt lockout (`429` + `Retry-After`), sets `wikime_refresh` cookie, and returns `TokenResponse`.
- **`POST /api/v1/auth/refresh`:** Reads `wikime_refresh` cookie, rotates both cookie and `refresh_sessions` row, revokes the entire `family_id` if a rotated token is replayed, and returns `TokenResponse`.
- **`POST /api/v1/auth/logout`:** Marks the active `refresh_sessions` row revoked and clears `wikime_refresh` (`Max-Age=0; Path=/api/v1/auth`).
- **`GET /api/v1/auth/me`:** Protected by Bearer JWT; returns `{ user, workspace }`.

### 3.2 Email OTP Signup Endpoints
- **`POST /api/v1/auth/signup/start`:** Validates `display_name`, `email`, `password` (`>= 8` chars), rejects existing users (`409 EMAIL_ALREADY_EXISTS`), enforces daily per-email/IP caps (`429`), and executes transactional OTP persistence + send via Resend (`WikiMe <no-reply@wikime.dev>` / `RESEND_FROM_EMAIL`, async + idempotency key) so an OTP can never reach the user without a valid DB challenge. On Resend failure, invalidates/rolls back the challenge and returns `503 EMAIL_DELIVERY_FAILED`.
- **`POST /api/v1/auth/signup/resend`:** Enforces 60s cooldown (`429 RESEND_COOLDOWN`) and daily caps, dispatches a fresh OTP via `WikiMe <no-reply@wikime.dev>` (`RESEND_FROM_EMAIL`), and updates the active challenge only on confirmed send—failed resend (`503 EMAIL_DELIVERY_FAILED`) **never invalidates an existing active valid code**. Returns a generic `200 OK` if no pending challenge exists to prevent enumeration.
- **`POST /api/v1/auth/signup/verify`:** Locks challenge (`FOR UPDATE`), enforces 10m expiry (`400 OTP_EXPIRED`), 5 max attempts (`429 OTP_MAX_ATTEMPTS`), and HMAC check (`400 OTP_INVALID`); atomically creates `users` + personal org/workspace + `user_credentials`, queues `welcome:{user_id}` in `email_outbox` for `wikime-outbox-worker` (`WikiMe <welcome-no-reply@wikime.dev>` / `RESEND_WELCOME_FROM_EMAIL`), and issues `TokenResponse` + `wikime_refresh`.

### 3.3 OAuth 2.0 / OIDC & Connected Identity Endpoints
- **`GET /api/v1/auth/oauth/{provider}/start` (`google` | `github`):** Sets `wikime_oauth_state` cookie, stores PKCE (`S256`) + `nonce` in `oauth_states` (`intent = 'authenticate'`), and redirects to the provider.
- **`POST /api/v1/auth/oauth/{provider}/link/start` (Bearer auth):** Binds `oauth_states` (`intent = 'link'`) to the current `user_id`, sets `wikime_oauth_state`, and returns `{ authorization_url }`.
- **`GET /api/v1/auth/oauth/{provider}/callback` (and `/link/callback`):** Validates `state` + `wikime_oauth_state` cookie, exchanges code with PKCE `code_verifier`, verifies Google RS256 `id_token` + `email_verified` or GitHub `/user` numeric ID + `/user/emails` verified email, refuses silent auto-linking on existing email collision (`error=email_collision`), and redirects to `{PUBLIC_WEB_URL}/auth/callback?code=<60s_one_use_code>&provider=...&intent=...`.
- **`POST /api/v1/auth/oauth/exchange`:** Consumes the 60-second one-use `code` and returns `TokenResponse` + `wikime_refresh` cookie.
- **`GET /api/v1/auth/identities` & `DELETE /api/v1/auth/identities/{provider}` (Bearer auth):** Lists connected providers, `has_password`, and `can_unlink`, and rejects unlinking the last usable sign-in method (`400 LAST_SIGN_IN_METHOD`).

### 3.4 Dedicated Outbox Worker (`wikime-outbox-worker`)
- Runs `python -m app.auth.worker` as a dedicated service container sharing PostgreSQL.
- Claims due `email_outbox` rows atomically using `FOR UPDATE SKIP LOCKED` (`claim_owner`, `claimed_at`, `lease_expires_at`) and reclaims expired `'sending'` leases.
- Sends welcome emails via `RESEND_WELCOME_FROM_EMAIL` (`WikiMe <welcome-no-reply@wikime.dev>`), recording `'accepted'` (`accepted_at`, `resend_message_id`) separately from confirmed `'delivered'` (`delivered_at`, `provider_delivery_status`, `last_event_type`).
- Retries transient failures with bounded exponential backoff until `'dead_letter'` exhaustion, and transitions entries past the 24-hour `idempotency_window_expires_at` to `'needs_reconciliation'`.

---

## 4. Implementation Stack

```toml
dependencies = [
    "fastapi>=0.115.0",
    "uvicorn[standard]>=0.32.0",
    "pydantic[email]>=2.9.0",
    "pyjwt[crypto]>=2.9.0",
    "argon2-cffi>=23.1.0",
    "httpx>=0.27.0",
    "asyncpg>=0.30.0",
    "sqlalchemy[asyncio]>=2.0.35",
]
```

---

## 5. End-to-End Handshake Flows

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Web as wikime-web (/signup or /auth/callback)
    participant Store as authStore (In-Memory Only)
    participant API as FastAPI Gateway (:8000)
    participant DB as PostgreSQL
    participant Worker as wikime-outbox-worker
    participant Ext as Resend / OAuth Provider

    rect rgb(28, 28, 32)
    Note over User,Ext: Flow A — Email OTP Signup & Outbox Worker Delivery
    User->>Web: Submits display_name, email, password
    Web->>API: POST /api/v1/auth/signup/start
    API->>DB: Transactional signup_challenges persist (Argon2id + HMAC OTP)
    API->>Ext: Send 6-digit OTP via Resend (no-reply@wikime.dev, idempotency key)
    API-->>Web: 200 OK (60s resend cooldown, 10m expiry)
    User->>Web: Enters 6-digit OTP in OtpVerificationForm
    Web->>API: POST /api/v1/auth/signup/verify {email, otp}
    API->>DB: FOR UPDATE verify -> create user, org/workspace, user_credentials, email_outbox, refresh_sessions
    API-->>Web: 200 OK TokenResponse + Set-Cookie: wikime_refresh (HttpOnly)
    Web->>Store: setAuth(access_token, user, workspace)
    Worker->>DB: FOR UPDATE SKIP LOCKED claim email_outbox (claim_owner, lease_expires_at)
    Worker->>Ext: Send welcome via Resend (welcome-no-reply@wikime.dev) -> accepted / delivered
    end

    rect rgb(24, 32, 28)
    Note over User,Ext: Flow B — OAuth + PKCE + One-Use Exchange
    User->>Web: Clicks Continue with Google / GitHub
    Web->>API: GET /api/v1/auth/oauth/{provider}/start
    API->>DB: Insert oauth_states (PKCE S256 + browser_binding_hash)
    API-->>User: 302 Redirect + Set-Cookie: wikime_oauth_state (HttpOnly)
    Ext-->>API: GET /api/v1/auth/oauth/{provider}/callback?code=...&state=...
    API->>Ext: Exchange code + PKCE verifier & verify sub/id + verified email
    API->>DB: Resolve identity (or reject email_collision) & insert 60s auth_exchange_codes
    API-->>Web: 302 Redirect /auth/callback?code=<one_use_code>&provider=...&intent=...
    Web->>API: POST /api/v1/auth/oauth/exchange {code}
    API->>DB: Consume code & create refresh_sessions row
    API-->>Web: 200 OK TokenResponse + Set-Cookie: wikime_refresh (HttpOnly)
    Web->>Store: setAuth(access_token, user, workspace) -> navigate /chat
    end
```
