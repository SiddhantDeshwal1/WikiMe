# WikiMe Database Schemas & DDL Specification

## Approved logical schema additions — pending migrations

See the [canonical design](../../../docs/architecture/text-knowledge-design.md) for source revisions, structural blocks, evidence-linked assertions, relationship records, index-build manifests, and approved-answer provenance. Use exact UTF-8 content hashes, separate approximate fingerprints, Unicode code-point half-open source spans, and versioned processing metadata. Proposed Qdrant metadata includes source revision and index-build IDs alongside tenant/version/chunk references. Use forward-only compatible migrations and separate rebuild generations. **The DDL below remains the implemented baseline; this update creates no tables or migration files.**

This document provides the authoritative PostgreSQL DDL scripts (`0001`–`0004`) and Qdrant vector collection definitions (`wikime_memories_v1_2048`) for the WikiMe data layer. *(Redis RediSearch semantic query caching is deferred for later evaluation and not provisioned in v1.)*

---

## 1. PostgreSQL Relational DDL

The relational database enforces enterprise tenancy, user identity, workspace permissions, conflict records, and an immutable cryptographic audit ledger.

### 1.1 Core Extensions & Utilities

```sql
-- Enable UUID generation
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- Auto-update updated_at timestamp function
CREATE OR REPLACE FUNCTION trigger_set_timestamp()
RETURNS TRIGGER AS $$
BEGIN
  NEW.updated_at = NOW();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
```

---

### 1.2 Organizations Table

Represents the top-level enterprise billing and administrative tenant boundary.

```sql
CREATE TABLE organizations (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL UNIQUE,
    billing_tier VARCHAR(50) NOT NULL DEFAULT 'FREE', -- FREE, PRO, ENTERPRISE
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TRIGGER set_timestamp_organizations
BEFORE UPDATE ON organizations
FOR EACH ROW
EXECUTE FUNCTION trigger_set_timestamp();

CREATE INDEX idx_organizations_slug ON organizations(slug);
```

---

### 1.3 Workspaces Table

Teams or distinct collaboration spaces within an organization.

```sql
CREATE TABLE workspaces (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL,
    settings JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_org_workspace_slug UNIQUE (org_id, slug)
);

CREATE TRIGGER set_timestamp_workspaces
BEFORE UPDATE ON workspaces
FOR EACH ROW
EXECUTE FUNCTION trigger_set_timestamp();

CREATE INDEX idx_workspaces_org_id ON workspaces(org_id);
```

---

### 1.4 Users Table (`0001_initial_auth_schema.sql` + `0002_signup_oauth_and_outbox.sql`)

Global user accounts and identity records. Password credentials are stored separately in `user_credentials` so users created via OAuth have no dummy password row. Existing and seeded users have `email_verified_at` backfilled as verified.

```sql
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(320) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    email_verified_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TRIGGER set_timestamp_users
BEFORE UPDATE ON users
FOR EACH ROW
EXECUTE FUNCTION trigger_set_timestamp();

CREATE UNIQUE INDEX uq_users_email_lower ON users (LOWER(email));
```

---

### 1.4b User Credentials & Stateful Refresh Sessions (`0001_initial_auth_schema.sql`)

Separates Argon2id password hashes and per-account lockout tracking from `users`, and stores opaque CSPRNG refresh tokens (`wikime_refresh` cookie) as SHA-256 `token_hash` values with `family_id` rotation and token-reuse detection.

```sql
CREATE TABLE user_credentials (
    user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    password_hash TEXT NOT NULL, -- Argon2id
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE refresh_sessions (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    family_id UUID NOT NULL,
    token_hash CHAR(64) NOT NULL UNIQUE, -- SHA-256 of opaque wikime_refresh cookie
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ NULL,
    replaced_by_id UUID NULL REFERENCES refresh_sessions(id) ON DELETE SET NULL,
    ip_address VARCHAR(64) NULL,
    user_agent TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_refresh_sessions_user_id ON refresh_sessions(user_id);
CREATE INDEX idx_refresh_sessions_family_id ON refresh_sessions(family_id);
```

---

### 1.4c Email OTP Signup, OAuth Identities, Exchange Codes & Email Outbox (`0002_signup_oauth_and_outbox.sql` + `0003_outbox_worker_lease_and_delivery.sql`)

