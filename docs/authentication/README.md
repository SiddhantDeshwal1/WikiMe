# WikiMe Authentication & Security Architecture

This directory documents how WikiMe authenticates users, protects sessions and credentials, manages runtime secrets, and hardens host access in production.

## Related Documentation

- [Vault & Runtime Secret Architecture](vault.md) — OCI Vault Instance Principal injection, OpenBao support, Ansible Vault, and container secret isolation
- [SSH Hardening & Zero-SSH Deployment](ssh.md) — `sshd` policy, pre-lockout guards, `wikime-deploy` key restrictions, and pull-based CI/CD
- Runbooks:
  - [Add a Secret](runbooks/add-secret.md)
  - [Remove a Secret](runbooks/remove-secret.md)
  - [Rotate a Secret](runbooks/rotate-secret.md)
  - [Manage Access](runbooks/manage-access.md)

---

## 1. Transport & Origin Boundary

WikiMe serves the web client (`wikime-web`) and backend API (`wikime-backend`) behind a single same-origin boundary so `HttpOnly` refresh cookies and API calls never require cross-origin credential sharing:

| Environment | Ingress / Proxy | Web Target | API & Health Targets | Reference |
| :--- | :--- | :--- | :--- | :--- |
| **Production** | Caddy (`https://wikime.dev`) with HSTS (`max-age=31536000; includeSubDomains; preload`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin` | `/*` → `127.0.0.1:3001` | `/api/v1/*`, `/healthz` → `127.0.0.1:8100` | `infra/ansible/playbooks/templates/Caddyfile.j2` |
| **Local Dev** | Next.js `rewrites()` | `http://localhost:3000` | `/api/v1/:path*` → `BACKEND_INTERNAL_URL` (default `http://127.0.0.1:8100`) | `services/wikime-web/next.config.ts` |

- `CORS_ALLOWED_ORIGINS` defaults to `["https://wikime.dev"]` (`app/config.py`).
- In production (`ENVIRONMENT=production`), `validate_runtime_settings()` enforces `https://` on `PUBLIC_WEB_URL` and any enabled OAuth redirect URIs, requires `POSTGRES_URL`, and rejects `JWT_SECRET` values shorter than 32 characters or matching known placeholder markers.

---

## 2. Hybrid Token & Session Architecture

WikiMe uses a split-credential model pairing short-lived stateless JWT access tokens in browser memory with revocable, rotating opaque refresh tokens in an `HttpOnly` cookie.

```mermaid
flowchart LR
    Browser["Browser (Zustand RAM: accessToken)"] -->|1. API call + Bearer JWT| Caddy["Caddy / Next.js Rewrite (Same-Origin)"]
    Caddy --> Backend["wikime-backend (/api/v1/*)"]
    Browser -->|2. 401 -> single-flight POST /api/v1/auth/refresh + HttpOnly wikime_refresh cookie| Backend
    Backend -->|3. SHA-256 lookup & family rotation| PG[("PostgreSQL: refresh_sessions")]
    Backend -->|4. New accessToken + rotated Set-Cookie| Browser
```

### Access Tokens (In-Memory Only)

- **Format & Algorithm**: Signed JWT (`app/security.py` → `create_access_token`) using `JWT_ALGORITHM` (`HS256` default; allowed set: `HS256`, `HS384`, `HS512`) and `JWT_SECRET`.
- **Lifetime**: `ACCESS_TOKEN_TTL_MINUTES = 15` (900 seconds).
- **Claims**: `sub` (user UUID), `email`, `org_id`, `workspace_id`, `role`, `type: "access"`, `jti`, `iat`, and `exp`. `decode_access_token()` requires all structural claims and verifies `type == "access"`.
- **Frontend Storage**: Held **strictly in Zustand RAM** (`useAuthStore` / `authStore` in `services/wikime-web/stores/authStore.ts`). The access token is never persisted to `localStorage`, `sessionStorage`, or JavaScript-readable cookies.

### Refresh Sessions (HttpOnly Cookie + Family Rotation)

- **Cookie Properties** (`app/auth/router.py` → `_set_refresh_cookie`):
  - Name: `wikime_refresh` (`REFRESH_COOKIE_NAME`)
  - Flags: `HttpOnly`, `Secure` (`COOKIE_SECURE=true` in production), `SameSite=Lax`
  - Path: `/api/v1/auth` (`REFRESH_COOKIE_PATH`) — browsers only send the cookie to auth endpoints
  - TTL: `14` days (`REFRESH_TOKEN_TTL_DAYS = 14`)
- **Database Storage**: Raw tokens are 48-byte URL-safe values (`secrets.token_urlsafe(48)`). Only the SHA-256 hex digest (`hash_refresh_token`) is stored in `refresh_sessions` alongside `family_id`, `replaced_by_id`, `revoked_at`, `expires_at`, `user_agent`, and `ip_address`.
- **Rotation & Reuse Detection** (`POST /api/v1/auth/refresh` → `rotate_refresh_session` in `app/auth/repository.py`):
  - Each refresh atomically revokes the presented session (`UPDATE ... WHERE id = $1 AND revoked_at IS NULL RETURNING id`), inserts a new session under the same `family_id`, and links `replaced_by_id`.
  - If an already-revoked token is presented—or a concurrent rotation race updates zero rows—the backend immediately executes `revoke_refresh_family()` to invalidate every active session in that `family_id`, clears `wikime_refresh`, and returns HTTP `401`.
- **Logout**: `POST /api/v1/auth/logout` revokes the cookie's session row by hash, deletes `wikime_refresh`, and resets `authStore.clearAuth()`.

### Client Session Bootstrap & Refresh Deduplication

- **Page Load Bootstrap** (`services/wikime-web/providers/AuthGuard.tsx`): On protected or guest-only routes (excluding `/auth/callback`), when `accessToken === null`, `AuthGuard` invokes `refreshSession()` once to silently hydrate memory from the `wikime_refresh` cookie or redirect unauthenticated users to `/login`.
- **Single-Flight Interceptor** (`services/wikime-web/lib/apiClient.ts`): `apiFetch()` sends `credentials: 'include'`, attaches `Authorization: Bearer <token>`, `X-Workspace-Id`, and `X-Org-Id`, and deduplicates concurrent `401` refreshes through a shared `inFlightRefresh` promise before retrying the failed request once (skipping `AUTH_NO_REFRESH_PATHS` such as `/login`, `/refresh`, `/logout`, `/signup/*`, `/oauth/exchange`, and `/capabilities`).

---

## 3. Password Authentication

Implemented in `app/security.py`, `app/auth/router.py` (`POST /api/v1/auth/login`), and `app/auth/repository.py`:

- **Hashing**: `Argon2id` via `argon2.PasswordHasher(type=Type.ID)`.
- **User Enumeration Mitigation**: When an email is not found or the account has no local password hash (for example, OAuth-only users), `verify_dummy_password()` runs Argon2id verification against a precomputed module-level dummy hash (`_DUMMY_PASSWORD_HASH`) before raising HTTP `401` with the generic message `"Invalid email or password."`.
- **Brute-Force Lockout**:
  - Threshold: `LOGIN_MAX_ATTEMPTS = 5` consecutive failures trigger a `LOGIN_LOCKOUT_MINUTES = 15` lockout (`user_credentials.failed_attempts` and `locked_until`).
  - Locked requests short-circuit with HTTP `429 Too Many Requests`, JSON `retry_after`, and a `Retry-After` response header.
  - A successful login clears `failed_attempts` and `locked_until` (`reset_failed_login`); an expired lockout resets the failure counter to `1` on the next failed attempt.

---

## 4. Email Signup OTP & Durable Transactional Outbox

WikiMe verifies email ownership before provisioning accounts using short-lived OTP challenges and delivers post-signup welcome emails via a PostgreSQL-backed transactional outbox (`app/auth/router.py`, `app/auth/email.py`, `app/auth/worker.py`, `app/auth/repository.py`).

### Signup OTP Lifecycle (`signup_challenges`)

1. **Start (`POST /api/v1/auth/signup/start`) & Resend (`POST /api/v1/auth/signup/resend`)**:
   - Require `cfg.is_resend_configured` (returns `503 EMAIL_DELIVERY_FAILED` if unconfigured).
   - Enforce display name presence and minimum password length (`>= 8`, non-whitespace).
   - Enforce rate caps over a rolling 24-hour window (`SIGNUP_DAILY_EMAIL_CAP = 10`, `SIGNUP_DAILY_IP_CAP = 25`) and resend cooldown (`SIGNUP_RESEND_COOLDOWN_SECONDS = 60`), returning HTTP `429` with `Retry-After`.
   - Acquire a transaction-scoped advisory lock (`pg_advisory_xact_lock(hashtext(email))`), invalidate any prior active challenges for that email, generate a 6-digit zero-padded OTP (`secrets.randbelow(1_000_000)`), and store its email-bound HMAC-SHA256 digest (`hash_otp_code` keyed with `JWT_SECRET`).
   - Send the OTP **synchronously** via `ResendEmailService.send_signup_otp` (`RESEND_FROM_EMAIL`, default `WikiMe <no-reply@wikime.dev>`) with idempotency key `signup-otp:{challenge_id}` inside the database transaction. If Resend fails, `_ChallengeTransactionAbort` rolls back the `signup_challenges` insert and returns `503 EMAIL_DELIVERY_FAILED`.
2. **Verify (`POST /api/v1/auth/signup/verify`)**:
   - Validates OTP TTL (`SIGNUP_OTP_TTL_SECONDS = 600`), attempt limit (`SIGNUP_MAX_VERIFY_ATTEMPTS = 5`, returning `429 OTP_MAX_ATTEMPTS`), and HMAC digest via constant-time `hmac.compare_digest`.
   - On success, atomically marks the challenge consumed and inserts:
     1. `users` (`is_active = TRUE`, `email_verified_at = NOW()`)
     2. `user_credentials`
     3. `organizations` (`"<display_name>'s Organization"`)
     4. `workspaces` (`Personal`)
     5. `workspace_members` (`role = 'owner'`)
     6. `email_outbox` (`event_key = "welcome:{user_id}"`, `template_type = 'welcome'`, `ON CONFLICT (event_key) DO NOTHING`)
   - Attempts best-effort immediate dispatch via `deliver_outbox_entry()` (never fails signup if delivery errors), then issues the access JWT and `wikime_refresh` cookie.

### Asynchronous Delivery & Reconciliation (`wikime-outbox-worker`)

The standalone worker (`python -m app.auth.worker`, `OutboxWorkerRunner`) provides durable delivery and status reconciliation for `email_outbox`:

- **Lease-Based Claiming**: Polls every `OUTBOX_WORKER_POLL_SECONDS = 5` in bounded batches (`OUTBOX_WORKER_BATCH_SIZE`: `20` app default, `10` in prod Ansible `main.yml`) using `FOR UPDATE SKIP LOCKED`, acquiring a `60`-second lease (`OUTBOX_WORKER_LEASE_SECONDS = 60`) stamped with `claim_owner`.
- **Retries & Dead-Lettering**: Transient errors transition rows to `failed` with exponential backoff (`OUTBOX_BASE_BACKOFF_SECONDS = 30`, capped at `OUTBOX_MAX_BACKOFF_SECONDS = 3600`) up to `OUTBOX_MAX_ATTEMPTS = 5`; exhausted rows transition to `dead_letter`.
- **24-Hour Idempotency & Reconciliation**: Each row gets an `idempotency_window_expires_at` (`OUTBOX_IDEMPOTENCY_TTL_HOURS = 24`) tied to `event_key`. If a worker lease expires ambiguously without a recorded `resend_message_id` past the 24h window, the row moves to `needs_reconciliation` rather than risking duplicate sends. For `accepted` rows with a `resend_message_id`, `reconcile_accepted_outbox_emails()` polls Resend (`get_email_delivery_status`) and promotes confirmed events (`delivered`, `opened`, `clicked`) to `delivered` or terminal failures (`bounced`, `complained`, `failed`, `canceled`) to `needs_reconciliation`.

---

## 5. Capabilities Gating & OIDC / OAuth Architecture

### Fail-Closed Capability Discovery

- `GET /api/v1/auth/capabilities` (`Cache-Control: no-store`) returns non-secret booleans for `email_signup.enabled`, `oauth.google.enabled`, and `oauth.github.enabled` computed from `Settings.is_resend_configured`, `is_google_configured`, and `is_github_configured`.
- `fetchAuthCapabilities()` (`services/wikime-web/lib/apiClient.ts`) fails closed to `DEFAULT_AUTH_CAPABILITIES` (`enabled: false` for all methods) on network or parse errors. `SocialAuthButtons` and `ConnectedAccountsModal` hide or disable unconfigured providers.

> **Production Note**: In `infra/ansible/group_vars/all/main.yml`, `wikime_google_oauth_enabled` and `wikime_github_oauth_enabled` are currently `"false"`. Google and GitHub OAuth remain disabled in production until their client IDs and OCI Vault client secrets (`alpha-home-server-wikime-google-client-secret`, `alpha-home-server-wikime-github-client-secret`) are provisioned and enabled.

### OAuth / OIDC Flow & Security Controls

Implemented in `app/auth/router.py`, `app/auth/oauth.py`, and `app/auth/repository.py`:

1. **Authorization Start (`GET /oauth/{provider}/start`, `POST /oauth/{provider}/link/start`)**:
   - Generates cryptographic `state`, browser-binding token, RFC 7636 PKCE `S256` `(code_verifier, code_challenge)`, and (for Google) an OIDC `nonce`.
   - Stores SHA-256 hashes of `state` and browser binding alongside `code_verifier`, `nonce`, `intent` (`authenticate` or `link`), and `user_id` (for `link`) in `oauth_states` (`OAUTH_STATE_TTL_SECONDS = 600`).
   - Sets the `HttpOnly`, `Secure`, `SameSite=Lax` `wikime_oauth_state` cookie scoped to `/api/v1/auth`.
2. **Callback Verification (`GET /oauth/{provider}/callback`, `GET /oauth/{provider}/link/callback`)**:
   - Atomically consumes `oauth_states` (`consume_oauth_state`) and verifies the `wikime_oauth_state` cookie hash in constant time (`hmac.compare_digest`).
   - **Google OIDC (`_exchange_google`)**: Exchanges the code + `code_verifier` at Google's token endpoint, fetches Google's RSA JWKS (cached for `300s`), verifies the `RS256` ID token (`sub`, `iss`, `aud`, `exp`, `iat`), validates `nonce` with `secrets.compare_digest`, and requires `email_verified` to be true.
   - **GitHub OAuth 2.0 (`_exchange_github`)**: Exchanges the code + `code_verifier`, queries `/user` and `/user/emails`, selects the highest-priority verified email (preferring primary, non-`@users.noreply.github.com` addresses), and clears `Authorization` headers immediately after fetching.
3. **One-Time Exchange Codes (`auth_exchange_codes`)**:
   - Rather than placing JWTs or refresh cookies on cross-site OAuth callback redirects, the backend issues a 60-second single-use opaque code (`OAUTH_EXCHANGE_CODE_TTL_SECONDS = 60`), stores its SHA-256 hash in `auth_exchange_codes`, and redirects to `${PUBLIC_WEB_URL}/auth/callback?code=...`.
   - The frontend calls `POST /api/v1/auth/oauth/exchange`, which atomically consumes the code, revokes any pre-existing refresh cookie, and mints a fresh access JWT + `wikime_refresh` cookie.
4. **Email Collision Protection**:
   - In `complete_oauth_authenticate`, if `(provider, provider_subject)` is not already in `oauth_identities`, the backend acquires `pg_advisory_xact_lock(hashtext(provider_email))` and checks `users` by case-insensitive email. If an account already exists with that email, sign-in is rejected with `email_collision` instead of silently linking or merging accounts.
5. **Identity Linking & `LAST_SIGN_IN_METHOD` Guard**:
   - `GET /api/v1/auth/identities` returns `has_password`, `enabled_providers`, and linked `oauth_identities` with a computed `can_unlink` boolean (`usable_count > 1`).
   - `complete_oauth_link` rejects identities already owned by another user (`identity_already_linked`) or duplicate providers (`provider_already_linked`).
   - `DELETE /api/v1/auth/identities/{provider}` (`unlink_oauth_identity`) locks the user row and rejects unlinking with HTTP `400` (`code: "LAST_SIGN_IN_METHOD"`) if `(1 if has_password else 0) + other_oauth_count < 1`, mirrored in the UI by `ConnectedAccountsModal.tsx`.
