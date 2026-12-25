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
