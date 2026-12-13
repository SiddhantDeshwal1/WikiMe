-- WikiMe PostgreSQL Rolling Token Usage Events (Forward-Only Migration 0006)
-- Safe to run cleanly inside a migration transaction; uses IF NOT EXISTS guards.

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
