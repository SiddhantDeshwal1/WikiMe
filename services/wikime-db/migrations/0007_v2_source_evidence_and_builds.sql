-- WikiMe PostgreSQL V2 Source Evidence, Assertions, Index Builds & Chunk Identifiers (Forward-Only Migration 0007)
-- Backward-compatible with 0001-0006; safe to run inside a migration transaction and idempotently in schema.sql.

-- 1. Knowledge Source Revisions (Immutable original sources, extracted files, and corrections)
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

-- 2. Memory Version Sources (Links approved item_versions to one or more source revisions)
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

-- 3. Knowledge Blocks (Deterministic structural blocks with exact character offsets)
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

-- 4. Knowledge Assertions (Evidence-backed structured assertions extracted from a revision)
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

-- 5. Assertion Evidence (One-to-many exact character spans within blocks & revisions)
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

-- 6. Assertion Relationships (Assertion-level conflict, overlap, and supersession tracking)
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

-- 7. Memory Version Assertions (Included / superseded / excluded assertion membership per item_version)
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

-- 8. Knowledge Index Builds (Immutable build lifecycle for staged v2 indexing)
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

-- 9. Knowledge Chunks (Build-scoped chunks with dual simple/english tsvectors)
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

-- 10. Knowledge Chunk Identifiers (Exact & case-folded identifiers for exact lexical recall)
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

-- 11. Additive v2 pointer, revision, checkpoint, and idempotency columns on existing tables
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

-- 12. Indexes for source revisions, assertions, relationships, builds, chunks, identifiers, and jobs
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
