-- V1_044 A2: embedding generation identity for index builds (forward-only, idempotent).
-- Nullable so pre-existing builds stay readable; the query guard fails closed on NULL.
ALTER TABLE knowledge_index_builds
    ADD COLUMN IF NOT EXISTS embedding_fingerprint TEXT,
    ADD COLUMN IF NOT EXISTS generation_label TEXT;

CREATE INDEX IF NOT EXISTS idx_kib_embedding_fingerprint
    ON knowledge_index_builds (workspace_id, user_id, embedding_fingerprint)
    WHERE state = 'ACTIVE';