Supports staged email OTP verification (zero premature `users`/workspace creation), immutable-subject OAuth linking (`google` `sub`, `github` numeric `id`), browser-bound PKCE (`S256`) state, 60-second one-use session exchange codes, and durable multi-instance `wikime-outbox-worker` welcome email delivery (`WikiMe <welcome-no-reply@wikime.dev>`).

```sql
-- Pending email OTP signups (no user, workspace, or session until consumed)
CREATE TABLE signup_challenges (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(320) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    password_hash TEXT NOT NULL,        -- Argon2id
    otp_hash VARCHAR(64) NOT NULL,      -- Keyed HMAC-SHA256
    expires_at TIMESTAMPTZ NOT NULL,    -- 10-minute TTL
    resend_available_at TIMESTAMPTZ NOT NULL, -- 60-second cooldown
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    consumed_at TIMESTAMPTZ NULL,
    invalidated_at TIMESTAMPTZ NULL,
    ip_address VARCHAR(64) NULL,
    user_agent TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX uq_signup_challenges_active_email
ON signup_challenges (LOWER(email))
WHERE consumed_at IS NULL AND invalidated_at IS NULL;

-- Connected external OAuth identities (stores immutable provider subject IDs only; never provider tokens)
CREATE TABLE oauth_identities (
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

-- Short-lived one-use OAuth authorization state + PKCE (S256) + OIDC nonce + browser cookie binding
CREATE TABLE oauth_states (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    state_hash VARCHAR(64) NOT NULL UNIQUE,
    browser_binding_hash VARCHAR(64) NOT NULL, -- SHA-256 of HttpOnly wikime_oauth_state cookie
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

-- 60-second one-use backend session exchange codes redeemed by /auth/callback
CREATE TABLE auth_exchange_codes (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    code_hash VARCHAR(64) NOT NULL UNIQUE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider VARCHAR(32) NOT NULL CHECK (provider IN ('google', 'github')),
    intent VARCHAR(32) NOT NULL CHECK (intent IN ('authenticate', 'link')),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Retryable transactional email outbox (e.g., welcome:{user_id})
-- Includes 0003_outbox_worker_lease_and_delivery.sql lease & provider-delivery columns
CREATE TABLE email_outbox (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipient_email VARCHAR(320) NOT NULL,
    recipient_name VARCHAR(255) NOT NULL DEFAULT '',
    template_type VARCHAR(64) NOT NULL DEFAULT 'welcome',
    event_key VARCHAR(255) NOT NULL UNIQUE, -- welcome:{user_id}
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

CREATE INDEX idx_email_outbox_pending ON email_outbox (delivery_status, next_attempt_at)
WHERE delivery_status IN ('pending', 'failed');

-- Partial index added by 0003_outbox_worker_lease_and_delivery.sql for due-row polling & stale-lease recovery
CREATE INDEX idx_email_outbox_worker_due ON email_outbox (next_attempt_at, lease_expires_at)
WHERE delivery_status IN ('pending', 'failed', 'sending', 'needs_reconciliation');
```

**Migration `0003_outbox_worker_lease_and_delivery.sql` Highlights:**
- Adds multi-instance worker lease columns (`claim_owner`, `claimed_at`, `lease_expires_at`) so `wikime-outbox-worker` (`python -m app.auth.worker`) can atomically claim due rows via `FOR UPDATE SKIP LOCKED` and reclaim expired leases on crashed workers.
- Separates API acceptance (`accepted_at`, `delivery_status = 'accepted'`) from confirmed provider inbox delivery (`delivered_at`, `delivery_status = 'delivered'`), tracking `provider_delivery_status` and `last_event_type`.
- Tracks `idempotency_window_expires_at` (24-hour Resend idempotency window) and expands `delivery_status` with `'accepted'`, `'delivered'`, `'needs_reconciliation'`, and `'dead_letter'`.
- Adds partial index `idx_email_outbox_worker_due` to keep worker polling and stale-lease scans selective.

---

### 1.5 Workspace Memberships Table (RBAC)

