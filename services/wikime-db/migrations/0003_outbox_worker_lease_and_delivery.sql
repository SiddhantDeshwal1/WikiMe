-- WikiMe PostgreSQL Outbox Worker Lease & Delivery Tracking (Forward-Only Migration 0003)
-- Safe to run cleanly inside a migration transaction; uses IF NOT EXISTS / IF EXISTS guards.

-- 1. Operational worker lease/claim and Resend delivery-observation columns on email_outbox
ALTER TABLE email_outbox
    ADD COLUMN IF NOT EXISTS claim_owner TEXT,
    ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS accepted_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS provider_delivery_status TEXT NOT NULL DEFAULT 'queued',
    ADD COLUMN IF NOT EXISTS last_event_type TEXT,
    ADD COLUMN IF NOT EXISTS idempotency_window_expires_at TIMESTAMPTZ;

-- 2. Safely update delivery_status and provider_delivery_status CHECK constraints
ALTER TABLE email_outbox
    DROP CONSTRAINT IF EXISTS email_outbox_delivery_status_check,
    DROP CONSTRAINT IF EXISTS chk_email_outbox_delivery_status,
    DROP CONSTRAINT IF EXISTS email_outbox_provider_delivery_status_check,
    DROP CONSTRAINT IF EXISTS chk_email_outbox_provider_delivery_status;

ALTER TABLE email_outbox
    ADD CONSTRAINT chk_email_outbox_delivery_status
        CHECK (delivery_status IN (
            'pending',
            'sending',
            'accepted',
            'sent',
            'delivered',
            'failed',
            'needs_reconciliation',
            'dead_letter'
        )),
    ADD CONSTRAINT chk_email_outbox_provider_delivery_status
        CHECK (provider_delivery_status IN (
            'queued',
            'accepted',
            'delivered',
            'bounced',
            'complained',
            'delivery_delayed',
            'failed',
            'ambiguous'
        ));

-- 3. Backfill existing 'sent' rows cleanly without overwriting non-queued provider statuses
UPDATE email_outbox
SET
    accepted_at = COALESCE(accepted_at, sent_at),
    provider_delivery_status = CASE
        WHEN provider_delivery_status = 'queued' AND resend_message_id IS NOT NULL THEN 'accepted'
        ELSE provider_delivery_status
    END
WHERE delivery_status = 'sent';

-- 4. Partial index for worker due-row polling and expired-lease recovery
CREATE INDEX IF NOT EXISTS idx_email_outbox_worker_due
    ON email_outbox (next_attempt_at, lease_expires_at)
    WHERE delivery_status IN ('pending', 'failed', 'sending', 'needs_reconciliation');
