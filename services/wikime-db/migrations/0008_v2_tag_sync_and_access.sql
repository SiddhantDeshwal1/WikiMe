-- WikiMe PostgreSQL V2 Tag Synchronization & Access Hardening (Forward-Only Migration 0008)
-- Backward-compatible with 0001-0007; safe to run inside a migration transaction and idempotently in schema.sql.
-- PostgreSQL owns tags and revisions; Qdrant payload `tags` / `tag_revision` is only a retrieval hint.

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
