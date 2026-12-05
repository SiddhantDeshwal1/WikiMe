# Backend Authentication, Signup & OAuth API Specification

> **Service Target:** `wikime-backend` (FastAPI Gateway)  
> **Target Consumer:** `wikime-web` (Presentation Edge)  
> **Status:** Implemented Specification for Session Management, Email OTP Signup, OAuth 2.0 / OIDC & Account Linking  
> **Document Location:** `services/wikime-backend/docs/LOGIN_API_REQUIREMENTS.md`

---

## 1. Architectural Role & Session Model

In WikiMe, `wikime-backend` serves as the authoritative authentication gateway and identity broker across password login, email OTP registration, OAuth 2.0 / OIDC sign-in, and connected-account linking:

1. **Shared Dual-Token Session Model:**
   - **Short-Lived Access JWT (`HS256`, `15m` default / `900s`):** Returned in the JSON `TokenResponse` body and transmitted on protected requests via `Authorization: Bearer <access_token>`. Held strictly in browser memory (`stores/authStore.ts` — never persisted in `localStorage`, `sessionStorage`, or URL parameters).
   - **Opaque CSPRNG Refresh Token (`wikime_refresh` cookie):** Generated via OS CSPRNG, persisted exclusively as a SHA-256 `token_hash` in PostgreSQL `refresh_sessions` (`family_id`, `revoked_at`, `replaced_by_id`), and transmitted strictly via `HttpOnly; SameSite=Lax; Path=/api/v1/auth` cookie `wikime_refresh` (`Secure` governed by `COOKIE_SECURE`).
   - **Token-Family Reuse Detection:** Every refresh rotates both the `wikime_refresh` cookie and the `refresh_sessions` row. Presenting an already-rotated or revoked refresh token immediately revokes every session sharing that `family_id` in PostgreSQL (no Redis JWT blacklist is used).
2. **Separated Credential Storage & Brute-Force Lockout:**
   - Password hashes (Argon2id) live in `user_credentials` rather than on `users`, allowing OAuth-created accounts to exist cleanly without dummy passwords.
   - Unknown or passwordless accounts execute a constant-time dummy Argon2id verification on `/login` to prevent timing-based account enumeration, while 5 consecutive failed attempts lock `user_credentials` (`locked_until`, returning `429` + `Retry-After`).
3. **Staged Email OTP Signup, Separate Senders & Transactional Outbox Worker:**
   - Unverified signups remain isolated in `signup_challenges` (with HMAC-SHA256 `otp_hash` and Argon2id `password_hash`) with zero `users`, workspace, or session records until atomic OTP verification succeeds.
   - Transactional OTP verification codes are dispatched asynchronously via Resend from `WikiMe <no-reply@wikime.dev>` (`RESEND_FROM_EMAIL`) with idempotency keys under strict persistence + send semantics: an OTP cannot reach the user without a valid persisted DB challenge, and a failed resend never invalidates an existing active valid code.
   - Welcome emails are queued in `email_outbox` (`event_key = "welcome:{user_id}"`) and delivered by the dedicated `wikime-outbox-worker` (`python -m app.auth.worker`) from `WikiMe <welcome-no-reply@wikime.dev>` (`RESEND_WELCOME_FROM_EMAIL`) so transient email failures never block or roll back signup.
4. **Hardened OAuth 2.0 + PKCE (`S256`) + One-Use Session Exchange:**
   - Supports Google (OIDC `openid email profile` + `nonce` + RS256 JWKS verification) and GitHub (`read:user user:email` + verified email lookup), binding flows to the initiating browser via an `HttpOnly` `wikime_oauth_state` cookie (`browser_binding_hash`).
   - Callbacks never place JWTs, refresh cookies, or provider tokens into URLs; instead they issue a 60-second one-use `auth_exchange_codes` code redeemed via `POST /api/v1/auth/oauth/exchange`.
   - Silent auto-linking on email collision is strictly refused (`error=email_collision`); users must authenticate with their existing method first and explicitly link providers.

### Standard `TokenResponse` Envelope

Issued identically by `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/signup/verify`, and `POST /api/v1/auth/oauth/exchange`:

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

---

## 2. API Endpoints (`/api/v1/auth/*`)

### 2.1 Authenticate with Email & Password (`POST /api/v1/auth/login`)

