-- WikiMe PostgreSQL Canonical Schema Reference
-- Keep in sync with migrations/*.sql; supports idempotency with IF NOT EXISTS guards.

-- Enable pgcrypto for UUID generation if needed (PostgreSQL 13+ also has native gen_random_uuid())
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- Organizations
CREATE TABLE IF NOT EXISTS organizations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Workspaces
CREATE TABLE IF NOT EXISTS workspaces (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Users
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    email_verified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;

-- User Credentials (Argon2id hashes and lockout state)
CREATE TABLE IF NOT EXISTS user_credentials (
    user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    password_hash TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    password_updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Workspace Memberships
CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL DEFAULT 'owner',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (workspace_id, user_id)
);

-- Refresh Sessions (Token family rotation & revocation tracking)
CREATE TABLE IF NOT EXISTS refresh_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    family_id UUID NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    replaced_by_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    user_agent TEXT,
    ip_address TEXT
);

-- Items (Saved knowledge items, bookmarks, memories)
CREATE TABLE IF NOT EXISTS items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    canonical_url TEXT,
    title TEXT,
    status TEXT DEFAULT 'pending',
    summary TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Audit Logs (Append-only tamper-evident audit trail with SHA256 hashes)
CREATE TABLE IF NOT EXISTS audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    sha256_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Signup Challenges (OTP email verification prior to account provisioning)
CREATE TABLE IF NOT EXISTS signup_challenges (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email TEXT NOT NULL,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    otp_hash TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    resend_available_at TIMESTAMPTZ NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    consumed_at TIMESTAMPTZ,
    invalidated_at TIMESTAMPTZ,
    ip_address TEXT,
    user_agent TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- OAuth Identities (Google / GitHub linked accounts)
CREATE TABLE IF NOT EXISTS oauth_identities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('google', 'github')),
    provider_subject TEXT NOT NULL,
    provider_email TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_oauth_identities_provider_subject UNIQUE (provider, provider_subject),
    CONSTRAINT uq_oauth_identities_user_provider UNIQUE (user_id, provider)
);

-- OAuth States (Server-side PKCE, nonce, and browser binding state)
CREATE TABLE IF NOT EXISTS oauth_states (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    state_hash TEXT UNIQUE NOT NULL,
    provider TEXT NOT NULL CHECK (provider IN ('google', 'github')),
    intent TEXT NOT NULL CHECK (intent IN ('authenticate', 'link')),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    browser_binding_hash TEXT NOT NULL,
    nonce TEXT,
    code_verifier TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_oauth_states_link_user CHECK (
        (intent = 'authenticate' AND user_id IS NULL)
        OR (intent = 'link' AND user_id IS NOT NULL)
    )
);

-- Auth Exchange Codes (Short-lived one-time post-callback exchange tokens)
CREATE TABLE IF NOT EXISTS auth_exchange_codes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code_hash TEXT UNIQUE NOT NULL,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('google', 'github')),
    intent TEXT NOT NULL CHECK (intent IN ('authenticate', 'link')),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Transactional Email Outbox (Durable welcome email queue with worker leases & delivery tracking)
CREATE TABLE IF NOT EXISTS email_outbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event_key TEXT UNIQUE NOT NULL,
    template_type TEXT NOT NULL DEFAULT 'welcome',
    recipient_email TEXT NOT NULL,
    recipient_name TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'pending'
        CONSTRAINT chk_email_outbox_delivery_status
        CHECK (delivery_status IN (
            'pending',
            'sending',
            'accepted',
            'sent',
            'delivered',
            'failed',
            'needs_reconciliation',
            'dead_letter'
        )),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    resend_message_id TEXT,
    last_error TEXT,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sent_at TIMESTAMPTZ,
    claim_owner TEXT,
    claimed_at TIMESTAMPTZ,
    lease_expires_at TIMESTAMPTZ,
    accepted_at TIMESTAMPTZ,
    delivered_at TIMESTAMPTZ,
    provider_delivery_status TEXT NOT NULL DEFAULT 'queued'
        CONSTRAINT chk_email_outbox_provider_delivery_status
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
    last_event_type TEXT,
    idempotency_window_expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE email_outbox
    ADD COLUMN IF NOT EXISTS claim_owner TEXT,
    ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS accepted_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS provider_delivery_status TEXT NOT NULL DEFAULT 'queued',
    ADD COLUMN IF NOT EXISTS last_event_type TEXT,
    ADD COLUMN IF NOT EXISTS idempotency_window_expires_at TIMESTAMPTZ;
ALTER TABLE email_outbox
    DROP CONSTRAINT IF EXISTS email_outbox_delivery_status_check,
    DROP CONSTRAINT IF EXISTS chk_email_outbox_delivery_status,
    DROP CONSTRAINT IF EXISTS email_outbox_provider_delivery_status_check,
    DROP CONSTRAINT IF EXISTS chk_email_outbox_provider_delivery_status;
ALTER TABLE email_outbox
    ADD CONSTRAINT chk_email_outbox_delivery_status
        CHECK (delivery_status IN (
            'pending',
            'sending',
            'accepted',
            'sent',
            'delivered',
            'failed',
            'needs_reconciliation',
            'dead_letter'
        )),
    ADD CONSTRAINT chk_email_outbox_provider_delivery_status
        CHECK (provider_delivery_status IN (
            'queued',
            'accepted',
            'delivered',
            'bounced',
            'complained',
            'delivery_delayed',
            'failed',
            'ambiguous'
        ));

-- Performance and lookup indices
CREATE INDEX IF NOT EXISTS idx_workspaces_org_id ON workspaces(org_id);
CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users (LOWER(email));
CREATE INDEX IF NOT EXISTS idx_workspace_members_user_id ON workspace_members(user_id);
CREATE INDEX IF NOT EXISTS idx_refresh_sessions_user_id ON refresh_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_refresh_sessions_family_id ON refresh_sessions(family_id);
CREATE INDEX IF NOT EXISTS idx_refresh_sessions_expires_at ON refresh_sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_items_user_id ON items(user_id);
CREATE INDEX IF NOT EXISTS idx_items_canonical_url ON items(canonical_url);
CREATE INDEX IF NOT EXISTS idx_audit_logs_user_id ON audit_logs(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_signup_challenges_active_email
    ON signup_challenges (email)
    WHERE consumed_at IS NULL AND invalidated_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_signup_challenges_email_created_at
    ON signup_challenges (email, created_at);
CREATE INDEX IF NOT EXISTS idx_signup_challenges_ip_created_at
    ON signup_challenges (ip_address, created_at)
    WHERE ip_address IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_oauth_identities_user_id ON oauth_identities(user_id);
CREATE INDEX IF NOT EXISTS idx_oauth_states_expires_at ON oauth_states(expires_at);
CREATE INDEX IF NOT EXISTS idx_auth_exchange_codes_expires_at ON auth_exchange_codes(expires_at);
CREATE INDEX IF NOT EXISTS idx_email_outbox_pending
    ON email_outbox (delivery_status, next_attempt_at)
    WHERE delivery_status IN ('pending', 'failed');
CREATE INDEX IF NOT EXISTS idx_email_outbox_worker_due
    ON email_outbox (next_attempt_at, lease_expires_at)
    WHERE delivery_status IN ('pending', 'failed', 'sending', 'needs_reconciliation');
CREATE INDEX IF NOT EXISTS idx_email_outbox_user_id ON email_outbox(user_id);