Maps users to workspaces with strict role-based access control (`OWNER`, `ADMIN`, `EDITOR`, `VIEWER`).

```sql
CREATE TYPE workspace_role AS ENUM ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER');

CREATE TABLE workspace_members (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role workspace_role NOT NULL DEFAULT 'VIEWER',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_workspace_member UNIQUE (workspace_id, user_id)
);

CREATE TRIGGER set_timestamp_workspace_members
BEFORE UPDATE ON workspace_members
FOR EACH ROW
EXECUTE FUNCTION trigger_set_timestamp();

CREATE INDEX idx_workspace_members_user ON workspace_members(user_id);
CREATE INDEX idx_workspace_members_workspace ON workspace_members(workspace_id);
```

---

### 1.6 Items Table & Knowledge Ingestion / Recall Tables (`0004_knowledge_ingestion_and_recall.sql`)

`0004_knowledge_ingestion_and_recall.sql` extends `items` (and `audit_logs`) cleanly via `ADD COLUMN IF NOT EXISTS` and adds the versioned knowledge, bounded upload/draft, FTS chunk, PostgreSQL job queue, conflict, conversation, and idempotency tables:

```sql
-- 1.6a items (extended via ADD COLUMN IF NOT EXISTS)
ALTER TABLE items
    ADD COLUMN IF NOT EXISTS org_id UUID NULL REFERENCES organizations(id) ON DELETE CASCADE,
    ADD COLUMN IF NOT EXISTS source_kind TEXT NOT NULL DEFAULT 'upload',
    ADD COLUMN IF NOT EXISTS lifecycle_status TEXT NOT NULL DEFAULT 'DRAFT'
        CHECK (lifecycle_status IN (
            'DRAFT', 'AWAITING_REVIEW', 'INDEXING', 'INDEXED',
            'DISCARDED', 'SUPERSEDED', 'DELETED', 'FAILED'
        )),
    ADD COLUMN IF NOT EXISTS current_version_id UUID NULL,
    ADD COLUMN IF NOT EXISTS normalized_content_hash TEXT NULL,
    ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ NULL;

-- 1.6b item_versions (immutable versioned memory snapshots)
CREATE TABLE IF NOT EXISTS item_versions (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    version_number INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    topics JSONB NOT NULL DEFAULT '[]'::jsonb,
    entities JSONB NOT NULL DEFAULT '[]'::jsonb,
    claims JSONB NOT NULL DEFAULT '[]'::jsonb,
    extracted_text TEXT NOT NULL,
    normalized_content_hash TEXT NOT NULL,
    model_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL,
    created_from_version_id UUID NULL REFERENCES item_versions(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    approved_at TIMESTAMPTZ NULL,
    indexed_at TIMESTAMPTZ NULL,
    CONSTRAINT uq_item_version_number UNIQUE (item_id, version_number)
);

-- 1.6c ingest_drafts (review-before-index state machine)
CREATE TABLE IF NOT EXISTS ingest_drafts (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    item_id UUID NULL REFERENCES items(id) ON DELETE SET NULL,
    item_version_id UUID NULL REFERENCES item_versions(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED'
        CHECK (status IN (
            'QUEUED', 'EXTRACTING', 'ANALYZING', 'AWAITING_REVIEW',
            'INDEXING', 'INDEXED', 'DISCARDED', 'FAILED'
        )),
    review_revision INTEGER NOT NULL DEFAULT 1,
    raw_text_input TEXT NULL,
    proposed_title TEXT NULL,
    proposed_summary TEXT NULL,
    proposed_topics JSONB NOT NULL DEFAULT '[]'::jsonb,
    proposed_entities JSONB NOT NULL DEFAULT '[]'::jsonb,
    proposed_claims JSONB NOT NULL DEFAULT '[]'::jsonb,
    warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    analyzed_at TIMESTAMPTZ NULL,
    failure_stage TEXT NULL,
    failure_code TEXT NULL,
    failure_message TEXT NULL,
    retryable BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '7 days'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 1.6d upload_sources (validated files stored in private wikime_uploads_data)
CREATE TABLE IF NOT EXISTS upload_sources (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    ingest_id UUID NOT NULL REFERENCES ingest_drafts(id) ON DELETE CASCADE,
    item_id UUID NULL REFERENCES items(id) ON DELETE SET NULL,
    item_version_id UUID NULL REFERENCES item_versions(id) ON DELETE SET NULL,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('pasted_text', 'file')),
    original_filename TEXT NULL,
    declared_mime TEXT NULL,
    detected_mime TEXT NULL,
    byte_size BIGINT NOT NULL DEFAULT 0,
    sha256_hash TEXT NOT NULL,
    storage_key TEXT NULL,
    page_count INTEGER NULL,
    char_count INTEGER NOT NULL DEFAULT 0,
    extraction_status TEXT NOT NULL DEFAULT 'PENDING',
    extraction_error_code TEXT NULL,
    extraction_error_message TEXT NULL,
    extraction_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    expires_at TIMESTAMPTZ NULL,
    deleted_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 1.6e memory_chunks (400-token/50-overlap chunks + weighted simple+english FTS)
CREATE TABLE IF NOT EXISTS memory_chunks (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    item_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    upload_source_id UUID NULL REFERENCES upload_sources(id) ON DELETE SET NULL,
    source_filename TEXT NULL,
    chunk_index INTEGER NOT NULL,
    page_number INTEGER NULL,
    section_heading TEXT NULL,
    paragraph_start INTEGER NULL,
    paragraph_end INTEGER NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    token_count INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    tsv TSVECTOR GENERATED ALWAYS AS (
        setweight(to_tsvector('simple', COALESCE(section_heading, '') || ' ' || COALESCE(source_filename, '')), 'A')
        || setweight(to_tsvector('simple', chunk_text), 'B')
        || setweight(to_tsvector('english', chunk_text), 'C')
    ) STORED,
    qdrant_point_id UUID NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_memory_chunk_version_idx UNIQUE (item_version_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_memory_chunks_tsv ON memory_chunks USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_memory_chunks_tenant_version ON memory_chunks (workspace_id, user_id, item_version_id);

-- 1.6f knowledge_jobs (PostgreSQL FOR UPDATE SKIP LOCKED job queue)
CREATE TABLE IF NOT EXISTS knowledge_jobs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    ingest_id UUID NULL REFERENCES ingest_drafts(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_type TEXT NOT NULL CHECK (job_type IN ('PROCESS_UPLOAD', 'PUBLISH_MEMORY', 'REBUILD_VECTORS', 'CLEANUP_EXPIRED_DRAFTS')),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'completed', 'failed', 'dead_letter', 'cancelled')),
    target_revision INTEGER NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    claim_owner TEXT NULL,
    claimed_at TIMESTAMPTZ NULL,
    lease_expires_at TIMESTAMPTZ NULL,
    heartbeat_at TIMESTAMPTZ NULL,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_stage TEXT NULL,
    last_error_code TEXT NULL,
    last_error_message TEXT NULL,
    retryable BOOLEAN NOT NULL DEFAULT TRUE,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_knowledge_jobs_due ON knowledge_jobs (status, next_attempt_at, lease_expires_at)
WHERE status IN ('queued', 'running', 'failed');
```

