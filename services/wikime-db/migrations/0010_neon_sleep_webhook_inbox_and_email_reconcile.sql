-- V1_046 (Neon Sleep): Webhook inbox for idempotent ordered Resend delivery tracking
-- and email_outbox reconciliation metadata & indexes (forward-only, idempotent).

CREATE TABLE IF NOT EXISTS email_webhook_inbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider TEXT NOT NULL DEFAULT 'resend',
    event_id TEXT NOT NULL,
    provider_event_at TIMESTAMPTZ NOT NULL,
    email_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    applied_at TIMESTAMPTZ,
    outbox_id UUID REFERENCES email_outbox(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_email_webhook_inbox_provider_event UNIQUE (provider, event_id)
);

CREATE INDEX IF NOT EXISTS idx_email_webhook_inbox_email_order
    ON email_webhook_inbox (email_id, provider_event_at, created_at);

CREATE INDEX IF NOT EXISTS idx_email_webhook_inbox_unapplied
    ON email_webhook_inbox (email_id, created_at)
    WHERE applied_at IS NULL;

ALTER TABLE email_outbox
    ADD COLUMN IF NOT EXISTS last_provider_event_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS last_event_id TEXT,
    ADD COLUMN IF NOT EXISTS reconciliation_audit JSONB NOT NULL DEFAULT '[]'::jsonb;

CREATE INDEX IF NOT EXISTS idx_email_outbox_resend_message_id
    ON email_outbox (resend_message_id)
    WHERE resend_message_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_email_outbox_accepted_reconcile
    ON email_outbox (accepted_at, created_at)
    WHERE delivery_status IN ('accepted', 'sent') AND delivered_at IS NULL;
