# WikiMe Database Schemas & DDL Specification

This document provides the authoritative PostgreSQL DDL scripts, Qdrant vector collection definitions, and Redis RediSearch schema specifications for the WikiMe data layer.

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

### 1.6 Items Table (Memories Relational Registry)

Relational representation of captured content items, linking directly to vector storage via `id` (`item_id`).

```sql
CREATE TYPE item_status AS ENUM ('INDEXED', 'SCRAPE_FAILED', 'PENDING_CONFLICT_RESOLUTION');
CREATE TYPE content_type AS ENUM ('url', 'manual_note', 'video', 'article', 'tweet');

CREATE TABLE items (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    canonical_url TEXT NOT NULL,
    source_url TEXT NULL,
    content_type content_type NOT NULL DEFAULT 'url',
    status item_status NOT NULL DEFAULT 'INDEXED',
    title VARCHAR(500) NOT NULL,
    summary TEXT NOT NULL,
    raw_context TEXT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TRIGGER set_timestamp_items
BEFORE UPDATE ON items
FOR EACH ROW
EXECUTE FUNCTION trigger_set_timestamp();

CREATE INDEX idx_items_workspace_status ON items(workspace_id, status);
CREATE INDEX idx_items_canonical_url ON items(workspace_id, canonical_url);
CREATE INDEX idx_items_user_id ON items(user_id);
```

---

### 1.7 Conflicts Table (Pre-Commit Conflict & Overlap Records)

Tracks staged items flagged for high semantic overlap or factual contradiction before vector commit.