---

### 1.7 Conflicts, Conversations & Idempotency Tables (`0004_knowledge_ingestion_and_recall.sql`)

Tracks overlap warnings (`0.80..0.90`), mandatory conflicts (`>=0.90` / exact hash duplicate) across `upload_review` and `publish_recheck`, durable grounded chat conversations, and replay-safe API idempotency keys:

```sql
CREATE TABLE IF NOT EXISTS conflicts (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    ingest_id UUID NOT NULL REFERENCES ingest_drafts(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    existing_item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    existing_version_id UUID NOT NULL REFERENCES item_versions(id) ON DELETE CASCADE,
    review_revision INTEGER NOT NULL,
    conflict_scope TEXT NOT NULL CHECK (conflict_scope IN ('upload_review', 'publish_recheck')),
    match_kind TEXT NOT NULL,
    similarity_score DOUBLE PRECISION NOT NULL,
    requires_resolution BOOLEAN NOT NULL DEFAULT FALSE,
    claim_comparison JSONB NOT NULL DEFAULT '{}'::jsonb,
    resolution_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (resolution_status IN ('PENDING', 'RESOLVED', 'SUPERSEDED_BY_EDIT', 'DISCARDED')),
    resolution_action TEXT NULL
        CHECK (resolution_action IN ('KEEP_BOTH', 'REPLACE_EXISTING', 'MERGE', 'DISCARD_NEW')),
    merged_draft_version_id UUID NULL,
    resolved_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conflicts_ingest_pending ON conflicts (ingest_id, resolution_status);

CREATE TABLE IF NOT EXISTS conversations (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT 'New Chat',
    last_message_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at TIMESTAMPTZ NULL
);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',
    citations JSONB NOT NULL DEFAULT '[]'::jsonb,
    retrieval_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    client_request_id TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ NULL
);

CREATE TABLE IF NOT EXISTS api_idempotency_keys (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_status INTEGER NOT NULL,
    response_body JSONB NOT NULL DEFAULT '{}'::jsonb,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_api_idempotency UNIQUE (user_id, workspace_id, scope, idempotency_key)
);
```

