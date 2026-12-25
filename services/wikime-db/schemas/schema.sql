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

-- ============================================================================
-- Migration 0006: Rolling Token Usage Events
-- ============================================================================

CREATE TABLE IF NOT EXISTS ai_token_usage_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    prompt_tokens INTEGER NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens INTEGER NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_ai_token_usage_events_user_created
    ON ai_token_usage_events (user_id, created_at DESC);

-- ============================================================================
-- Migration 0007: V2 Source Evidence, Assertions, Index Builds & Chunk Identifiers
-- ============================================================================

CREATE TABLE IF NOT EXISTS knowledge_source_revisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ingest_id UUID REFERENCES ingest_drafts(id) ON DELETE SET NULL,
    source_kind TEXT NOT NULL
        CONSTRAINT chk_ksr_source_kind
        CHECK (source_kind IN ('pasted_text', 'file', 'correction')),
    exact_text TEXT NOT NULL,
    exact_sha256 TEXT NOT NULL,
    approx_fingerprint TEXT,
    predecessor_revision_id UUID REFERENCES knowledge_source_revisions(id) ON DELETE SET NULL,
    provenance_quality TEXT NOT NULL DEFAULT 'exact_original'
        CONSTRAINT chk_ksr_provenance_quality
        CHECK (provenance_quality IN (
            'exact_original',
            'extracted_file',
            'user_correction',
            'reconstructed',
            'unavailable'
        )),
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    deleted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_ksr_tenant_id UNIQUE (id, workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS memory_version_sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    source_revision_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    source_role TEXT NOT NULL DEFAULT 'primary'
        CONSTRAINT chk_mvs_source_role
        CHECK (source_role IN ('primary', 'merged', 'correction')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_mvs_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_mvs_version_source UNIQUE (item_version_id, source_revision_id)
);

CREATE TABLE IF NOT EXISTS knowledge_blocks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_revision_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    block_order INTEGER NOT NULL CHECK (block_order >= 0),
    block_type TEXT NOT NULL
        CONSTRAINT chk_kb_block_type
        CHECK (block_type IN ('heading', 'paragraph', 'list', 'code', 'table', 'plain')),
    heading_path JSONB NOT NULL DEFAULT '[]'::jsonb,
    parent_block_id UUID REFERENCES knowledge_blocks(id) ON DELETE SET NULL,
    char_start INTEGER NOT NULL CHECK (char_start >= 0),
    char_end INTEGER NOT NULL,
    block_text TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_kb_char_range CHECK (char_start < char_end),
    CONSTRAINT fk_kb_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_kb_rev_order UNIQUE (source_revision_id, block_order),
    CONSTRAINT uq_kb_tenant_id UNIQUE (id, workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS knowledge_assertions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_revision_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    assertion_kind TEXT NOT NULL
        CONSTRAINT chk_ka_assertion_kind
        CHECK (assertion_kind IN ('fact', 'preference', 'decision', 'instruction', 'hypothesis', 'question')),
    assertion_text TEXT NOT NULL,
    subject TEXT,
    relation TEXT,
    value TEXT,
    polarity TEXT NOT NULL DEFAULT 'affirmative'
        CONSTRAINT chk_ka_polarity
        CHECK (polarity IN ('affirmative', 'negative', 'uncertain')),
    conditions JSONB NOT NULL DEFAULT '[]'::jsonb,
    quantities_and_units JSONB NOT NULL DEFAULT '[]'::jsonb,
    attribution TEXT,
    explicit_time TEXT,
    verification_status TEXT NOT NULL DEFAULT 'PENDING'
        CONSTRAINT chk_ka_verification_status
        CHECK (verification_status IN (
            'PENDING',
            'SUPPORTED',
            'PARTIALLY_SUPPORTED',
            'CONTRADICTED',
            'NOT_SUPPORTED'
        )),
    verification_issues JSONB NOT NULL DEFAULT '[]'::jsonb,
    manifest_fingerprint TEXT NOT NULL,
    manifest_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    deleted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_ka_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_ka_tenant_id UNIQUE (id, workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS assertion_evidence (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    assertion_id UUID NOT NULL,
    source_revision_id UUID NOT NULL,
    block_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    char_start INTEGER NOT NULL CHECK (char_start >= 0),
    char_end INTEGER NOT NULL,
    quotation TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_ae_char_range CHECK (char_start < char_end),
    CONSTRAINT fk_ae_assertion_tenant
        FOREIGN KEY (assertion_id, workspace_id, user_id)
        REFERENCES knowledge_assertions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ae_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ae_block_tenant
        FOREIGN KEY (block_id, workspace_id, user_id)
        REFERENCES knowledge_blocks(id, workspace_id, user_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS assertion_relationships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    incoming_assertion_id UUID NOT NULL,
    existing_assertion_id UUID NOT NULL,
    CONSTRAINT chk_ar_distinct_assertions CHECK (incoming_assertion_id <> existing_assertion_id),
    relationship_type TEXT NOT NULL
        CONSTRAINT chk_ar_relationship_type
        CHECK (relationship_type IN (
            'DUPLICATE',
            'COMPLEMENTARY',
            'CONTRADICTORY',
            'TEMPORAL_CHANGE',
            'UNRELATED',
            'UNCERTAIN',
            'SUPERSEDES'
        )),
    evidence_assertion_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    explanation TEXT NOT NULL DEFAULT '',
    requires_resolution BOOLEAN NOT NULL DEFAULT FALSE,
    resolution_status TEXT NOT NULL DEFAULT 'PENDING'
        CONSTRAINT chk_ar_resolution_status
        CHECK (resolution_status IN (
            'PENDING',
            'RESOLVED',
            'SUPERSEDED_BY_EDIT',
            'DISCARDED'
        )),
    resolution_action TEXT
        CONSTRAINT chk_ar_resolution_action
        CHECK (
            resolution_action IS NULL
            OR resolution_action IN ('KEEP_BOTH', 'REPLACE_EXISTING', 'MERGE', 'DISCARD_NEW')
        ),
    decision_actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
    decision_at TIMESTAMPTZ,
    decision_revision INTEGER CHECK (decision_revision IS NULL OR decision_revision >= 1),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_ar_incoming_assertion_tenant
        FOREIGN KEY (incoming_assertion_id, workspace_id, user_id)
        REFERENCES knowledge_assertions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ar_existing_assertion_tenant
        FOREIGN KEY (existing_assertion_id, workspace_id, user_id)
        REFERENCES knowledge_assertions(id, workspace_id, user_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memory_version_assertions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    assertion_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    inclusion_status TEXT NOT NULL DEFAULT 'INCLUDED'
        CONSTRAINT chk_mva_inclusion_status
        CHECK (inclusion_status IN ('INCLUDED', 'SUPERSEDED', 'EXCLUDED')),
    superseded_by_assertion_id UUID,
    relationship_id UUID REFERENCES assertion_relationships(id) ON DELETE SET NULL,
    decision_actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
    decision_at TIMESTAMPTZ,
    decision_revision INTEGER CHECK (decision_revision IS NULL OR decision_revision >= 1),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_mva_assertion_tenant
        FOREIGN KEY (assertion_id, workspace_id, user_id)
        REFERENCES knowledge_assertions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_mva_version_assertion UNIQUE (item_version_id, assertion_id)
);

CREATE TABLE IF NOT EXISTS knowledge_index_builds (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    manifest_fingerprint TEXT NOT NULL,
    manifest_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    expected_summary_count INTEGER NOT NULL DEFAULT 0 CHECK (expected_summary_count >= 0),
    expected_chunk_count INTEGER NOT NULL DEFAULT 0 CHECK (expected_chunk_count >= 0),
    expected_identifier_count INTEGER NOT NULL DEFAULT 0 CHECK (expected_identifier_count >= 0),
    state TEXT NOT NULL DEFAULT 'PENDING'
        CONSTRAINT chk_kib_state
        CHECK (state IN ('PENDING', 'BUILDING', 'VALIDATED', 'ACTIVE', 'FAILED')),
    failure_code TEXT,
    failure_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    validated_at TIMESTAMPTZ,
    activated_at TIMESTAMPTZ,
    failed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_kib_tenant_id UNIQUE (id, workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    build_id UUID NOT NULL,
    item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    source_revision_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    parent_block_id UUID,
    section_heading_path JSONB NOT NULL DEFAULT '[]'::jsonb,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    exact_text TEXT NOT NULL,
    contextual_prefix TEXT NOT NULL DEFAULT '',
    retrieval_text TEXT NOT NULL,
    exact_token_count INTEGER NOT NULL DEFAULT 0 CHECK (exact_token_count >= 0),
    retrieval_token_count INTEGER NOT NULL DEFAULT 0 CHECK (retrieval_token_count >= 0),
    source_spans JSONB NOT NULL DEFAULT '[]'::jsonb,
    qdrant_point_id UUID,
    tsv_simple TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', COALESCE(retrieval_text, ''))) STORED,
    tsv_english TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', COALESCE(retrieval_text, ''))) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_kc_build_tenant
        FOREIGN KEY (build_id, workspace_id, user_id)
        REFERENCES knowledge_index_builds(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_kc_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_knowledge_chunks_build_source_idx UNIQUE (build_id, source_revision_id, chunk_index),
    CONSTRAINT uq_kc_tenant_id UNIQUE (id, workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS knowledge_chunk_identifiers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    build_id UUID NOT NULL,
    chunk_id UUID NOT NULL,
    source_revision_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    exact_identifier TEXT NOT NULL,
    folded_identifier TEXT NOT NULL,
    char_start INTEGER NOT NULL CHECK (char_start >= 0),
    char_end INTEGER NOT NULL,
    CONSTRAINT chk_kci_char_range CHECK (char_start < char_end),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_kci_build_tenant
        FOREIGN KEY (build_id, workspace_id, user_id)
        REFERENCES knowledge_index_builds(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_kci_chunk_tenant
        FOREIGN KEY (chunk_id, workspace_id, user_id)
        REFERENCES knowledge_chunks(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_kci_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE
);

ALTER TABLE items
    ADD COLUMN IF NOT EXISTS active_knowledge_build_id UUID REFERENCES knowledge_index_builds(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS knowledge_revision BIGINT NOT NULL DEFAULT 0;

ALTER TABLE workspaces
    ADD COLUMN IF NOT EXISTS knowledge_revision BIGINT NOT NULL DEFAULT 0;

ALTER TABLE ingest_drafts
    ADD COLUMN IF NOT EXISTS source_revision_id UUID REFERENCES knowledge_source_revisions(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS analyzed_source_revision_id UUID REFERENCES knowledge_source_revisions(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS analyzed_manifest_fingerprint TEXT,
    ADD COLUMN IF NOT EXISTS analyzed_knowledge_revision BIGINT;

ALTER TABLE knowledge_jobs
    ADD COLUMN IF NOT EXISTS source_revision_id UUID REFERENCES knowledge_source_revisions(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS build_id UUID REFERENCES knowledge_index_builds(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS manifest_fingerprint TEXT,
    ADD COLUMN IF NOT EXISTS checkpoint_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS idempotency_key TEXT;

CREATE INDEX IF NOT EXISTS idx_ksr_workspace_user_ingested
    ON knowledge_source_revisions (workspace_id, user_id, ingested_at DESC)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_ksr_exact_sha256
    ON knowledge_source_revisions (workspace_id, user_id, exact_sha256)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_ksr_ingest_id
    ON knowledge_source_revisions (ingest_id)
    WHERE ingest_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_mvs_source_revision
    ON memory_version_sources (source_revision_id);

CREATE INDEX IF NOT EXISTS idx_kb_source_revision_order
    ON knowledge_blocks (source_revision_id, block_order);

CREATE INDEX IF NOT EXISTS idx_ka_source_revision
    ON knowledge_assertions (source_revision_id)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_ka_workspace_user_status
    ON knowledge_assertions (workspace_id, user_id, verification_status, created_at DESC)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_ae_assertion_id
    ON assertion_evidence (assertion_id);

CREATE INDEX IF NOT EXISTS idx_ae_block_id
    ON assertion_evidence (block_id);

CREATE INDEX IF NOT EXISTS idx_ar_workspace_pending
    ON assertion_relationships (workspace_id, user_id, resolution_status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ar_incoming_assertion
    ON assertion_relationships (incoming_assertion_id);

CREATE INDEX IF NOT EXISTS idx_ar_existing_assertion
    ON assertion_relationships (existing_assertion_id);

CREATE INDEX IF NOT EXISTS idx_mva_assertion_id
    ON memory_version_assertions (assertion_id);

CREATE INDEX IF NOT EXISTS idx_mva_version_inclusion
    ON memory_version_assertions (item_version_id, inclusion_status);

CREATE INDEX IF NOT EXISTS idx_kib_item_version_state
    ON knowledge_index_builds (item_version_id, state, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_kib_workspace_state
    ON knowledge_index_builds (workspace_id, user_id, state, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_kib_item_active
    ON knowledge_index_builds (item_id, state)
    WHERE state = 'ACTIVE';

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_tsv_simple_gin
    ON knowledge_chunks USING GIN (tsv_simple);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_tsv_english_gin
    ON knowledge_chunks USING GIN (tsv_english);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_build_id
    ON knowledge_chunks (build_id, chunk_index);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_workspace_item
    ON knowledge_chunks (workspace_id, user_id, item_id, build_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_qdrant_point_id
    ON knowledge_chunks (qdrant_point_id)
    WHERE qdrant_point_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_kci_workspace_exact
    ON knowledge_chunk_identifiers (workspace_id, user_id, exact_identifier);

CREATE INDEX IF NOT EXISTS idx_kci_workspace_folded
    ON knowledge_chunk_identifiers (workspace_id, user_id, folded_identifier);

CREATE INDEX IF NOT EXISTS idx_kci_build_chunk
    ON knowledge_chunk_identifiers (build_id, chunk_id);

CREATE INDEX IF NOT EXISTS idx_items_active_knowledge_build
    ON items (active_knowledge_build_id)
    WHERE active_knowledge_build_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_jobs_idempotency
    ON knowledge_jobs (workspace_id, user_id, job_type, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_knowledge_jobs_build_id
    ON knowledge_jobs (build_id)
    WHERE build_id IS NOT NULL;

-- ============================================================================
-- Migration 0008: V2 Tag Synchronization & Access Hardening
-- ============================================================================

-- 1. Tenant uniqueness on items so child tables can enforce (item_id, workspace_id, user_id) FKs
CREATE UNIQUE INDEX IF NOT EXISTS uq_items_tenant_id
    ON items (id, workspace_id, user_id);

-- 2. Canonical editable topic tags per item (descriptive only, never an authorization input)
CREATE TABLE IF NOT EXISTS knowledge_item_tags (
    item_id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tags TEXT[] NOT NULL DEFAULT '{}'::text[],
    tag_revision BIGINT NOT NULL DEFAULT 1 CHECK (tag_revision >= 1),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_kit_item_tenant
        FOREIGN KEY (item_id, workspace_id, user_id)
        REFERENCES items(id, workspace_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kit_tags_gin
    ON knowledge_item_tags USING GIN (tags);

CREATE INDEX IF NOT EXISTS idx_kit_workspace_user
    ON knowledge_item_tags (workspace_id, user_id);

-- 3. Vector payload sync jobs (one row per item; newer edits raise target_revision)
CREATE TABLE IF NOT EXISTS knowledge_vector_sync_jobs (
    item_id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    target_revision BIGINT NOT NULL CHECK (target_revision >= 1),
    applied_revision BIGINT NOT NULL DEFAULT 0 CHECK (applied_revision >= 0),
    state TEXT NOT NULL DEFAULT 'PENDING'
        CONSTRAINT chk_kvsj_state
        CHECK (state IN ('PENDING', 'RUNNING', 'DONE', 'FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error TEXT,
    locked_by TEXT,
    locked_until TIMESTAMPTZ,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMPTZ,
    CONSTRAINT fk_kvsj_item_tenant
        FOREIGN KEY (item_id, workspace_id, user_id)
        REFERENCES items(id, workspace_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kvsj_claimable
    ON knowledge_vector_sync_jobs (state, next_attempt_at)
    WHERE state IN ('PENDING', 'RUNNING');

-- ============================================================================
-- Migration 0009: V2 Embedding Generations
-- ============================================================================

ALTER TABLE knowledge_index_builds
    ADD COLUMN IF NOT EXISTS embedding_fingerprint TEXT,
    ADD COLUMN IF NOT EXISTS generation_label TEXT;

CREATE INDEX IF NOT EXISTS idx_kib_embedding_fingerprint
    ON knowledge_index_builds (workspace_id, user_id, embedding_fingerprint)
    WHERE state = 'ACTIVE';

-- ============================================================================
-- Migration 0010: Neon Sleep Webhook Inbox & Email Reconciliation
-- ============================================================================

CREATE TABLE IF NOT EXISTS email_webhook_inbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider TEXT NOT NULL DEFAULT 'resend',
    event_id TEXT NOT NULL,
    provider_event_at TIMESTAMPTZ NOT NULL,
    email_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    applied_at TIMESTAMPTZ,
    outbox_id UUID REFERENCES email_outbox(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_email_webhook_inbox_provider_event UNIQUE (provider, event_id)
);

CREATE INDEX IF NOT EXISTS idx_email_webhook_inbox_email_order
    ON email_webhook_inbox (email_id, provider_event_at, created_at);

CREATE INDEX IF NOT EXISTS idx_email_webhook_inbox_unapplied
    ON email_webhook_inbox (email_id, created_at)
    WHERE applied_at IS NULL;

ALTER TABLE email_outbox
    ADD COLUMN IF NOT EXISTS last_provider_event_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS last_event_id TEXT,
    ADD COLUMN IF NOT EXISTS reconciliation_audit JSONB NOT NULL DEFAULT '[]'::jsonb;

CREATE INDEX IF NOT EXISTS idx_email_outbox_resend_message_id
    ON email_outbox (resend_message_id)
    WHERE resend_message_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_email_outbox_accepted_reconcile
    ON email_outbox (accepted_at, created_at)
    WHERE delivery_status IN ('accepted', 'sent') AND delivered_at IS NULL;

-- WikiMe PostgreSQL V1_053 Knowledge Sections, Line Provenance & Parity Counters (Forward-Only Migration 0012)
-- Strictly additive and safe to replay idempotently.

-- 1. Line range and structural metadata on knowledge_blocks
ALTER TABLE knowledge_blocks
    ADD COLUMN IF NOT EXISTS line_start INTEGER,
    ADD COLUMN IF NOT EXISTS line_end INTEGER,
    ADD COLUMN IF NOT EXISTS metadata JSONB NOT NULL DEFAULT '{}'::jsonb;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_kb_line_range'
          AND conrelid = 'knowledge_blocks'::regclass
    ) THEN
        ALTER TABLE knowledge_blocks
            ADD CONSTRAINT chk_kb_line_range
            CHECK (
                line_start IS NULL
                OR line_end IS NULL
                OR (line_start >= 1 AND line_end >= line_start)
            );
    END IF;
END
$$;

-- 2. Canonical source-derived sections (authoritative parent container for child chunks)
CREATE TABLE IF NOT EXISTS knowledge_sections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    build_id UUID NOT NULL,
    item_id UUID NOT NULL,
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    source_revision_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    parent_section_id UUID,
    section_order INTEGER NOT NULL CHECK (section_order >= 0),
    heading_path JSONB NOT NULL DEFAULT '[]'::jsonb,
    sibling_headings JSONB NOT NULL DEFAULT '[]'::jsonb,
    heading_display TEXT NOT NULL DEFAULT '',
    char_start INTEGER NOT NULL CHECK (char_start >= 0),
    char_end INTEGER NOT NULL,
    CONSTRAINT chk_ksec_char_range CHECK (char_start < char_end),
    line_start INTEGER,
    line_end INTEGER,
    CONSTRAINT chk_ksec_line_range CHECK (
        line_start IS NULL
        OR line_end IS NULL
        OR (line_start >= 1 AND line_end >= line_start)
    ),
    exact_text TEXT NOT NULL,
    block_count INTEGER NOT NULL DEFAULT 0 CHECK (block_count >= 0),
    is_link_only BOOLEAN NOT NULL DEFAULT FALSE,
    links_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    strikethrough_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    empty_slots_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    list_items_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    tsv_heading_simple TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple', COALESCE(heading_display, ''))
    ) STORED,
    tsv_heading_english TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('english', COALESCE(heading_display, ''))
    ) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_ksec_build_tenant
        FOREIGN KEY (build_id, workspace_id, user_id)
        REFERENCES knowledge_index_builds(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ksec_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ksec_item_tenant
        FOREIGN KEY (item_id, workspace_id, user_id)
        REFERENCES items(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_ksec_build_source_order UNIQUE (build_id, source_revision_id, section_order),
    CONSTRAINT uq_ksec_tenant_id UNIQUE (id, workspace_id, user_id)
);

-- Self-referencing tenant-safe parent FK added after table creation
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_ksec_parent_tenant'
          AND conrelid = 'knowledge_sections'::regclass
    ) THEN
        ALTER TABLE knowledge_sections
            ADD CONSTRAINT fk_ksec_parent_tenant
            FOREIGN KEY (parent_section_id, workspace_id, user_id)
            REFERENCES knowledge_sections(id, workspace_id, user_id)
            ON DELETE SET NULL (parent_section_id);
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_ksec_tsv_heading_simple_gin
    ON knowledge_sections USING GIN (tsv_heading_simple);

CREATE INDEX IF NOT EXISTS idx_ksec_tsv_heading_english_gin
    ON knowledge_sections USING GIN (tsv_heading_english);

CREATE INDEX IF NOT EXISTS idx_ksec_build_source_order
    ON knowledge_sections (build_id, source_revision_id, section_order);

CREATE INDEX IF NOT EXISTS idx_ksec_workspace_item_build
    ON knowledge_sections (workspace_id, user_id, item_id, build_id);

CREATE INDEX IF NOT EXISTS idx_ksec_parent
    ON knowledge_sections (parent_section_id)
    WHERE parent_section_id IS NOT NULL;

-- 3. Section linkage and line ranges on knowledge_chunks
ALTER TABLE knowledge_chunks
    ADD COLUMN IF NOT EXISTS section_id UUID,
    ADD COLUMN IF NOT EXISTS line_start INTEGER,
    ADD COLUMN IF NOT EXISTS line_end INTEGER;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_kc_section_tenant'
          AND conrelid = 'knowledge_chunks'::regclass
    ) THEN
        ALTER TABLE knowledge_chunks
            ADD CONSTRAINT fk_kc_section_tenant
            FOREIGN KEY (section_id, workspace_id, user_id)
            REFERENCES knowledge_sections(id, workspace_id, user_id)
            ON DELETE SET NULL (section_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_kc_line_range'
          AND conrelid = 'knowledge_chunks'::regclass
    ) THEN
        ALTER TABLE knowledge_chunks
            ADD CONSTRAINT chk_kc_line_range
            CHECK (
                line_start IS NULL
                OR line_end IS NULL
                OR (line_start >= 1 AND line_end >= line_start)
            );
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_section_id
    ON knowledge_chunks (section_id)
    WHERE section_id IS NOT NULL;

-- 4. Parity expectation counter on knowledge_index_builds
ALTER TABLE knowledge_index_builds
    ADD COLUMN IF NOT EXISTS expected_section_count INTEGER NOT NULL DEFAULT 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_kib_expected_section_count'
          AND conrelid = 'knowledge_index_builds'::regclass
    ) THEN
        ALTER TABLE knowledge_index_builds
            ADD CONSTRAINT chk_kib_expected_section_count
            CHECK (expected_section_count >= 0);
    END IF;
END
$$;

-- WikiMe PostgreSQL V1_053 Three-Layer Source-Preserving Ingestion Model (Forward-Only Migration 0013)
-- Strictly additive and safe to replay idempotently.

-- 1. Independent multi-source ingestion batches
CREATE TABLE IF NOT EXISTS ingest_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    conversation_id UUID REFERENCES conversations(id) ON DELETE SET NULL,
    source_count INTEGER NOT NULL DEFAULT 0 CHECK (source_count >= 0),
    rejected_files_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_ingest_batches_tenant_id UNIQUE (id, workspace_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_ingest_batches_workspace_created
    ON ingest_batches (workspace_id, user_id, created_at DESC);

-- 2. Extend ingest_drafts for batch membership, 5-state UX, enrichment status, and editable tags
ALTER TABLE ingest_drafts
    ADD COLUMN IF NOT EXISTS batch_id UUID,
    ADD COLUMN IF NOT EXISTS source_state TEXT NOT NULL DEFAULT 'received',
    ADD COLUMN IF NOT EXISTS enrichment_status TEXT NOT NULL DEFAULT 'pending',
    ADD COLUMN IF NOT EXISTS needs_review_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS suggested_tags TEXT[] NOT NULL DEFAULT '{}'::text[];

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_ingest_drafts_batch_tenant'
          AND conrelid = 'ingest_drafts'::regclass
    ) THEN
        ALTER TABLE ingest_drafts
            ADD CONSTRAINT fk_ingest_drafts_batch_tenant
            FOREIGN KEY (batch_id, workspace_id, user_id)
            REFERENCES ingest_batches(id, workspace_id, user_id)
            ON DELETE SET NULL (batch_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_ingest_drafts_source_state'
          AND conrelid = 'ingest_drafts'::regclass
    ) THEN
        ALTER TABLE ingest_drafts
            ADD CONSTRAINT chk_ingest_drafts_source_state
            CHECK (source_state IN ('received', 'source_searchable', 'organizing', 'needs_review', 'failed'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_ingest_drafts_enrichment_status'
          AND conrelid = 'ingest_drafts'::regclass
    ) THEN
        ALTER TABLE ingest_drafts
            ADD CONSTRAINT chk_ingest_drafts_enrichment_status
            CHECK (enrichment_status IN ('pending', 'running', 'completed', 'degraded_unknown', 'skipped', 'failed'));
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_ingest_drafts_batch_id
    ON ingest_drafts (batch_id)
    WHERE batch_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ingest_drafts_source_state
    ON ingest_drafts (workspace_id, user_id, source_state, updated_at DESC);

-- 3. Extend upload_sources with extraction completeness and per-page honesty
ALTER TABLE upload_sources
    ADD COLUMN IF NOT EXISTS extraction_completeness TEXT NOT NULL DEFAULT 'complete',
    ADD COLUMN IF NOT EXISTS extracted_page_count INTEGER,
    ADD COLUMN IF NOT EXISTS unreadable_pages JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS extraction_warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS extractor_engine TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_upload_sources_extraction_completeness'
          AND conrelid = 'upload_sources'::regclass
    ) THEN
        ALTER TABLE upload_sources
            ADD CONSTRAINT chk_upload_sources_extraction_completeness
            CHECK (extraction_completeness IN ('complete', 'partial', 'failed'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_upload_sources_extracted_page_count'
          AND conrelid = 'upload_sources'::regclass
    ) THEN
        ALTER TABLE upload_sources
            ADD CONSTRAINT chk_upload_sources_extracted_page_count
            CHECK (extracted_page_count IS NULL OR extracted_page_count >= 0);
    END IF;
END
$$;

-- 4. Extend knowledge_source_revisions with origin/attribution/completeness metadata
ALTER TABLE knowledge_source_revisions
    ADD COLUMN IF NOT EXISTS origin_type TEXT,
    ADD COLUMN IF NOT EXISTS attributed_author TEXT,
    ADD COLUMN IF NOT EXISTS stated_source_date TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS extraction_completeness TEXT NOT NULL DEFAULT 'complete',
    ADD COLUMN IF NOT EXISTS unreadable_pages JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS is_partial_source BOOLEAN NOT NULL DEFAULT FALSE;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_ksr_extraction_completeness'
          AND conrelid = 'knowledge_source_revisions'::regclass
    ) THEN
        ALTER TABLE knowledge_source_revisions
            ADD CONSTRAINT chk_ksr_extraction_completeness
            CHECK (extraction_completeness IN ('complete', 'partial', 'failed'));
    END IF;
END
$$;

-- 5. Layer 2: Source-linked knowledge units with strict attribution, epistemic status, and 4-way temporal separation
CREATE TABLE IF NOT EXISTS knowledge_units (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    build_id UUID NOT NULL,
    item_id UUID NOT NULL,
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    source_revision_id UUID NOT NULL,
    section_id UUID,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    extraction_origin TEXT NOT NULL
        CONSTRAINT chk_ku_extraction_origin
        CHECK (extraction_origin IN ('deterministic_structural', 'bounded_ai', 'user_correction')),
    unit_type TEXT NOT NULL
        CONSTRAINT chk_ku_unit_type
        CHECK (unit_type IN (
            'fact', 'plan', 'preference', 'decision', 'task', 'event',
            'reference', 'quote', 'list_item', 'table_row', 'blank_slot'
        )),
    subject TEXT NOT NULL DEFAULT '',
    subject_scope TEXT NOT NULL DEFAULT 'unknown'
        CONSTRAINT chk_ku_subject_scope
        CHECK (subject_scope IN ('self_personal', 'third_party', 'general_reference', 'unknown')),
    attributed_speaker TEXT,
    epistemic_status TEXT NOT NULL DEFAULT 'unknown'
        CONSTRAINT chk_ku_epistemic_status
        CHECK (epistemic_status IN (
            'planned', 'completed', 'suggested', 'quoted',
            'active', 'struck_through', 'disputed', 'historical', 'unknown'
        )),
    -- Strict 4-way temporal separation (unknown dates remain NULL)
    stated_source_date TIMESTAMPTZ,
    event_at TIMESTAMPTZ,
    due_at TIMESTAMPTZ,
    valid_from TIMESTAMPTZ,
    valid_to TIMESTAMPTZ,
    date_precision TEXT NOT NULL DEFAULT 'none'
        CONSTRAINT chk_ku_date_precision
        CHECK (date_precision IN ('none', 'exact_timestamp', 'exact_date', 'month', 'year', 'relative_unresolved')),
    raw_time_expression TEXT,
    exact_text TEXT NOT NULL,
    related_entities JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_spans JSONB NOT NULL DEFAULT '[]'::jsonb,
    confidence NUMERIC(4, 3) CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    publication_state TEXT NOT NULL DEFAULT 'AUTO_PUBLISHED'
        CONSTRAINT chk_ku_publication_state
        CHECK (publication_state IN ('AUTO_PUBLISHED', 'NEEDS_REVIEW', 'USER_CONFIRMED', 'REJECTED', 'HISTORICAL', 'DISPUTED')),
    review_reason TEXT,
    superseded_by_unit_id UUID,
    qdrant_point_id UUID,
    contextual_prefix TEXT NOT NULL DEFAULT '',
    retrieval_text TEXT NOT NULL,
    tsv_simple TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', COALESCE(retrieval_text, ''))) STORED,
    tsv_english TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', COALESCE(retrieval_text, ''))) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_ku_build_tenant
        FOREIGN KEY (build_id, workspace_id, user_id)
        REFERENCES knowledge_index_builds(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ku_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ku_item_tenant
        FOREIGN KEY (item_id, workspace_id, user_id)
        REFERENCES items(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ku_section_tenant
        FOREIGN KEY (section_id, workspace_id, user_id)
        REFERENCES knowledge_sections(id, workspace_id, user_id)
        ON DELETE SET NULL (section_id),
    CONSTRAINT uq_ku_tenant_id UNIQUE (id, workspace_id, user_id)
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_ku_superseded_by_tenant'
          AND conrelid = 'knowledge_units'::regclass
    ) THEN
        ALTER TABLE knowledge_units
            ADD CONSTRAINT fk_ku_superseded_by_tenant
            FOREIGN KEY (superseded_by_unit_id, workspace_id, user_id)
            REFERENCES knowledge_units(id, workspace_id, user_id)
            ON DELETE SET NULL (superseded_by_unit_id);
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_ku_tsv_simple_gin
    ON knowledge_units USING GIN (tsv_simple);

CREATE INDEX IF NOT EXISTS idx_ku_tsv_english_gin
    ON knowledge_units USING GIN (tsv_english);

CREATE INDEX IF NOT EXISTS idx_ku_workspace_pub_state
    ON knowledge_units (workspace_id, user_id, publication_state, item_id);

CREATE INDEX IF NOT EXISTS idx_ku_build_section
    ON knowledge_units (build_id, section_id);

CREATE INDEX IF NOT EXISTS idx_ku_qdrant_point_id
    ON knowledge_units (qdrant_point_id)
    WHERE qdrant_point_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ku_review_pending
    ON knowledge_units (workspace_id, user_id, created_at DESC)
    WHERE publication_state = 'NEEDS_REVIEW';

-- 6. Layer 3: Retrieval-only section summaries (never citable evidence)
CREATE TABLE IF NOT EXISTS knowledge_section_summaries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    build_id UUID NOT NULL,
    item_id UUID NOT NULL,
    source_revision_id UUID NOT NULL,
    section_id UUID,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    summary_text TEXT NOT NULL,
    source_spans JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_retrieval_aid BOOLEAN NOT NULL DEFAULT TRUE
        CONSTRAINT chk_kss_retrieval_aid_only CHECK (is_retrieval_aid = TRUE),
    qdrant_point_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_kss_build_tenant
        FOREIGN KEY (build_id, workspace_id, user_id)
        REFERENCES knowledge_index_builds(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_kss_source_revision_tenant
        FOREIGN KEY (source_revision_id, workspace_id, user_id)
        REFERENCES knowledge_source_revisions(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_kss_item_tenant
        FOREIGN KEY (item_id, workspace_id, user_id)
        REFERENCES items(id, workspace_id, user_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_kss_section_tenant
        FOREIGN KEY (section_id, workspace_id, user_id)
        REFERENCES knowledge_sections(id, workspace_id, user_id)
        ON DELETE SET NULL (section_id),
    CONSTRAINT uq_kss_tenant_id UNIQUE (id, workspace_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_kss_build_id
    ON knowledge_section_summaries (build_id);

CREATE INDEX IF NOT EXISTS idx_kss_workspace_item
    ON knowledge_section_summaries (workspace_id, user_id, item_id);

-- 7. Parity unit count expectation on knowledge_index_builds
ALTER TABLE knowledge_index_builds
    ADD COLUMN IF NOT EXISTS expected_unit_count INTEGER NOT NULL DEFAULT 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_kib_expected_unit_count'
          AND conrelid = 'knowledge_index_builds'::regclass
    ) THEN
        ALTER TABLE knowledge_index_builds
            ADD CONSTRAINT chk_kib_expected_unit_count
            CHECK (expected_unit_count >= 0);
    END IF;
END
$$;

-- 8. Extend knowledge_jobs job_type CHECK constraint for three-layer ingestion & backfill
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_knowledge_jobs_type'
          AND conrelid = 'knowledge_jobs'::regclass
    ) THEN
        ALTER TABLE knowledge_jobs DROP CONSTRAINT chk_knowledge_jobs_type;
    END IF;

    ALTER TABLE knowledge_jobs
        ADD CONSTRAINT chk_knowledge_jobs_type
        CHECK (job_type IN (
            'PROCESS_UPLOAD',
            'PUBLISH_MEMORY',
            'REBUILD_VECTORS',
            'CLEANUP_EXPIRED_DRAFTS',
            'INGEST_SOURCE_INDEX',
            'ENRICH_SOURCE_UNITS',
            'BACKFILL_GENERATION'
        ));
END
$$;

-- WikiMe PostgreSQL V1_053 Generation Manifest & Workspace Routing (Forward-Only Migration 0014)
-- Strictly additive and safe to replay idempotently.

-- 1. Embedding/index generations with parity status and lifecycle state
CREATE TABLE IF NOT EXISTS knowledge_generations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_label TEXT UNIQUE NOT NULL,
    collection_name TEXT NOT NULL,
    embedding_provider TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    embedding_fingerprint TEXT NOT NULL,
    embedding_dimension INTEGER NOT NULL
        CONSTRAINT chk_kg_embedding_dimension CHECK (embedding_dimension > 0),
    status TEXT NOT NULL DEFAULT 'BUILDING'
        CONSTRAINT chk_kg_status
        CHECK (status IN ('BUILDING', 'VALIDATED', 'ACTIVE', 'ROLLBACK', 'RETIRED')),
    parity_status TEXT NOT NULL DEFAULT 'PENDING'
        CONSTRAINT chk_kg_parity_status
        CHECK (parity_status IN ('PENDING', 'PASSED', 'FAILED')),
    parity_report JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    validated_at TIMESTAMPTZ,
    activated_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 2. Manifest mapping each (generation, item, source_revision) to its active build
CREATE TABLE IF NOT EXISTS knowledge_generation_builds (
    generation_id UUID NOT NULL REFERENCES knowledge_generations(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    item_id UUID NOT NULL,
    item_version_id UUID NOT NULL,
    source_revision_id UUID NOT NULL,
    build_id UUID NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (generation_id, item_id, source_revision_id),
    CONSTRAINT fk_kgb_build_tenant
        FOREIGN KEY (build_id, workspace_id, user_id)
        REFERENCES knowledge_index_builds(id, workspace_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kgb_gen_ws_active
    ON knowledge_generation_builds (generation_id, workspace_id, user_id, build_id)
    WHERE is_active = TRUE;

-- 3. Per-workspace atomic generation route pointer with optimistic concurrency version
CREATE TABLE IF NOT EXISTS workspace_generation_routes (
    workspace_id UUID PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
    active_generation_id UUID NOT NULL REFERENCES knowledge_generations(id),
    previous_generation_id UUID REFERENCES knowledge_generations(id),
    dual_index_generation_id UUID REFERENCES knowledge_generations(id),
    route_version BIGINT NOT NULL DEFAULT 1
        CONSTRAINT chk_wgr_route_version CHECK (route_version >= 1),
    updated_by TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
