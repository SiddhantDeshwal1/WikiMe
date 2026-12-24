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
