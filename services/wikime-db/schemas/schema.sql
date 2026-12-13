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
    share_testing_data BOOLEAN NOT NULL DEFAULT FALSE,
    privacy_notice_acknowledged_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS share_testing_data BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS privacy_notice_acknowledged_at TIMESTAMPTZ;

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

-- ============================================================================
-- Migration 0004: Knowledge Ingestion, Conflict Resolution, Hybrid Recall & Audit
-- ============================================================================

ALTER TABLE items
    ADD COLUMN IF NOT EXISTS org_id UUID REFERENCES organizations(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id) ON DELETE CASCADE,
    ADD COLUMN IF NOT EXISTS source_kind TEXT,
    ADD COLUMN IF NOT EXISTS lifecycle_status TEXT NOT NULL DEFAULT 'DRAFT',
    ADD COLUMN IF NOT EXISTS current_version_id UUID,
    ADD COLUMN IF NOT EXISTS normalized_content_hash TEXT,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;

ALTER TABLE items
    DROP CONSTRAINT IF EXISTS chk_items_lifecycle_status;
ALTER TABLE items
    ADD CONSTRAINT chk_items_lifecycle_status
        CHECK (lifecycle_status IN (
            'DRAFT',
            'AWAITING_REVIEW',
            'INDEXING',
            'INDEXED',
            'DISCARDED',
            'SUPERSEDED',
            'DELETED',
            'FAILED'
        ));

CREATE TABLE IF NOT EXISTS item_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL DEFAULT 1 CHECK (version_number >= 1),
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    topics JSONB NOT NULL DEFAULT '[]'::jsonb,
    entities JSONB NOT NULL DEFAULT '[]'::jsonb,
    claims JSONB NOT NULL DEFAULT '[]'::jsonb,
    extracted_text TEXT NOT NULL DEFAULT '',
    normalized_content_hash TEXT,
    model_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'DRAFT'
        CONSTRAINT chk_item_versions_status
        CHECK (status IN (
            'DRAFT',
            'AWAITING_REVIEW',
            'INDEXING',
            'INDEXED',
            'DISCARDED',
            'SUPERSEDED',
            'DELETED',
            'FAILED'
        )),
    created_from_version_id UUID REFERENCES item_versions(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    approved_at TIMESTAMPTZ,
    indexed_at TIMESTAMPTZ,
    CONSTRAINT uq_item_versions_item_version UNIQUE (item_id, version_number)
);

ALTER TABLE items
    DROP CONSTRAINT IF EXISTS fk_items_current_version;