```sql
CREATE TYPE conflict_type AS ENUM ('EXACT_OVERLAP', 'PARTIAL_OVERLAP', 'FACTUAL_CONTRADICTION');
CREATE TYPE conflict_status AS ENUM ('PENDING', 'RESOLVED', 'DISCARDED');
CREATE TYPE resolution_action AS ENUM ('OVERWRITE_OLD', 'STORE_DUPLICATE', 'SYNTHESIZE_MERGE', 'DISCARD_NEW');

CREATE TABLE conflicts (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    staged_item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    conflicting_item_id UUID NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    conflict_type conflict_type NOT NULL,
    similarity_score NUMERIC(5, 4) NOT NULL,
    prompt TEXT NOT NULL,
    resolution_status conflict_status NOT NULL DEFAULT 'PENDING',
    resolved_action resolution_action NULL,
    resolved_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TRIGGER set_timestamp_conflicts
BEFORE UPDATE ON conflicts
FOR EACH ROW
EXECUTE FUNCTION trigger_set_timestamp();

CREATE INDEX idx_conflicts_workspace_pending ON conflicts(workspace_id, resolution_status);
CREATE INDEX idx_conflicts_user_id ON conflicts(user_id);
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

## 2. Qdrant Vector Collection Specifications

### 2.1 Collection Configuration (`wikime_memories`)

```json
{
  "name": "wikime_memories",
  "vectors": {
    "size": 1536,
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

Payload indexes are required on all fields used in filter clauses to ensure sub-millisecond pre-filtering:

| Field Name | Type | Index Purpose |
| :--- | :--- | :--- |
| `item_id` | `keyword` | Linking child vectors to the Parent entity and grouping deduplicated search results. |
| `org_id` | `keyword` | Strict multi-tenant organization boundary. |
| `workspace_id` | `keyword` | Team workspace isolation boundary. |
| `user_id` | `keyword` | Ownership check and personal collection queries. |
| `canonical_url` | `keyword` | Upstream URL idempotency lookup. |
| `vector_role` | `keyword` | Distinguishing `summary`, `chunk`, and `hyde` vectors. |
| `status` | `keyword` | Filtering indexed memories vs. failed scrapings (`SCRAPE_FAILED`) or pending conflicts (`PENDING_CONFLICT_RESOLUTION`). |
| `access_level` | `keyword` | Enforcing `PUBLIC`, `RESTRICTED`, and `PRIVATE` ACLs. |

---

### 2.3 Vector Payload Schemas

#### A. Parent Summary Vector (`vector_role: "summary"`)
Holds the authoritative, comprehensive document payload.

```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "vector": [0.0124, -0.0452, 0.0891, "...(1536 float values)..."],
  "payload": {
    "item_id": "88fbc12a-3341-449e-b52a-9238e818b2a1",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "user_id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
    "vector_role": "summary",
    "access_level": "PUBLIC",
    "allowed_roles": ["OWNER", "ADMIN", "EDITOR", "VIEWER"],
    "source_url": "https://www.instagram.com/reel/C8xYz12345/?igsh=NzBmMjdhZWRiYQ==",
    "canonical_url": "https://www.instagram.com/reel/C8xYz12345/",
    "content_type": "video",
    "status": "INDEXED",
    "title": "Configuring Shadcn UI with Tailwind CSS",
    "summary": "Step-by-step guidance on initializing Shadcn UI in a Next.js project...",
    "key_entities": ["Shadcn UI", "Tailwind CSS", "Next.js"],
    "primary_topic": "Frontend Development",
    "raw_context": "Full raw transcript or cleaned markdown text goes here...",
    "hyde_questions": [
      "How do I set up Shadcn UI in a React project?",
      "What is the best component library to use with Tailwind CSS?"
    ],
    "created_at": "2026-10-11T13:30:15Z"
  }
}
```

#### B. Chunk Child Vector (`vector_role: "chunk"`)
Embeds overlapping 300–500 token chunks for high-granularity technical recall.

```json
{
  "id": "550e8400-e29b-41d4-a716-446655440001",
  "vector": [0.0512, 0.0118, -0.0763, "...(1536 float values)..."],
  "payload": {
    "item_id": "88fbc12a-3341-449e-b52a-9238e818b2a1",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "user_id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
    "vector_role": "chunk",
    "access_level": "PUBLIC",
    "allowed_roles": ["OWNER", "ADMIN", "EDITOR", "VIEWER"],
    "chunk_index": 3,
    "chunk_text": "To configure Tailwind with Shadcn components, add the path to the components directory inside your tailwind.config.js content array...",
    "canonical_url": "https://www.instagram.com/reel/C8xYz12345/",
    "status": "INDEXED"
  }
}
```

#### C. HyDE Child Vector (`vector_role: "hyde"`)
Embeds synthesized hypothetical questions to bridge conversational queries with stored knowledge.

```json
{
  "id": "550e8400-e29b-41d4-a716-446655440002",
  "vector": [-0.0219, 0.0815, 0.0411, "...(1536 float values)..."],
  "payload": {
    "item_id": "88fbc12a-3341-449e-b52a-9238e818b2a1",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "user_id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
    "vector_role": "hyde",
    "access_level": "PUBLIC",
    "allowed_roles": ["OWNER", "ADMIN", "EDITOR", "VIEWER"],
    "question": "How do I set up Shadcn UI in a React project?",
    "canonical_url": "https://www.instagram.com/reel/C8xYz12345/",
    "status": "INDEXED"
  }
}
```

#### D. Dead Report Failure Record (`status: "SCRAPE_FAILED"`)
Stores dead-letter failure items awaiting manual user transcript resolution. Uses a zero/dummy vector.

```json
{
  "id": "771a33b9-b8ef-4172-8822-6b9948574102",
  "vector": [0.0, 0.0, "...(1536 zero elements)..."],
  "payload": {
    "item_id": "9921bfa0-7142-491a-8e2b-44901238e818",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "user_id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
    "source_url": "https://www.instagram.com/reel/PRIVATE_OR_DELETED/?igsh=xyz",
    "canonical_url": "https://www.instagram.com/reel/PRIVATE_OR_DELETED/",
    "content_type": "video",
    "status": "SCRAPE_FAILED",
    "error_code": "RESOURCE_PRIVATE",
    "created_at": "2026-10-11T13:31:00Z"
  }
}
```

#### E. Staged Conflict Record (`status: "PENDING_CONFLICT_RESOLUTION"`)
Stores uncommitted inputs that exhibit high semantic overlap or direct factual contradiction with existing memories.

```json
{
  "id": "3391bfa0-c081-4322-8391-441200981b2a",
  "vector": [0.0315, -0.0124, 0.0892, "...(1536 float values)..."],
  "payload": {
    "item_id": "44120098-1b2a-4322-8391-3391bfa0c081",
    "org_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "workspace_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "user_id": "98a7f6c2-4091-4e78-9f12-9843a0e1b2c3",
    "source_url": null,
    "canonical_url": "note://manual/44120098",
    "content_type": "manual_note",
    "status": "PENDING_CONFLICT_RESOLUTION",
    "conflict_details": {
      "conflict_type": "FACTUAL_CONTRADICTION",
      "conflicting_item_id": "88fbc12a-3341-449e-b52a-9238e818b2a1",
      "similarity_score": 0.86,
      "prompt": "Factual conflict detected between new note and saved memory. Which record should be preserved?"
    },
    "created_at": "2026-10-11T13:32:00Z"
  }
}
```

---

## 3. Redis RediSearch Semantic Cache Specification

### 3.1 Index Creation Command (`idx:semantic_cache`)

```redis
FT.CREATE idx:semantic_cache ON HASH
  PREFIX 1 "ebrain:cache:"
  SCHEMA
    query_text TEXT WEIGHT 1.0
    query_vector VECTOR HNSW 6
      TYPE FLOAT32
      DIM 1536
      DISTANCE_METRIC COSINE
      M 16
      EF_CONSTRUCTION 100
    user_id TAG
    workspace_id TAG
    created_at NUMERIC SORTABLE
```

### 3.2 Cache Key Hash Schema

- **Key**: `ebrain:cache:{user_id}:entry:{cache_id}`
- **Fields**:
  - `query_text`: The sanitized query string.
  - `query_vector`: Binary float32 representation (1536 * 4 = 6144 bytes).
  - `response_payload`: JSON string containing synthesized answer, cited source links, and token metrics.
  - `user_id`: Owning user identifier.
  - `workspace_id`: Active workspace identifier.
  - `created_at`: Unix timestamp integer.
  - `ttl`: Time to live (default: 86400 seconds / 24 hours).

### 3.3 Dependency Invalidation Key

- **Key**: `ebrain:cache:dep:{user_id}:{item_id}`
- **Type**: `Set` of cache keys (`ebrain:cache:{user_id}:entry:{cache_id}`).
- **Purpose**: Enables $O(1)$ batch eviction of all cached answers referencing an `item_id` upon item modification, deletion, or conflict overwrite.