---

### 1.8 Audit Logs Table (Cryptographically Chained Immutable Ledger)

Append-only table recording security, mutation, and query events. Each row computes a SHA-256 hash chaining back to the previous record (`prev_hash`), ensuring complete tamper-evidence.

```sql
CREATE TABLE audit_logs (
    id BIGSERIAL PRIMARY KEY,
    event_id UUID NOT NULL UNIQUE DEFAULT uuid_generate_v4(),
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    org_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    actor_id UUID NOT NULL,
    action VARCHAR(100) NOT NULL, -- e.g., 'INGEST_ITEM', 'DELETE_ITEM', 'RESOLVE_CONFLICT', 'ROLE_CHANGE'
    resource_type VARCHAR(50) NOT NULL, -- 'item', 'workspace', 'conflict', 'user'
    resource_id VARCHAR(100) NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    client_ip INET NULL,
    user_agent TEXT NULL,
    prev_hash CHAR(64) NOT NULL,
    current_hash CHAR(64) NOT NULL
);

-- Indexes for audit query exploration
CREATE INDEX idx_audit_logs_workspace_timestamp ON audit_logs(workspace_id, timestamp DESC);
CREATE INDEX idx_audit_logs_actor ON audit_logs(actor_id);
CREATE INDEX idx_audit_logs_event_id ON audit_logs(event_id);

-- Enforce Strict Immutability: Block UPDATE and DELETE queries
CREATE OR REPLACE FUNCTION enforce_audit_immutability()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs table is append-only: UPDATE and DELETE operations are strictly prohibited';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_audit_logs_immutable
BEFORE UPDATE OR DELETE ON audit_logs
FOR EACH ROW
EXECUTE FUNCTION enforce_audit_immutability();
```

#### Hash Chaining Formula & Verification

The `current_hash` is computed as:
$$\text{current\_hash} = \text{SHA256}(\text{prev\_hash} \,||\, \text{timestamp} \,||\, \text{org\_id} \,||\, \text{workspace\_id} \,||\, \text{actor\_id} \,||\, \text{action} \,||\, \text{resource\_id} \,||\, \text{SHA256}(\text{payload}))$$

- **Genesis Hash**: For the first row (`id = 1`), `prev_hash` is initialized to 64 zeros:  
  `0000000000000000000000000000000000000000000000000000000000000000`.
- **Integrity Audit**: A nightly job recalculates the chain from row $1$ to $N$. If any byte of any prior entry is altered, the entire subsequent chain breaks immediately.

---

## 2. Qdrant Vector Collection Specifications (`wikime_memories_v1_2048`)

### 2.1 Collection Configuration (`wikime_memories_v1_2048`)

Vectors are generated using **`nvidia/nemotron-3.5-embed-1b`** (`2048` dimensions, Cosine distance). Point IDs are deterministic **UUIDv5** values derived from `(item_id, item_version_id, vector_role, chunk_index)` so retries never duplicate points.

```json
{
  "name": "wikime_memories_v1_2048",
  "vectors": {
    "size": 2048,
    "distance": "Cosine",
    "on_disk": true
  },
  "hnsw_config": {
    "m": 16,
    "ef_construct": 100,
    "full_scan_threshold": 1000,
    "on_disk": false
  },
  "optimizers_config": {
    "default_segment_number": 2
  }
}
```