ALTER TABLE items
    ADD CONSTRAINT fk_items_current_version
        FOREIGN KEY (current_version_id) REFERENCES item_versions(id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS ingest_drafts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    item_id UUID REFERENCES items(id) ON DELETE SET NULL,
    item_version_id UUID REFERENCES item_versions(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED'
        CONSTRAINT chk_ingest_drafts_status
        CHECK (status IN (
            'QUEUED',
            'EXTRACTING',
            'ANALYZING',
            'AWAITING_REVIEW',
            'INDEXING',
            'INDEXED',
            'DISCARDED',
            'FAILED'
        )),
    review_revision INTEGER NOT NULL DEFAULT 1 CHECK (review_revision >= 1),
    raw_text_input TEXT,
    proposed_title TEXT,
    proposed_summary TEXT,
    proposed_topics JSONB NOT NULL DEFAULT '[]'::jsonb,
    proposed_entities JSONB NOT NULL DEFAULT '[]'::jsonb,
    proposed_claims JSONB NOT NULL DEFAULT '[]'::jsonb,
    warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    analyzed_at TIMESTAMPTZ,
    failure_stage TEXT,
    failure_code TEXT,
    failure_message TEXT,
    retryable BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS upload_sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ingest_id UUID NOT NULL REFERENCES ingest_drafts(id) ON DELETE CASCADE,
    item_id UUID REFERENCES items(id) ON DELETE SET NULL,
    item_version_id UUID REFERENCES item_versions(id) ON DELETE SET NULL,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source_kind TEXT NOT NULL
        CONSTRAINT chk_upload_sources_kind
        CHECK (source_kind IN ('pasted_text', 'file')),
    original_filename TEXT,
    declared_mime TEXT,
    detected_mime TEXT,
    byte_size BIGINT NOT NULL DEFAULT 0 CHECK (byte_size >= 0),
    sha256_hash TEXT NOT NULL,
    storage_key TEXT,
    page_count INTEGER,
    char_count INTEGER NOT NULL DEFAULT 0 CHECK (char_count >= 0),
    extraction_status TEXT NOT NULL DEFAULT 'PENDING'
        CONSTRAINT chk_upload_sources_extraction_status
        CHECK (extraction_status IN ('PENDING', 'EXTRACTED', 'FAILED', 'SKIPPED')),
    extraction_error_code TEXT,
    extraction_error_message TEXT,
    extraction_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    expires_at TIMESTAMPTZ,
    deleted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS memory_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    upload_source_id UUID REFERENCES upload_sources(id) ON DELETE SET NULL,
    source_filename TEXT,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    page_number INTEGER,
    section_heading TEXT,
    paragraph_start INTEGER,
    paragraph_end INTEGER,
    char_start INTEGER,
    char_end INTEGER,
    token_count INTEGER NOT NULL DEFAULT 0 CHECK (token_count >= 0),
    chunk_text TEXT NOT NULL,
    tsv TSVECTOR GENERATED ALWAYS AS (
        setweight(to_tsvector('simple', COALESCE(section_heading, '')), 'A')
        || setweight(to_tsvector('english', COALESCE(section_heading, '')), 'B')
        || setweight(to_tsvector('simple', COALESCE(chunk_text, '')), 'B')
        || setweight(to_tsvector('english', COALESCE(chunk_text, '')), 'C')
    ) STORED,
    qdrant_point_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_memory_chunks_version_chunk UNIQUE (item_version_id, chunk_index)
);

CREATE TABLE IF NOT EXISTS knowledge_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ingest_id UUID REFERENCES ingest_drafts(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_type TEXT NOT NULL
        CONSTRAINT chk_knowledge_jobs_type
        CHECK (job_type IN (
            'PROCESS_UPLOAD',
            'PUBLISH_MEMORY',
            'REBUILD_VECTORS',
            'CLEANUP_EXPIRED_DRAFTS'
        )),
    status TEXT NOT NULL DEFAULT 'queued'
        CONSTRAINT chk_knowledge_jobs_status
        CHECK (status IN (
            'queued',
            'running',
            'completed',
            'failed',
            'dead_letter',
            'cancelled'
        )),
    target_revision INTEGER NOT NULL DEFAULT 1,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts >= 1),
    claim_owner TEXT,
    claimed_at TIMESTAMPTZ,
    lease_expires_at TIMESTAMPTZ,
    heartbeat_at TIMESTAMPTZ,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_stage TEXT,
    last_error_code TEXT,
    last_error_message TEXT,
    retryable BOOLEAN NOT NULL DEFAULT TRUE,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS conflicts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ingest_id UUID NOT NULL REFERENCES ingest_drafts(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    existing_item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    existing_version_id UUID REFERENCES item_versions(id) ON DELETE SET NULL,
    review_revision INTEGER NOT NULL DEFAULT 1,
    conflict_scope TEXT NOT NULL DEFAULT 'upload_review'
        CONSTRAINT chk_conflicts_scope
        CHECK (conflict_scope IN ('upload_review', 'publish_recheck')),
    match_kind TEXT NOT NULL,
    similarity_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    requires_resolution BOOLEAN NOT NULL DEFAULT TRUE,
    claim_comparison JSONB NOT NULL DEFAULT '{}'::jsonb,
    resolution_status TEXT NOT NULL DEFAULT 'PENDING'
        CONSTRAINT chk_conflicts_resolution_status
        CHECK (resolution_status IN (
            'PENDING',
            'RESOLVED',
            'SUPERSEDED_BY_EDIT',
            'DISCARDED'
        )),
    resolution_action TEXT
        CONSTRAINT chk_conflicts_resolution_action
        CHECK (
            resolution_action IS NULL
            OR resolution_action IN ('KEEP_BOTH', 'REPLACE_EXISTING', 'MERGE', 'DISCARD_NEW')
        ),
    merged_draft_version_id UUID REFERENCES item_versions(id) ON DELETE SET NULL,
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS conversations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT 'New Chat',
    last_message_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL
        CONSTRAINT chk_conversation_messages_role
        CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'completed'
        CONSTRAINT chk_conversation_messages_status
        CHECK (status IN ('pending', 'streaming', 'completed', 'stopped', 'no_answer', 'failed')),
    citations JSONB NOT NULL DEFAULT '[]'::jsonb,
    retrieval_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    client_request_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS api_idempotency_keys (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_status INTEGER,
    response_body JSONB,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_api_idempotency_keys_scope_key UNIQUE (user_id, workspace_id, scope, idempotency_key)
);

ALTER TABLE audit_logs
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES workspaces(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS resource_type TEXT,
    ADD COLUMN IF NOT EXISTS resource_id TEXT,
    ADD COLUMN IF NOT EXISTS payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS prev_hash TEXT,
    ADD COLUMN IF NOT EXISTS current_hash TEXT,
    ADD COLUMN IF NOT EXISTS sequence_num BIGSERIAL;

CREATE INDEX IF NOT EXISTS idx_items_workspace_lifecycle
    ON items (workspace_id, user_id, lifecycle_status, updated_at DESC)
    WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_items_content_hash
    ON items (workspace_id, user_id, normalized_content_hash)
    WHERE normalized_content_hash IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_items_current_version_id
    ON items (current_version_id)
    WHERE current_version_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_item_versions_item_id
    ON item_versions (item_id, version_number DESC);
CREATE INDEX IF NOT EXISTS idx_item_versions_workspace_user
    ON item_versions (workspace_id, user_id, status);
CREATE INDEX IF NOT EXISTS idx_ingest_drafts_workspace_user_status
    ON ingest_drafts (workspace_id, user_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_ingest_drafts_expires_at
    ON ingest_drafts (expires_at)
    WHERE expires_at IS NOT NULL AND status IN ('QUEUED', 'AWAITING_REVIEW', 'FAILED');
CREATE INDEX IF NOT EXISTS idx_upload_sources_ingest_id
    ON upload_sources (ingest_id);
CREATE INDEX IF NOT EXISTS idx_upload_sources_item_id
    ON upload_sources (item_id)
    WHERE item_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_upload_sources_workspace_user
    ON upload_sources (workspace_id, user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_chunks_tsv_gin
    ON memory_chunks USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_memory_chunks_item_version
    ON memory_chunks (item_version_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_memory_chunks_workspace_item
    ON memory_chunks (workspace_id, user_id, item_id);
CREATE INDEX IF NOT EXISTS idx_memory_chunks_qdrant_point_id
    ON memory_chunks (qdrant_point_id)
    WHERE qdrant_point_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_knowledge_jobs_due
    ON knowledge_jobs (next_attempt_at, lease_expires_at, created_at)
    WHERE status IN ('queued', 'failed', 'running');
CREATE INDEX IF NOT EXISTS idx_knowledge_jobs_ingest_id
    ON knowledge_jobs (ingest_id, created_at DESC)
    WHERE ingest_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_conflicts_ingest_revision
    ON conflicts (ingest_id, review_revision, resolution_status);
CREATE INDEX IF NOT EXISTS idx_conflicts_workspace_pending
    ON conflicts (workspace_id, user_id, resolution_status);
CREATE INDEX IF NOT EXISTS idx_conversations_workspace_user_active
    ON conversations (workspace_id, user_id, last_message_at DESC)
    WHERE deleted_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_conversation_messages_client_req
    ON conversation_messages (conversation_id, client_request_id)
    WHERE client_request_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_conversation_messages_conv_created
    ON conversation_messages (conversation_id, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_api_idempotency_keys_expires_at
    ON api_idempotency_keys (expires_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_workspace_created
    ON audit_logs (workspace_id, created_at DESC)
    WHERE workspace_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_audit_logs_sequence_num
    ON audit_logs (sequence_num DESC);

-- ============================================================================
-- Migration 0005: User Preferences & Daily AI Token Usage
-- ============================================================================

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS share_testing_data BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS privacy_notice_acknowledged_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS daily_ai_token_usage (
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    usage_date DATE NOT NULL,
    prompt_tokens BIGINT NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens BIGINT NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    total_tokens BIGINT NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    request_count INTEGER NOT NULL DEFAULT 0 CHECK (request_count >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, usage_date)
);

CREATE INDEX IF NOT EXISTS idx_daily_ai_token_usage_user_date
    ON daily_ai_token_usage (user_id, usage_date DESC);
