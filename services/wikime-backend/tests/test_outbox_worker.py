"""Tests for multi-instance email_outbox worker leases, backoff, reconciliation, and metrics."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
from app.auth.email import (
    _claim_outbox_rows,
    get_outbox_metrics,
    process_outbox_batch,
    reconcile_accepted_outbox_emails,
)
from app.auth.worker import OutboxWorkerRunner, run_worker_iteration

from tests.conftest import FakeEmailService, build_test_auth_settings


async def _seed_user_and_outbox(
    conn: asyncpg.Connection,
    *,
    email: str,
    display_name: str = "Outbox User",
    delivery_status: str = "pending",
    provider_delivery_status: str = "queued",
    attempt_count: int = 0,
    resend_message_id: str | None = None,
    claim_owner: str | None = None,
    claimed_at: datetime | None = None,
    lease_expires_at: datetime | None = None,
    next_attempt_at: datetime | None = None,
    idempotency_window_expires_at: datetime | None = None,
    accepted_at: datetime | None = None,
    delivered_at: datetime | None = None,
) -> uuid.UUID:
    user_id = await conn.fetchval(
        """
        INSERT INTO users (email, display_name, is_active, email_verified_at)
        VALUES ($1, $2, TRUE, NOW())
        RETURNING id;
        """,
        email,
        display_name,
    )
    outbox_id = await conn.fetchval(
        """
        INSERT INTO email_outbox (
            user_id,
            event_key,
            template_type,
            recipient_email,
            recipient_name,
            delivery_status,
            provider_delivery_status,
            attempt_count,
            resend_message_id,
            claim_owner,
            claimed_at,
            lease_expires_at,
            next_attempt_at,
            idempotency_window_expires_at,
            accepted_at,
            delivered_at
        )
        VALUES (
            $1, $2, 'welcome', $3, $4,
            $5, $6, $7, $8, $9, $10, $11,
            COALESCE($12, NOW()),
            $13, $14, $15
        )
        RETURNING id;
        """,
        user_id,
        f"welcome:{user_id}",
        email,
        display_name,
        delivery_status,
        provider_delivery_status,
        attempt_count,
        resend_message_id,
        claim_owner,
        claimed_at,
        lease_expires_at,
        next_attempt_at,
        idempotency_window_expires_at,
        accepted_at,
        delivered_at,
    )
    return outbox_id if isinstance(outbox_id, uuid.UUID) else uuid.UUID(str(outbox_id))


@pytest.mark.asyncio
async def test_multi_instance_atomic_skip_locked_claims_disjoint_batches(
    db_pool: asyncpg.Pool,
) -> None:
    """Concurrent workers using FOR UPDATE SKIP LOCKED claim disjoint rows with no duplicate sends."""
    cfg = build_test_auth_settings(OUTBOX_WORKER_BATCH_SIZE=3)
    email_service = FakeEmailService()

    outbox_ids: list[uuid.UUID] = []
    async with db_pool.acquire() as conn:
        for idx in range(6):
            oid = await _seed_user_and_outbox(
                conn,
                email=f"batch{idx}@example.com",
                display_name=f"Batch User {idx}",
            )
            outbox_ids.append(oid)

    async def claim_in_tx(owner: str) -> list[uuid.UUID]:
        async with db_pool.acquire() as conn, conn.transaction():
            rows = await _claim_outbox_rows(
                conn,
                claim_owner=owner,
                lease_seconds=cfg.OUTBOX_WORKER_LEASE_SECONDS,
                max_attempts=cfg.OUTBOX_MAX_ATTEMPTS,
                idempotency_ttl_hours=cfg.OUTBOX_IDEMPOTENCY_TTL_HOURS,
                batch_size=3,
            )
            await asyncio.sleep(0.05)
            return [row["id"] for row in rows]

    claimed_a, claimed_b = await asyncio.gather(
        claim_in_tx("worker-a"),
        claim_in_tx("worker-b"),
    )

    assert len(claimed_a) == 3
    assert len(claimed_b) == 3
    assert set(claimed_a).isdisjoint(set(claimed_b))
    assert set(claimed_a) | set(claimed_b) == set(outbox_ids)

    # Now run two concurrent full iterations on another fresh set of 4 pending rows
    async with db_pool.acquire() as conn:
        for idx in range(6, 10):
            await _seed_user_and_outbox(
                conn,
                email=f"batch{idx}@example.com",
                display_name=f"Batch User {idx}",
            )

    res_a, res_b = await asyncio.gather(
        run_worker_iteration(db_pool, email_service, cfg, claim_owner="worker-1"),
        run_worker_iteration(db_pool, email_service, cfg, claim_owner="worker-2"),
    )
    assert res_a["accepted"] + res_b["accepted"] == 4
    assert len(email_service.welcome_emails) == 4
    sent_recipients = {item["to_email"] for item in email_service.welcome_emails}
    assert sent_recipients == {f"batch{idx}@example.com" for idx in range(6, 10)}


@pytest.mark.asyncio
async def test_stale_sending_lease_recovery_and_exhausted_lease_dead_letter(
    db_pool: asyncpg.Pool,
) -> None:
    """Expired 'sending' leases are recovered; leases already at max_attempts move to dead_letter."""
    cfg = build_test_auth_settings(OUTBOX_MAX_ATTEMPTS=5)
    email_service = FakeEmailService()
    now = datetime.now(UTC)

    async with db_pool.acquire() as conn:
        recoverable_id = await _seed_user_and_outbox(
            conn,
            email="stale.recover@example.com",
            delivery_status="sending",
            attempt_count=1,
            claim_owner="crashed-worker-1",
            claimed_at=now - timedelta(minutes=5),
            lease_expires_at=now - timedelta(minutes=2),
            idempotency_window_expires_at=now + timedelta(hours=23),
        )
        active_lease_id = await _seed_user_and_outbox(
            conn,
            email="active.lease@example.com",
            delivery_status="sending",
            attempt_count=1,
            claim_owner="healthy-worker-2",
            claimed_at=now - timedelta(seconds=10),
            lease_expires_at=now + timedelta(seconds=50),
            idempotency_window_expires_at=now + timedelta(hours=23),
        )
        exhausted_lease_id = await _seed_user_and_outbox(
            conn,
            email="exhausted.lease@example.com",
            delivery_status="sending",
            attempt_count=5,
            claim_owner="crashed-worker-3",
            claimed_at=now - timedelta(minutes=5),
            lease_expires_at=now - timedelta(minutes=2),
            idempotency_window_expires_at=now + timedelta(hours=23),
        )

        summary = await process_outbox_batch(
            conn,
            email_service,
            cfg,
            claim_owner="recovery-worker",
            reconcile=False,
        )
        assert summary["claimed"] == 2
        assert summary["accepted"] == 1
        assert summary["dead_letter"] == 1

        rec_row = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE id = $1;",
            recoverable_id,
        )
        assert rec_row["delivery_status"] == "accepted"
        assert rec_row["provider_delivery_status"] == "accepted"
        assert rec_row["attempt_count"] == 2
        assert rec_row["claim_owner"] is None
        assert rec_row["lease_expires_at"] is None
        assert rec_row["resend_message_id"]

        active_row = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE id = $1;",
            active_lease_id,
        )
        assert active_row["delivery_status"] == "sending"
        assert active_row["claim_owner"] == "healthy-worker-2"

        dead_row = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE id = $1;",
            exhausted_lease_id,
        )
        assert dead_row["delivery_status"] == "dead_letter"
        assert dead_row["provider_delivery_status"] == "failed"
        assert dead_row["claim_owner"] is None
        assert dead_row["lease_expires_at"] is None


@pytest.mark.asyncio
async def test_bounded_exponential_backoff_and_dead_letter_threshold(
    db_pool: asyncpg.Pool,
) -> None:
    """Failures schedule bounded exponential backoff and move to dead_letter at OUTBOX_MAX_ATTEMPTS."""
    cfg = build_test_auth_settings(
        OUTBOX_MAX_ATTEMPTS=3,
        OUTBOX_BASE_BACKOFF_SECONDS=30,
        OUTBOX_MAX_BACKOFF_SECONDS=100,
    )
    email_service = FakeEmailService()
    email_service.fail_welcome = True

    async with db_pool.acquire() as conn:
        outbox_id = await _seed_user_and_outbox(
            conn,
            email="backoff@example.com",
        )

        # Attempt 1 -> failed, backoff = min(100, 30 * 2^1) = 60s
        before_1 = datetime.now(UTC)
        res_1 = await process_outbox_batch(conn, email_service, cfg, reconcile=False)
        assert res_1["failed"] == 1
        row_1 = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", outbox_id)
        assert row_1["delivery_status"] == "failed"
        assert row_1["provider_delivery_status"] == "failed"
        assert row_1["attempt_count"] == 1
        delta_1 = (row_1["next_attempt_at"] - before_1).total_seconds()
        assert 55 <= delta_1 <= 70

        # Make due for attempt 2 -> failed, backoff = min(100, 30 * 2^2) = 100s (capped!)
        await conn.execute(
            "UPDATE email_outbox SET next_attempt_at = NOW() - INTERVAL '1 second' WHERE id = $1;",
            outbox_id,
        )
        before_2 = datetime.now(UTC)
        res_2 = await process_outbox_batch(conn, email_service, cfg, reconcile=False)
        assert res_2["failed"] == 1
        row_2 = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", outbox_id)
        assert row_2["delivery_status"] == "failed"
        assert row_2["attempt_count"] == 2
        delta_2 = (row_2["next_attempt_at"] - before_2).total_seconds()
        assert 95 <= delta_2 <= 110

        # Make due for attempt 3 (reaches OUTBOX_MAX_ATTEMPTS=3) -> dead_letter
        await conn.execute(
            "UPDATE email_outbox SET next_attempt_at = NOW() - INTERVAL '1 second' WHERE id = $1;",
            outbox_id,
        )
        res_3 = await process_outbox_batch(conn, email_service, cfg, reconcile=False)
        assert res_3["dead_letter"] == 1
        row_3 = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", outbox_id)
        assert row_3["delivery_status"] == "dead_letter"
        assert row_3["provider_delivery_status"] == "failed"
        assert row_3["attempt_count"] == 3
        assert row_3["claim_owner"] is None

        # Subsequent batch ignores dead_letter rows
        email_service.fail_welcome = False
        res_4 = await process_outbox_batch(conn, email_service, cfg, reconcile=False)
        assert res_4["claimed"] == 0


@pytest.mark.asyncio
async def test_accepted_to_delivered_and_bounced_reconciliation(
    db_pool: asyncpg.Pool,
) -> None:
    """Accepted rows reconcile to delivered on 'delivered' and needs_reconciliation on 'bounced'."""
    cfg = build_test_auth_settings()
    email_service = FakeEmailService()

    async with db_pool.acquire() as conn:
        delivered_id = await _seed_user_and_outbox(conn, email="delivered@example.com")
        bounced_id = await _seed_user_and_outbox(conn, email="bounced@example.com")
        pending_id = await _seed_user_and_outbox(conn, email="inflight@example.com")

        batch_res = await process_outbox_batch(conn, email_service, cfg, reconcile=False)
        assert batch_res["accepted"] == 3

        msg_by_email = {item["to_email"]: item["message_id"] for item in email_service.welcome_emails}
        email_service.delivery_statuses[msg_by_email["delivered@example.com"]] = "delivered"
        email_service.delivery_statuses[msg_by_email["bounced@example.com"]] = "bounced"
        email_service.delivery_statuses[msg_by_email["inflight@example.com"]] = "delivery_delayed"

        rec_res = await reconcile_accepted_outbox_emails(conn, email_service, limit=10)
        assert rec_res == {"checked": 3, "delivered": 1, "needs_reconciliation": 1}

        deliv_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", delivered_id)
        assert deliv_row["delivery_status"] == "delivered"
        assert deliv_row["provider_delivery_status"] == "delivered"
        assert deliv_row["last_event_type"] == "delivered"
        assert deliv_row["accepted_at"] is not None
        assert deliv_row["delivered_at"] is not None

        bounced_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", bounced_id)
        assert bounced_row["delivery_status"] == "needs_reconciliation"
        assert bounced_row["provider_delivery_status"] == "bounced"
        assert bounced_row["last_event_type"] == "bounced"
        assert bounced_row["delivered_at"] is None

        inflight_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", pending_id)
        assert inflight_row["delivery_status"] == "accepted"
        assert inflight_row["provider_delivery_status"] == "delivery_delayed"
        assert inflight_row["last_event_type"] == "delivery_delayed"
        assert inflight_row["delivered_at"] is None


@pytest.mark.asyncio
async def test_past_24h_ambiguous_idempotency_never_resends_and_reconciles_known_id(
    db_pool: asyncpg.Pool,
) -> None:
    """Expired >24h ambiguous attempts move to needs_reconciliation; known message_ids reconcile."""
    cfg = build_test_auth_settings()
    email_service = FakeEmailService()
    now = datetime.now(UTC)

    async with db_pool.acquire() as conn:
        ambiguous_id = await _seed_user_and_outbox(
            conn,
            email="ambiguous.24h@example.com",
            delivery_status="failed",
            attempt_count=1,
            resend_message_id=None,
            next_attempt_at=now - timedelta(minutes=1),
            idempotency_window_expires_at=now - timedelta(minutes=5),
        )
        known_msg_id = await _seed_user_and_outbox(
            conn,
            email="known.id.24h@example.com",
            delivery_status="sending",
            attempt_count=1,
            resend_message_id="re_existing_12345",
            claim_owner="old-worker",
            claimed_at=now - timedelta(hours=25),
            lease_expires_at=now - timedelta(hours=24),
            idempotency_window_expires_at=now - timedelta(minutes=5),
        )
        email_service.delivery_statuses["re_existing_12345"] = "delivered"

        res = await process_outbox_batch(conn, email_service, cfg, reconcile=True)
        assert res["needs_reconciliation"] == 1
        assert res["delivered"] == 1
        # Crucially, NO duplicate welcome emails were sent
        assert len(email_service.welcome_emails) == 0

        amb_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", ambiguous_id)
        assert amb_row["delivery_status"] == "needs_reconciliation"
        assert amb_row["provider_delivery_status"] == "ambiguous"
        assert amb_row["resend_message_id"] is None
        assert amb_row["attempt_count"] == 1

        known_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", known_msg_id)
        assert known_row["delivery_status"] == "delivered"
        assert known_row["provider_delivery_status"] == "delivered"
        assert known_row["delivered_at"] is not None
        assert known_row["claim_owner"] is None


@pytest.mark.asyncio
async def test_outbox_metrics_and_worker_runner_loop(
    db_pool: asyncpg.Pool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """get_outbox_metrics returns exact per-status counts and OutboxWorkerRunner logs metrics without PII."""
    cfg = build_test_auth_settings(
        OUTBOX_WORKER_POLL_SECONDS=0.5,
        OUTBOX_METRICS_LOG_INTERVAL_SECONDS=5,
    )
    email_service = FakeEmailService()
    now = datetime.now(UTC)

    async with db_pool.acquire() as conn:
        await _seed_user_and_outbox(conn, email="p1@example.com", delivery_status="pending")
        await _seed_user_and_outbox(
            conn,
            email="s1@example.com",
            delivery_status="sending",
            claim_owner="w1",
            claimed_at=now,
            lease_expires_at=now + timedelta(minutes=1),
        )
        await _seed_user_and_outbox(
            conn,
            email="a1@example.com",
            delivery_status="accepted",
            provider_delivery_status="accepted",
            resend_message_id="re_a1",
            accepted_at=now,
        )
        await _seed_user_and_outbox(
            conn,
            email="d1@example.com",
            delivery_status="delivered",
            provider_delivery_status="delivered",
            resend_message_id="re_d1",
            accepted_at=now,
            delivered_at=now,
        )
        await _seed_user_and_outbox(
            conn,
            email="f1@example.com",
            delivery_status="failed",
            provider_delivery_status="failed",
            attempt_count=1,
            next_attempt_at=now + timedelta(minutes=10),
        )
        await _seed_user_and_outbox(
            conn,
            email="n1@example.com",
            delivery_status="needs_reconciliation",
            provider_delivery_status="ambiguous",
            attempt_count=1,
        )
        await _seed_user_and_outbox(
            conn,
            email="dl1@example.com",
            delivery_status="dead_letter",
            provider_delivery_status="failed",
            attempt_count=5,
        )

        metrics_before = await get_outbox_metrics(conn)
        assert metrics_before == {
            "pending": 1,
            "sending": 1,
            "accepted": 1,
            "delivered": 1,
            "failed": 1,
            "needs_reconciliation": 1,
            "dead_letter": 1,
        }

    email_service.delivery_statuses["re_a1"] = "delivered"
    runner = OutboxWorkerRunner(
        cfg=cfg,
        pool=db_pool,
        email_service=email_service,
        claim_owner="test-worker-runner",
    )

    with caplog.at_level(logging.INFO, logger="app.auth.worker"):
        await runner.run_forever(max_iterations=1)

    async with db_pool.acquire() as conn:
        metrics_after = await get_outbox_metrics(conn)
        # p1 moved pending -> accepted; re_a1 stays accepted (worker does NOT poll GET /emails)
        assert metrics_after == {
            "pending": 0,
            "sending": 1,
            "accepted": 2,
            "delivered": 1,
            "failed": 1,
            "needs_reconciliation": 1,
            "dead_letter": 1,
        }

    log_text = caplog.text
    assert "outbox_metrics" in log_text
    assert "test-worker-runner" in log_text
    # Ensure no emails or secrets appear in worker logs
    for forbidden in ("p1@example.com", "a1@example.com", cfg.RESEND_API_KEY, cfg.JWT_SECRET):
        assert forbidden not in log_text