### 2.2 Payload Index Fields

Payload indexes are required on all fields used in pre-filtered search and cleanup clauses:

| Field Name | Type | Index Purpose |
| :--- | :--- | :--- |
| `org_id` | `keyword` | Multi-tenant organization boundary. |
| `workspace_id` | `keyword` | Team/personal workspace isolation boundary. |
| `user_id` | `keyword` | Ownership boundary. |
| `item_id` | `keyword` | Linking vectors to canonical PostgreSQL `items` row and deleting items. |
| `item_version_id` | `keyword` | Enforcing active version matching and cleaning up superseded version vectors. |
| `chunk_id` | `keyword` | Mapping chunk hits back to PostgreSQL `memory_chunks` rows. |
| `vector_role` | `keyword` | Distinguishing `summary` and `chunk` vectors. |
| `status` | `keyword` | Filtering confirmed `INDEXED` vectors only. |

---

### 2.3 Vector Payload Schemas

#### A. Summary Vector (`vector_role: "summary"`)
Embeds the approved title and summary (`input_type: "passage"`) for overlap detection, pre-publish rechecks, and summary recall.

```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "vector": [0.0124, -0.0452, 0.0891, "...(2048 float values)..."],
  "payload": {
    "item_id": "88fbc12a-3341-449e-b52a-9238e818b2a1",
    "item_version_id": "11fbc12a-3341-449e-b52a-9238e818b2a2",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "user_id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
    "vector_role": "summary",
    "status": "INDEXED",
    "title": "PostgreSQL Advisory Locks in Knowledge Publication",
    "indexed_at": "2026-12-10T07:30:15Z"
  }
}
```

#### B. Chunk Vector (`vector_role: "chunk"`)
Embeds 400-token chunks (50-token overlap) of the confirmed document/note. Authoritative chunk text and source provenance are fetched and verified from PostgreSQL `memory_chunks` + `items`.

```json
{
  "id": "550e8400-e29b-41d4-a716-446655440001",
  "vector": [0.0512, 0.0118, -0.0763, "...(2048 float values)..."],
  "payload": {
    "item_id": "88fbc12a-3341-449e-b52a-9238e818b2a1",
    "item_version_id": "11fbc12a-3341-449e-b52a-9238e818b2a2",
    "chunk_id": "3311bfa0-c081-4322-8391-441200981b2a",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "user_id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
    "vector_role": "chunk",
    "chunk_index": 3,
    "status": "INDEXED"
  }
}
```

*(Note: Unconfirmed drafts remain in PostgreSQL `ingest_drafts` / `conflicts` and are never written to Qdrant until user confirmation. Synthetic HyDE vectors are deferred for later evaluation.)*

---

### 1.15 V2 Source Evidence, Assertions, Index Builds & Chunk Identifiers (`0007_v2_source_evidence_and_builds.sql`)