- **Access Level:** Public.
- **Request Body:**
  ```json
  {
    "email": "user@example.com",
    "password": "SecurePassword123!"
  }
  ```
- **Processing:**
  - Looks up `users` by `LOWER(email)` and joins `user_credentials`.
  - Runs constant-time dummy Argon2id verification when the email does not exist or has no `user_credentials` row (OAuth-only account).
  - Enforces 5-attempt lockout on `user_credentials` (`failed_attempts`, `locked_until`).
- **Responses:**
  - **`200 OK`:** Sets `Set-Cookie: wikime_refresh=<OPAQUE_TOKEN>; HttpOnly; SameSite=Lax; Path=/api/v1/auth; Max-Age=604800` (plus `Secure` when `COOKIE_SECURE=true`) and returns `TokenResponse`.
  - **`401 Unauthorized`:** Invalid email or password (`code: "INVALID_CREDENTIALS"`).
  - **`429 Too Many Requests`:** Account locked after 5 failed attempts or rate-limited; includes `Retry-After` header.

---

### 2.2 Rotate Refresh Session (`POST /api/v1/auth/refresh`)

- **Access Level:** Cookie-authenticated (`Cookie: wikime_refresh=<OPAQUE_TOKEN>`).
- **Processing:**
  - Hashes incoming `wikime_refresh` token with SHA-256 and queries `refresh_sessions`.
  - If the session row was already revoked/rotated (`revoked_at IS NOT NULL` or `replaced_by_id IS NOT NULL`), triggers **token-family reuse detection**: revokes all rows in `refresh_sessions` with the same `family_id`, clears `wikime_refresh`, and returns `401`.
  - Otherwise atomically marks the current session row revoked, inserts a replacement row in the same `family_id`, rotates the `wikime_refresh` cookie, and resolves active `user` + default `workspace`.
- **Responses:**
  - **`200 OK`:** Rotated `Set-Cookie: wikime_refresh=<NEW_OPAQUE_TOKEN>; HttpOnly; SameSite=Lax; Path=/api/v1/auth` and `TokenResponse`.
  - **`401 Unauthorized`:** Missing, expired, revoked, or reused refresh token.

---

### 2.3 Logout & Session Revocation (`POST /api/v1/auth/logout`)

- **Access Level:** Cookie-based / Authenticated.
- **Processing:**
  - Marks the matching `refresh_sessions` row `revoked_at = NOW()` in PostgreSQL (if cookie present).
  - Clears cookie via `Set-Cookie: wikime_refresh=; HttpOnly; SameSite=Lax; Path=/api/v1/auth; Max-Age=0`.
- **Responses:**
  - **`200 OK`:** `{"status": "logged_out"}`

---

### 2.4 Current User & Workspace Context (`GET /api/v1/auth/me`)

