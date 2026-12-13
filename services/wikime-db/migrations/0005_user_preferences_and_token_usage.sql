-- WikiMe PostgreSQL User Preferences & Daily AI Token Usage (Forward-Only Migration 0005)
-- Safe to run cleanly inside a migration transaction; uses IF NOT EXISTS guards where appropriate.

-- 1. Users: opt-in testing data flag & privacy notice acknowledgement timestamp
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS share_testing_data BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS privacy_notice_acknowledged_at TIMESTAMPTZ;

-- Backfill existing pre-0005 users so only newly created users start with NULL acknowledgement
UPDATE users
SET privacy_notice_acknowledged_at = COALESCE(privacy_notice_acknowledged_at, created_at)
WHERE privacy_notice_acknowledged_at IS NULL;

-- 2. Daily AI Token Usage Ledger (Per-user UTC daily aggregation)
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