Added alongside baseline `0001`–`0006` tables (`V1_044` Phase 2, preserving `memory_chunks`' unique `(item_version_id, chunk_index)` constraint and existing readers while `KNOWLEDGE_ACCURACY_V2_ENABLED=false`):

| Table | Key Columns & Constraints | Purpose |
| :--- | :--- | :--- |
| `knowledge_source_revisions` | `id`, `(id, workspace_id, user_id)` unique, `source_kind` (`pasted_text`/`file`/`correction`), `exact_text`, `exact_sha256`, `approx_fingerprint`, `predecessor_revision_id`, `provenance_quality`, `ingested_at`, `deleted_at` | Immutable source text revisions with explicit deletion tombstones |
| `memory_version_sources` | `(item_version_id, source_revision_id)` unique, tenant-scoped FK to `knowledge_source_revisions` | Links approved `item_versions` to one or more source revisions (`primary`/`merged`/`correction`) |
| `knowledge_blocks` | `(source_revision_id, block_order)` unique, `block_type`, `heading_path`, `parent_block_id`, `char_start < char_end`, `block_text`, tenant-scoped FK | Deterministic structural blocks with exact half-open Unicode offsets |
| `knowledge_assertions` | `(id, workspace_id, user_id)` unique, `assertion_kind`, `assertion_text`, `polarity`, `conditions`, `quantities_and_units`, `attribution`, `explicit_time`, `verification_status`, `manifest_fingerprint`, `deleted_at` | Source-linked structured assertions with manifest provenance |
| `assertion_evidence` | Tenant-scoped FKs to `knowledge_assertions`, `knowledge_source_revisions`, `knowledge_blocks`, `char_start < char_end`, `quotation` | One-to-many exact source spans per assertion |
| `assertion_relationships` | `incoming_assertion_id <> existing_assertion_id`, tenant-scoped FKs on both sides, `relationship_type`, `requires_resolution`, `resolution_status`, `resolution_action`, `decision_actor_id`, `decision_at`, `decision_revision` | Explicit user decisions & conflict/supersession lineage |
| `memory_version_assertions` | `(item_version_id, assertion_id)` unique, `inclusion_status` (`INCLUDED`/`SUPERSEDED`/`EXCLUDED`), `superseded_by_assertion_id`, `relationship_id`, decision metadata | Per-version assertion inclusion without overwriting unrelated facts |
| `knowledge_index_builds` | `(id, workspace_id, user_id)` unique, `item_id`, `item_version_id`, `manifest_fingerprint`, expected counts, `state` (`PENDING`/`BUILDING`/`VALIDATED`/`ACTIVE`/`FAILED`), timestamps | Independent staged index build generations & safe rollback candidates |
| `knowledge_chunks` | `(build_id, source_revision_id, chunk_index)` unique, `exact_text`, `contextual_prefix`, `retrieval_text`, `source_spans`, generated `tsv_simple` & `tsv_english` GIN columns | Build-scoped chunks separating exact text from derived retrieval context |
| `knowledge_chunk_identifiers` | Tenant-scoped FKs to build/chunk/revision, `exact_identifier`, `folded_identifier`, `char_start < char_end`, `(workspace_id, user_id, build_id, ...)` indexes | Exact case-sensitive & case-folded identifier recall |

Additive columns on baseline tables:
- `items`: `active_knowledge_build_id UUID` (FK `knowledge_index_builds`), `knowledge_revision BIGINT DEFAULT 0`
- `workspaces`: `knowledge_revision BIGINT DEFAULT 0`
- `ingest_drafts`: `source_revision_id`, `analyzed_source_revision_id`, `analyzed_manifest_fingerprint`, `analyzed_knowledge_revision`
- `knowledge_jobs`: `source_revision_id`, `build_id`, `manifest_fingerprint`, `checkpoint_json`, `idempotency_key` (with partial unique index `uq_knowledge_jobs_idempotency`)

### 1.16 V1_049 Chat/Ingest Association, User Model Preferences & Line Provenance (`0011_v1_049_chat_ingest_preferences.sql`)

Forward-only additive schema updates for `V1_049`:
- `ingest_drafts`: adds nullable `conversation_id UUID REFERENCES conversations(id) ON DELETE SET NULL` and partial index `idx_ingest_drafts_conversation_id (conversation_id, updated_at DESC) WHERE conversation_id IS NOT NULL`. Deleting a conversation sets `conversation_id` to `NULL` without deleting saved memories or unassociated triage drafts.
- `users`: adds `preferred_model_profile TEXT NOT NULL DEFAULT 'everyday'` (`'everyday' | 'reasoning'`), `preferred_effort_everyday TEXT NOT NULL DEFAULT 'low'` (`'low' | 'medium' | 'high'`), and `preferred_effort_reasoning TEXT NOT NULL DEFAULT 'high'` (`'low' | 'medium' | 'high'`).
- `memory_chunks`: adds nullable `line_start INTEGER` and `line_end INTEGER` columns for code and structured-text citation line ranges.

---

## 3. Deferred Cache Schema (Redis RediSearch — Not Used in v1)

Redis Stack (`idx:semantic_cache` and `ebrain:cache:dep:*`) is **deferred for later evaluation** and is not deployed or required in v1. All v1 ingestion jobs (`knowledge_jobs`), chat conversations (`conversations`, `conversation_messages`), and refresh sessions (`refresh_sessions`) live in PostgreSQL.