- **Access Level:** Protected (`Authorization: Bearer <access_token>`).
- **Responses:**
  - **`200 OK`:**
    ```json
    {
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
  - **`401 Unauthorized`:** Missing, expired, or invalid Bearer token.

---

### 2.5 Start Email OTP Signup (`POST /api/v1/auth/signup/start`)

- **Access Level:** Public.
- **Request Body:**
  ```json
  {
    "display_name": "Ada Lovelace",
    "email": "ada@example.com",
    "password": "CorrectHorseBatteryStaple!"
  }
  ```
- **Processing:**
  - Validates `display_name` (non-empty), `email`, and `password` (`>= 8` characters).
  - Rejects duplicate existing `users` email (`LOWER(email)`) with `409 EMAIL_ALREADY_EXISTS`.
  - Enforces daily per-email and per-IP OTP send caps (`429`).
  - Uses transactional OTP persistence + send semantics: stages the `signup_challenges` record (`password_hash` via Argon2id, `otp_hash` via HMAC-SHA256, `expires_at` = 10m, `resend_available_at` = 60s, `max_attempts` = 5) and dispatches the 6-digit OTP via Resend (`WikiMe <no-reply@wikime.dev>` / `RESEND_FROM_EMAIL`, async HTTP call with idempotency key) so an OTP can never reach the user without a valid persisted DB challenge.
  - If Resend delivery fails, rolls back/invalidates the staged challenge so no usable OTP remains and returns `503 EMAIL_DELIVERY_FAILED`.
- **Responses:**
  - **`200 OK`:**
    ```json
    {
      "status": "verification_required",
      "email": "ada@example.com",
      "expires_in": 600,
      "resend_cooldown_seconds": 60
    }
    ```
  - **`409 Conflict`:** `code: "EMAIL_ALREADY_EXISTS"`.
  - **`429 Too Many Requests`:** Daily email/IP OTP cap exceeded.
  - **`503 Service Unavailable`:** `code: "EMAIL_DELIVERY_FAILED"`.

---

### 2.6 Resend Signup OTP (`POST /api/v1/auth/signup/resend`)

- **Access Level:** Public.
- **Request Body:**
  ```json
  {
    "email": "ada@example.com"
  }
  ```
- **Processing:**
  - If no active pending `signup_challenges` row exists for `email`, returns a generic `200 OK` payload to prevent email/challenge enumeration.
  - Enforces the 60-second cooldown (`resend_available_at`, returning `429 RESEND_COOLDOWN` + `Retry-After`) and daily per-email/IP send caps (`429`).
  - Generates a fresh 6-digit OTP (`expires_at` = 10m, `resend_available_at` = 60s), persists/activates the new challenge and sends via Resend (`WikiMe <no-reply@wikime.dev>` / `RESEND_FROM_EMAIL`) atomically such that a failed resend (`503 EMAIL_DELIVERY_FAILED`) **never invalidates the existing active valid code**, and no new OTP reaches the user without a persisted DB challenge.
- **Responses:**
  - **`200 OK`:** Generic resend confirmation (`{"status": "verification_required", "email": "ada@example.com", "expires_in": 600, "resend_cooldown_seconds": 60}`).
  - **`429 Too Many Requests`:** `code: "RESEND_COOLDOWN"` or daily cap exceeded.
  - **`503 Service Unavailable`:** `code: "EMAIL_DELIVERY_FAILED"`.

---

### 2.7 Verify Signup OTP & Provision Account (`POST /api/v1/auth/signup/verify`)

- **Access Level:** Public.
- **Request Body:**
  ```json
  {
    "email": "ada@example.com",
    "otp": "482910"
  }
  ```
- **Processing:**
  - Acquires row lock (`SELECT ... FOR UPDATE`) on the active `signup_challenges` record.
  - Rejects expired challenges (`400 OTP_EXPIRED`) and challenges at/above `max_attempts` (`429 OTP_MAX_ATTEMPTS`).
  - Verifies constant-time HMAC-SHA256 `otp_hash`; on mismatch, increments `attempt_count` (invalidating if `attempt_count >= 5` -> `429 OTP_MAX_ATTEMPTS`, otherwise `400 OTP_INVALID`).
  - On match, atomically within PostgreSQL:
    1. Marks challenge `consumed_at = NOW()`.
    2. Inserts `users` (`email_verified_at = NOW()`), personal `organizations` + `workspaces` + `workspace_members` (`OWNER`), and `user_credentials` (`password_hash`).
    3. Inserts `email_outbox` row (`event_key = "welcome:{user_id}"`) for asynchronous pickup and delivery by `wikime-outbox-worker` via `WikiMe <welcome-no-reply@wikime.dev>` (`RESEND_WELCOME_FROM_EMAIL`); transient email failures remain durable in `email_outbox` and never roll back signup.
    4. Creates a `refresh_sessions` row, sets `wikime_refresh` cookie, and returns `TokenResponse`.
- **Responses:**
  - **`200 OK`:** Sets `wikime_refresh` cookie and returns `TokenResponse`.
  - **`400 Bad Request`:** `code: "OTP_INVALID"` or `code: "OTP_EXPIRED"`.
  - **`409 Conflict`:** `code: "EMAIL_ALREADY_EXISTS"` (race guard).
  - **`429 Too Many Requests`:** `code: "OTP_MAX_ATTEMPTS"`.

---

### 2.8 Start OAuth Sign-In (`GET /api/v1/auth/oauth/{provider}/start`)

- **Supported Providers:** `google`, `github`.
- **Access Level:** Public browser navigation endpoint.
- **Processing:**
  - Generates cryptographic `state`, PKCE `code_verifier` + `S256` `code_challenge`, OIDC `nonce` (for Google), and browser-binding token.
  - Stores hashed `state_hash` and `browser_binding_hash` in `oauth_states` (`intent = 'authenticate'`, `user_id = NULL`).
  - Sets short-lived `HttpOnly; SameSite=Lax; Path=/api/v1/auth` cookie `wikime_oauth_state`.
  - Redirects (`302 Found`) to provider authorization endpoint (`openid email profile` for Google; `read:user user:email` for GitHub).

---

### 2.9 Start Authenticated OAuth Account Linking (`POST /api/v1/auth/oauth/{provider}/link/start`)

- **Supported Providers:** `google`, `github`.
- **Access Level:** Protected (`Authorization: Bearer <access_token>`).
- **Processing:**
  - Persists `oauth_states` with `intent = 'link'` bound to the caller's `user_id`, sets the `wikime_oauth_state` `HttpOnly` cookie, and returns the provider authorization URL so the SPA can navigate after authenticating via Bearer header.
- **Responses:**
  - **`200 OK`:**
    ```json
    {
      "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?..."
    }
    ```

---

### 2.10 OAuth Provider Callback (`GET /api/v1/auth/oauth/{provider}/callback` & `/link/callback`)

- **Access Level:** Public OAuth redirect target.
- **Processing:**
  - Validates `state` against unconsumed, unexpired `oauth_states`, verifies `wikime_oauth_state` cookie against `browser_binding_hash`, marks state consumed, and clears `wikime_oauth_state`.
  - Exchanges authorization `code` + PKCE `code_verifier` server-side with the provider.
  - Verifies identity:
    - **Google:** Verifies RS256 `id_token` signature against Google JWKS (`iss`, `aud`, `exp`, `nonce`), requires `email_verified == true`, and extracts immutable `sub` as `provider_subject`.
    - **GitHub:** Queries `/user` (immutable numeric `id` stringified as `provider_subject`) and `/user/emails` (requires verified email). Provider access tokens are discarded immediately and never stored.
  - Resolves account:
    - **`intent = 'authenticate'`:** Logs in existing `(provider, provider_subject)` match. If none exists and `LOWER(email)` already belongs to an existing `users` row, **refuses silent auto-linking** and redirects to `{PUBLIC_WEB_URL}/auth/callback?error=email_collision&provider={provider}&intent=authenticate`. Otherwise provisions a new passwordless `users` record (`email_verified_at = NOW()`), personal org/workspace (`OWNER`), `oauth_identities` row, and `email_outbox` welcome message (`welcome:{user_id}`).
    - **`intent = 'link'`:** Attaches `(provider, provider_subject, provider_email)` to the state-bound `user_id` (redirecting with an error code if already linked to another user or duplicate provider).
  - Creates a 60-second one-use `auth_exchange_codes` row (`code_hash`) and redirects (`302 Found`) to `{PUBLIC_WEB_URL}/auth/callback?code=<ONE_USE_CODE>&provider={provider}&intent={intent}`.

---

### 2.11 Exchange One-Use OAuth Code (`POST /api/v1/auth/oauth/exchange`)

- **Access Level:** Public.
- **Request Body:**
  ```json
  {
    "code": "opaque_one_use_exchange_code"
  }
  ```
- **Processing:**
  - Atomically validates and marks `consumed_at = NOW()` on the unexpired (60s) `auth_exchange_codes` record matching SHA-256 `code_hash`.
  - Creates a `refresh_sessions` row, sets `wikime_refresh` cookie, and returns `TokenResponse`.
- **Responses:**
  - **`200 OK`:** Sets `wikime_refresh` cookie and returns `TokenResponse`.
  - **`400 Bad Request` / `401 Unauthorized`:** Expired, invalid, or already-consumed exchange code.

---

### 2.12 Connected Identities Management (`GET /api/v1/auth/identities` & `DELETE /api/v1/auth/identities/{provider}`)

- **Access Level:** Protected (`Authorization: Bearer <access_token>`).
- **`GET /api/v1/auth/identities` Response (`200 OK`):**
  ```json
  {
    "has_password": true,
    "can_unlink": true,
    "identities": [
      {
        "provider": "google",
        "provider_email": "ada@example.com",
        "created_at": "2026-12-03T16:00:00Z"
      }
    ]
  }
  ```
- **`DELETE /api/v1/auth/identities/{provider}` Responses:**
  - **`200 OK`:** Unlinks `{provider}` (`google` | `github`) and returns updated identity state.
  - **`400 Bad Request`:** `code: "LAST_SIGN_IN_METHOD"` — refuses to unlink when the user has neither a `user_credentials` password nor another linked OAuth identity.
  - **`404 Not Found`:** Provider is not linked to the user.

---

### 2.13 Public Auth Capabilities (`GET /api/v1/auth/capabilities`)

- **Access Level:** Public (nonsecret runtime configuration probe).
- **Processing:**
  - Evaluates server configuration (`RESEND_ENABLED` / Resend credentials, `GOOGLE_OAUTH_ENABLED` / Google credentials, `GITHUB_OAUTH_ENABLED` / GitHub credentials) without exposing secrets, keys, or redirect credentials.
- **Responses:**
  - **`200 OK`:**
    ```json
    {
      "email_signup": { "enabled": true },
      "oauth": {
        "google": { "enabled": true },
        "github": { "enabled": false }
      }
    }
    ```

---

### 2.14 Dedicated Outbox Worker Lifecycle (`wikime-outbox-worker`)

- **Entrypoint:** `python -m app.auth.worker` (runs as an independent container/process sharing PostgreSQL with `wikime-backend`).
- **Sender Identity:** Sends welcome emails exclusively via `RESEND_WELCOME_FROM_EMAIL` (`WikiMe <welcome-no-reply@wikime.dev>`), keeping reputation and DMARC/reply expectations isolated from `RESEND_FROM_EMAIL` (`WikiMe <no-reply@wikime.dev>`) OTP messages.
- **Multi-Instance Claim & Lease Recovery:**
  - Polls due `email_outbox` rows using partial index `idx_email_outbox_worker_due` and claims batches atomically via `SELECT ... FOR UPDATE SKIP LOCKED`, writing `claim_owner`, `claimed_at`, and `lease_expires_at` (`delivery_status = 'sending'`).
  - Any row left in `'sending'` past `lease_expires_at` is eligible for automatic lease recovery by another healthy worker instance.
- **Delivery Status Progression & Backoff:**
  - **Accepted vs. Delivered:** Successful Resend submission records `resend_message_id`, `accepted_at`, `provider_delivery_status`, `last_event_type`, and `delivery_status = 'accepted'`. Confirmed inbox delivery updates `delivered_at` and `delivery_status = 'delivered'`.
  - **Bounded Exponential Backoff:** Send errors update `last_error`, increment `attempt_count`, set `delivery_status = 'failed'`, and compute a bounded `next_attempt_at` backoff until max attempts are reached, at which point the row moves to `'dead_letter'`.
  - **24-Hour Idempotency-Window Reconciliation:** Tracks `idempotency_window_expires_at` (matching Resend's 24h idempotency window). Entries unresolved or requiring verification beyond the 24h window transition to `'needs_reconciliation'` rather than blindly re-sending without idempotency guarantees.

---

## 3. Cryptographic & Security Controls

### 3.1 Password Hashing: Argon2id (`argon2-cffi`)
- Stored exclusively in `user_credentials.password_hash` and temporarily in `signup_challenges.password_hash`.
- Constant-time dummy hash verification protects `POST /api/v1/auth/login` against timing side-channels for nonexistent or OAuth-only users.

### 3.2 Stateful Opaque Refresh Sessions (PostgreSQL `refresh_sessions`)
- `wikime_refresh` contains 32+ bytes of URL-safe CSPRNG entropy; only `SHA256(raw_token)` is stored in `refresh_sessions.token_hash`.
- Rotation links old rows via `replaced_by_id` and `revoked_at` inside a shared `family_id`. Replay of a rotated token revokes the entire `family_id`.

### 3.3 OTP & Exchange Code Protections
- Signup OTPs are hashed with keyed `HMAC-SHA256` (`SIGNUP_OTP_SECRET`) and verified under `FOR UPDATE` row locking (10-minute TTL, 5 max attempts, 60-second resend cooldown).
- OAuth handshakes bind browser initiation via `wikime_oauth_state` (`HttpOnly`) and complete via 60-second one-use `auth_exchange_codes` so tokens never touch browser history, logs, or `Referer` headers.

---

## 4. FastAPI CORS & Cookie Configuration

```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.public_web_url],  # e.g., "http://localhost:3000"
    allow_credentials=True,  # Required for HttpOnly wikime_refresh & wikime_oauth_state cookies
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id", "X-Workspace-Id", "Retry-After"],
)
```
