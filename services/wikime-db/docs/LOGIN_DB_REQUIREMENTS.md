# Database Architecture & Persistence Specification for Authentication

> **Service Target:** `wikime-db` (PostgreSQL Relational Auth & Session Layer)  
> **Target Consumer:** `wikime-backend` Authentication Gateway  
> **Status:** Implemented Specification (`0001_initial_auth_schema.sql` + `0002_signup_oauth_and_outbox.sql` + `0003_outbox_worker_lease_and_delivery.sql`)  
> **Document Location:** `services/wikime-db/docs/LOGIN_DB_REQUIREMENTS.md`

---

## 1. Relational Entity Architecture (PostgreSQL)

Authentication, tenancy, stateful refresh rotation, staged email OTP signup, OAuth 2.0 / OIDC linking, and retryable welcome emails are persisted strictly in PostgreSQL (no Redis refresh JWT blacklist is used):

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ WORKSPACES : owns
    WORKSPACES ||--o{ WORKSPACE_MEMBERS : contains
    USERS ||--o{ WORKSPACE_MEMBERS : belongs_to
    USERS ||--o| USER_CREDENTIALS : has_optional_password
    USERS ||--o{ REFRESH_SESSIONS : maintains
    USERS ||--o{ OAUTH_IDENTITIES : links
    USERS ||--o{ OAUTH_STATES : binds_link_intent
    USERS ||--o{ AUTH_EXCHANGE_CODES : redeems
    USERS ||--o{ EMAIL_OUTBOX : receives

    USERS {
        uuid id PK
        varchar email
        varchar display_name
        boolean is_active
        timestamptz email_verified_at
        timestamptz created_at
    }

    USER_CREDENTIALS {
        uuid user_id PK,FK
        text password_hash
        int failed_attempts
        timestamptz locked_until
    }

    REFRESH_SESSIONS {
        uuid id PK
        uuid user_id FK
        uuid family_id
        char token_hash UK
        timestamptz expires_at
        timestamptz revoked_at
        uuid replaced_by_id FK
    }

    SIGNUP_CHALLENGES {
        uuid id PK
        varchar email
        varchar display_name
        text password_hash
        varchar otp_hash
        timestamptz expires_at
        timestamptz resend_available_at
        int attempt_count
        int max_attempts
        timestamptz consumed_at
        timestamptz invalidated_at
    }

    OAUTH_IDENTITIES {
        uuid id PK
        uuid user_id FK
        varchar provider
        varchar provider_subject
        varchar provider_email
    }

    OAUTH_STATES {
        uuid id PK
        varchar state_hash UK
        varchar browser_binding_hash
        varchar provider
        varchar intent
        uuid user_id FK
        text code_verifier
        varchar nonce
        timestamptz expires_at
        timestamptz consumed_at
    }

    AUTH_EXCHANGE_CODES {
        uuid id PK
        varchar code_hash UK
        uuid user_id FK
        varchar provider
        varchar intent
        timestamptz expires_at
        timestamptz consumed_at
    }

    EMAIL_OUTBOX {
        uuid id PK
        uuid user_id FK
        varchar event_key UK
        varchar delivery_status
        int attempt_count
        varchar resend_message_id
        text provider_delivery_status
        text last_event_type
        text claim_owner
        timestamptz claimed_at
        timestamptz lease_expires_at
        timestamptz next_attempt_at
        timestamptz accepted_at
        timestamptz delivered_at
        timestamptz sent_at
        timestamptz idempotency_window_expires_at
    }
```

---

## 2. Authoritative DDL (`0001_initial_auth_schema.sql` & `0002_signup_oauth_and_outbox.sql`)

### 2.1 Core Tenancy, Users, Credentials & Refresh Sessions (`0001` + `0002`)

```sql
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Organizations (Top-level Tenant)
CREATE TABLE IF NOT EXISTS organizations (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL UNIQUE,
    billing_tier VARCHAR(50) NOT NULL DEFAULT 'FREE',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Workspaces (Collaboration Boundary)
CREATE TABLE IF NOT EXISTS workspaces (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL,
    settings JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_org_workspace_slug UNIQUE (org_id, slug)
);

-- 3. Users (Core Identity — no password_hash column; OAuth-only users have no user_credentials row)
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(320) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    email_verified_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email_lower
ON users (LOWER(email));

-- 4. Workspace Memberships (RBAC)
CREATE TYPE workspace_role AS ENUM ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER');

CREATE TABLE IF NOT EXISTS workspace_members (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role workspace_role NOT NULL DEFAULT 'VIEWER',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_workspace_member UNIQUE (workspace_id, user_id)
);

-- 5. User Credentials (Argon2id hash + brute-force lockout counters)
CREATE TABLE IF NOT EXISTS user_credentials (
    user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    password_hash TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. Refresh Sessions (Opaque CSPRNG token SHA-256 hash + token-family reuse detection)
CREATE TABLE IF NOT EXISTS refresh_sessions (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    family_id UUID NOT NULL,
    token_hash CHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ NULL,
    replaced_by_id UUID NULL REFERENCES refresh_sessions(id) ON DELETE SET NULL,
    ip_address VARCHAR(64) NULL,
    user_agent TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### 2.2 Staged OTP Signup, OAuth 2.0 / OIDC & Welcome Outbox (`0002_signup_oauth_and_outbox.sql`)

```sql
-- 7. Signup Challenges (Pending email OTP verifications — zero users/workspaces/sessions until verified)
CREATE TABLE IF NOT EXISTS signup_challenges (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(320) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    password_hash TEXT NOT NULL,              -- Argon2id
    otp_hash VARCHAR(64) NOT NULL,            -- HMAC-SHA256
    expires_at TIMESTAMPTZ NOT NULL,          -- +10 minutes
    resend_available_at TIMESTAMPTZ NOT NULL, -- +60 seconds
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    consumed_at TIMESTAMPTZ NULL,
    invalidated_at TIMESTAMPTZ NULL,
    ip_address VARCHAR(64) NULL,
    user_agent TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_signup_challenges_active_email
ON signup_challenges (LOWER(email))
WHERE consumed_at IS NULL AND invalidated_at IS NULL;

-- 8. OAuth Identities (Stores immutable Google `sub` and GitHub numeric `id`; never usernames or provider tokens)
CREATE TABLE IF NOT EXISTS oauth_identities (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider VARCHAR(32) NOT NULL CHECK (provider IN ('google', 'github')),
    provider_subject VARCHAR(255) NOT NULL,
    provider_email VARCHAR(320) NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_oauth_provider_subject UNIQUE (provider, provider_subject),
    CONSTRAINT uq_oauth_user_provider UNIQUE (user_id, provider)
);

-- 9. OAuth States (Short-lived PKCE S256 + OIDC nonce + HttpOnly wikime_oauth_state browser binding)
CREATE TABLE IF NOT EXISTS oauth_states (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    state_hash VARCHAR(64) NOT NULL UNIQUE,
    browser_binding_hash VARCHAR(64) NOT NULL,
    provider VARCHAR(32) NOT NULL CHECK (provider IN ('google', 'github')),
    intent VARCHAR(32) NOT NULL CHECK (intent IN ('authenticate', 'link')),
    user_id UUID NULL REFERENCES users(id) ON DELETE CASCADE,
    code_verifier TEXT NOT NULL,
    nonce VARCHAR(255) NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_oauth_states_intent_user CHECK (
        (intent = 'authenticate' AND user_id IS NULL)
        OR (intent = 'link' AND user_id IS NOT NULL)
    )
);

-- 10. Auth Exchange Codes (60-second one-use session handoff codes for /auth/callback)
CREATE TABLE IF NOT EXISTS auth_exchange_codes (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    code_hash VARCHAR(64) NOT NULL UNIQUE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider VARCHAR(32) NOT NULL CHECK (provider IN ('google', 'github')),
    intent VARCHAR(32) NOT NULL CHECK (intent IN ('authenticate', 'link')),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 11. Email Outbox (Durable welcome emails keyed by welcome:{user_id})
CREATE TABLE IF NOT EXISTS email_outbox (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipient_email VARCHAR(320) NOT NULL,
    recipient_name VARCHAR(255) NOT NULL DEFAULT '',
    template_type VARCHAR(64) NOT NULL DEFAULT 'welcome',
    event_key VARCHAR(255) NOT NULL UNIQUE,
    delivery_status VARCHAR(32) NOT NULL DEFAULT 'pending'
        CHECK (delivery_status IN (
            'pending',
            'sending',
            'accepted',
            'delivered',
            'sent',
            'failed',
            'needs_reconciliation',
            'dead_letter'
        )),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    resend_message_id VARCHAR(255) NULL,
    provider_delivery_status TEXT NOT NULL DEFAULT 'queued'
        CHECK (provider_delivery_status IN (
            'queued',
            'accepted',
            'delivered',
            'bounced',
            'complained',
            'delivery_delayed',
            'failed',
            'ambiguous'
        )),
    last_event_type TEXT NULL,
    last_error TEXT NULL,
    claim_owner TEXT NULL,
    claimed_at TIMESTAMPTZ NULL,
    lease_expires_at TIMESTAMPTZ NULL,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    accepted_at TIMESTAMPTZ NULL,
    delivered_at TIMESTAMPTZ NULL,
    sent_at TIMESTAMPTZ NULL,
    idempotency_window_expires_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### 2.3 Outbox Worker Leases & Delivery Lifecycle (`0003_outbox_worker_lease_and_delivery.sql`)

Migration `0003_outbox_worker_lease_and_delivery.sql` extends `email_outbox` for the dedicated multi-instance `wikime-outbox-worker` (`python -m app.auth.worker`):

- **Lease & Claim Columns:** `claim_owner`, `claimed_at`, and `lease_expires_at` coordinate atomic `FOR UPDATE SKIP LOCKED` claims across worker replicas and enable safe recovery when a worker crashes mid-send.
- **Provider Delivery Tracking:** `accepted_at`, `delivered_at`, `provider_delivery_status`, `last_event_type`, and `idempotency_window_expires_at` distinguish API acceptance (`'accepted'`) from confirmed inbox delivery (`'delivered'`) and enforce the 24-hour Resend idempotency window (`'needs_reconciliation'`).
- **Expanded `delivery_status` States:** `'pending'`, `'sending'`, `'accepted'`, `'delivered'`, `'sent'`, `'failed'`, `'needs_reconciliation'`, `'dead_letter'`.
- **Worker Due-Row Index:**
  ```sql
  CREATE INDEX IF NOT EXISTS idx_email_outbox_worker_due
  ON email_outbox (next_attempt_at, lease_expires_at)
  WHERE delivery_status IN ('pending', 'failed', 'sending', 'needs_reconciliation');
  ```

---

## 3. Indexing, Invariants & Concurrency Controls

1. **Case-Insensitive Unique User Emails (`uq_users_email_lower`):** Prevents duplicate accounts across casing permutations (`Ada@Example.com` vs `ada@example.com`) and guarantees sub-millisecond lookups during login, signup collision checks, and OAuth email-collision detection.
2. **Single Active Signup Challenge (`uq_signup_challenges_active_email`):** Partial unique index (`WHERE consumed_at IS NULL AND invalidated_at IS NULL`) guarantees at most one active OTP challenge per normalized email while preserving historical audit rows for daily rate-limit counting (`ip_address`, `email`).
3. **Row-Locked Atomic OTP Verification (`SELECT ... FOR UPDATE`):** `POST /api/v1/auth/signup/verify` locks the active `signup_challenges` row before checking `attempt_count < max_attempts` (`5`) and `expires_at` (`10m`), preventing parallel brute-force race conditions.
4. **Immutable External Subject Binding:** `oauth_identities` enforces `UNIQUE (provider, provider_subject)` and `UNIQUE (user_id, provider)` using Google's OIDC `sub` and GitHub's immutable numeric `id` (never mutable usernames or provider OAuth tokens).
5. **Token-Family Reuse Revocation (`refresh_sessions`):** Indexed on `token_hash` (unique), `family_id`, and `user_id`. Presenting a rotated/revoked `token_hash` triggers an immediate `UPDATE refresh_sessions SET revoked_at = NOW() WHERE family_id = :family_id AND revoked_at IS NULL`.
6. **Idempotent Welcome Outbox & Multi-Instance Worker Leases (`email_outbox`):** `UNIQUE (event_key)` (`welcome:{user_id}`) guarantees each newly verified or OAuth-registered user queues at most one welcome email. Dedicated `wikime-outbox-worker` instances poll `idx_email_outbox_worker_due`, claim due rows atomically with `FOR UPDATE SKIP LOCKED` (`claim_owner`, `claimed_at`, `lease_expires_at`), recover expired leases on `'sending'` rows, distinguish `'accepted'` (`accepted_at`) from `'delivered'` (`delivered_at`, `provider_delivery_status`, `last_event_type`), apply bounded exponential backoff on `'failed'` rows before `'dead_letter'` exhaustion, and transition entries past the 24-hour `idempotency_window_expires_at` to `'needs_reconciliation'`.
7. **Transactional OTP Persistence & Send Safety (`signup_challenges`):** A valid OTP cannot reach the user without a corresponding active `signup_challenges` row, and a failed Resend call during `/signup/resend` never invalidates the user's existing active valid OTP challenge.

---

## 4. Core Query Specifications

### 4.1 Password Login Lookup (Supports OAuth-Only Users)

```sql
SELECT
    u.id AS user_id,
    u.email,
    u.display_name,
    u.is_active,
    uc.password_hash,
    uc.failed_attempts,
    uc.locked_until,
    w.id AS workspace_id,
    w.org_id,
    w.name AS workspace_name,
    wm.role AS workspace_role
FROM users u
LEFT JOIN user_credentials uc ON uc.user_id = u.id
LEFT JOIN workspace_members wm ON wm.user_id = u.id AND wm.role = 'OWNER'
LEFT JOIN workspaces w ON w.id = wm.workspace_id
WHERE LOWER(u.email) = LOWER(:email)
LIMIT 1;
```
*(When no row is returned or `uc.password_hash IS NULL`, `wikime-backend` executes a constant-time dummy Argon2id verification before returning `401 INVALID_CREDENTIALS`.)*

### 4.2 Safe Identity Unlink Guard (`LAST_SIGN_IN_METHOD`)

```sql
SELECT
    EXISTS (SELECT 1 FROM user_credentials WHERE user_id = :user_id) AS has_password,
    COUNT(oi.id) AS oauth_count
FROM users u
LEFT JOIN oauth_identities oi ON oi.user_id = u.id
WHERE u.id = :user_id
GROUP BY u.id;
```
*(Unlinking a provider is permitted only when `(CASE WHEN has_password THEN 1 ELSE 0 END) + oauth_count > 1`.)*

---

## 5. Development Seed & Migration Backfill

Existing and seeded accounts have `email_verified_at` backfilled during `0002_signup_oauth_and_outbox.sql`, and store their Argon2id password hash in `user_credentials`:

```sql
-- 1. Default Organization & Workspace
INSERT INTO organizations (id, name, slug)
VALUES ('a1b2c3d4-e5f6-7890-abcd-ef1234567890', 'WikiMe Core', 'wikime-core')
ON CONFLICT (slug) DO NOTHING;

INSERT INTO workspaces (id, org_id, name, slug)
VALUES ('f47ac10b-58cc-4372-a567-0e02b2c3d479', 'a1b2c3d4-e5f6-7890-abcd-ef1234567890', 'Personal Brain', 'personal-brain')
ON CONFLICT DO NOTHING;

-- 2. Default Verified User + Separated Argon2id Credential
INSERT INTO users (id, email, display_name, is_active, email_verified_at)
VALUES (
    '3fa85f64-5717-4562-b3fc-2c963f66afa6',
    'man37@wikime.internal',
    'Man37',
    TRUE,
    NOW()
)
ON CONFLICT ((LOWER(email))) DO NOTHING;

INSERT INTO user_credentials (user_id, password_hash)
VALUES (
    '3fa85f64-5717-4562-b3fc-2c963f66afa6',
    '$argon2id$v=19$m=65536,t=3,p=4$qV9e0m3F8/7p6P4sL1k2wQ$0rM5j3P8X2y8l2K4a7R1v3C9t0N6q4W7e1A8s5D2f9G'
)
ON CONFLICT (user_id) DO NOTHING;

-- 3. Associate User with Workspace as OWNER
INSERT INTO workspace_members (workspace_id, user_id, role)
VALUES ('f47ac10b-58cc-4372-a567-0e02b2c3d479', '3fa85f64-5717-4562-b3fc-2c963f66afa6', 'OWNER')
ON CONFLICT DO NOTHING;
```
