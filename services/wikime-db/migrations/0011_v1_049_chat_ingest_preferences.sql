-- WikiMe PostgreSQL V1_049 Chat/Ingest Association, User Model Preferences & Line Provenance (Forward-Only Migration 0011)
-- Safe to run idempotently inside a migration transaction or raw DDL replay.

-- 1. Optional conversation association on ingest_drafts (chat-origin uploads)
ALTER TABLE ingest_drafts
    ADD COLUMN IF NOT EXISTS conversation_id UUID REFERENCES conversations(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_ingest_drafts_conversation_id
    ON ingest_drafts (conversation_id, updated_at DESC)
    WHERE conversation_id IS NOT NULL;

-- 2. Non-secret per-user chat model/effort preferences
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS preferred_model_profile TEXT NOT NULL DEFAULT 'everyday',
    ADD COLUMN IF NOT EXISTS preferred_effort_everyday TEXT NOT NULL DEFAULT 'low',
    ADD COLUMN IF NOT EXISTS preferred_effort_reasoning TEXT NOT NULL DEFAULT 'high';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_users_preferred_model_profile'
          AND conrelid = 'users'::regclass
    ) THEN
        ALTER TABLE users
            ADD CONSTRAINT chk_users_preferred_model_profile
            CHECK (preferred_model_profile IN ('everyday', 'reasoning'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_users_preferred_effort_everyday'
          AND conrelid = 'users'::regclass
    ) THEN
        ALTER TABLE users
            ADD CONSTRAINT chk_users_preferred_effort_everyday
            CHECK (preferred_effort_everyday IN ('low', 'medium', 'high'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_users_preferred_effort_reasoning'
          AND conrelid = 'users'::regclass
    ) THEN
        ALTER TABLE users
            ADD CONSTRAINT chk_users_preferred_effort_reasoning
            CHECK (preferred_effort_reasoning IN ('low', 'medium', 'high'));
    END IF;
END
$$;

-- 3. Additive line range provenance on memory_chunks for code and structured-text citations
ALTER TABLE memory_chunks
    ADD COLUMN IF NOT EXISTS line_start INTEGER,
    ADD COLUMN IF NOT EXISTS line_end INTEGER;
