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
