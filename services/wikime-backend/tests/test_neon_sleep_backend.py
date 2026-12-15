"""Comprehensive tests for V1_046 Neon sleep backend deliverables."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from app import db as app_db
from app import main as app_main
from app import wake as app_wake
from app.auth import webhooks as app_webhooks
from app.auth.email import (
    _deliver_claimed_row,
    get_next_outbox_wakeup_at,
)
from app.auth.worker import OutboxWorkerRunner
from app.config import get_settings
from app.knowledge.schemas import (
    ConfirmIngestRequest,
    IngestCorrectionRequest,
)
from app.knowledge.service import IngestService, MemorySearchService
from httpx import AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError

from tests.conftest import (
    FakeAiClient,
    FakeEmailService,
    FakeQdrantStore,
    KnowledgeTestHarness,
    OAuthTestHarness,
    build_test_auth_settings,
    create_user_with_workspace,
)
from tests.test_outbox_worker import _seed_user_and_outbox


def _sign_svix(
    *,
    svix_id: str,
    svix_timestamp: int,
    raw_body: bytes,
    secret: str,
) -> dict[str, str]:
    raw_secret = (
        base64.b64decode(secret[len("whsec_") :])
        if secret.startswith("whsec_")
        else secret.encode("utf-8")
    )
    signed = f"{svix_id}.{svix_timestamp}.".encode() + raw_body
    sig = base64.b64encode(hmac.new(raw_secret, signed, hashlib.sha256).digest()).decode("ascii")
    return {
        "svix-id": svix_id,
        "svix-timestamp": str(svix_timestamp),
        "svix-signature": f"v1,{sig}",
        "content-type": "application/json",
    }


@pytest.mark.asyncio
async def test_init_db_pool_defaults_to_scale_to_zero_and_evicts_idle_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """init_db_pool defaults to min_size=0, max_size=10, max_inactive_connection_lifetime=60.0 and evicts idle sessions."""
    captured_calls: list[dict[str, Any]] = []

    class _FakePool:
        async def close(self) -> None:
            return None

    async def fake_create_pool(**kwargs: Any) -> _FakePool:
        captured_calls.append(kwargs)
        return _FakePool()

    monkeypatch.setattr(app_db, "_pool", None)
    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)
    await app_db.init_db_pool(
        "postgresql://wikime:wikime@ep-test.neon.tech/wikime?sslmode=verify-full"
    )
    await app_db.close_db_pool()

    assert len(captured_calls) == 1
    assert captured_calls[0]["min_size"] == 0
    assert captured_calls[0]["max_size"] == 10
    assert captured_calls[0]["max_inactive_connection_lifetime"] == 60.0
    assert captured_calls[0]["ssl"] is True


@pytest.mark.asyncio
async def test_live_pool_min_size_zero_releases_idle_connections_and_cold_reconnects(
    db_pool: asyncpg.Pool,
) -> None:
    """Live PG pool with min_size=0 releases idle sessions and reconnects cleanly on next query."""
    import os

    postgres_url = os.environ["POSTGRES_URL"]
    app_name = f"wikime_idle_probe_{uuid.uuid4().hex[:8]}"
    sep = "&" if "?" in postgres_url else "?"
    tagged_url = f"{app_db.normalize_postgres_url(postgres_url)}{sep}application_name={app_name}"

    idle_pool = await asyncpg.create_pool(
        dsn=tagged_url,
        min_size=0,
        max_size=3,
        max_inactive_connection_lifetime=0.2,
    )
    try:
        assert idle_pool.get_size() == 0

        async with idle_pool.acquire() as conn:
            assert await conn.fetchval("SELECT 1") == 1
        assert idle_pool.get_size() >= 1

        # Wait past max_inactive_connection_lifetime so asyncpg evicts the idle session
        for _ in range(20):
            if idle_pool.get_size() == 0:
                break
            await asyncio.sleep(0.05)

        assert idle_pool.get_size() == 0
        async with db_pool.acquire() as observer:
            active_sessions = await observer.fetchval(
                "SELECT COUNT(*) FROM pg_stat_activity WHERE application_name = $1;",
                app_name,
            )
            assert int(active_sessions or 0) == 0

        # Cold reconnect works seamlessly after idle eviction
        async with idle_pool.acquire() as conn:
            assert await conn.fetchval("SELECT 42") == 42
    finally:
        await idle_pool.close()


@pytest.mark.asyncio
async def test_healthz_is_db_free_and_readyz_reflects_db_health(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /healthz never touches PostgreSQL; GET /readyz returns 200 when healthy and 503 when degraded."""
    called = False

    async def _boom() -> bool:
        nonlocal called
        called = True
        return False

    monkeypatch.setattr(app_main, "check_db_health", _boom)

    health_resp = await client.get("/healthz")
    assert health_resp.status_code == 200
    health_body = health_resp.json()
    assert health_body["status"] == "ok"
    assert "database" not in health_body
    assert called is False

    ready_degraded = await client.get("/readyz")
    assert ready_degraded.status_code == 503
    assert ready_degraded.json()["status"] == "degraded"
    assert ready_degraded.json()["database"] == "unavailable"
    assert called is True

    # PUT is permitted by CORS preflight
    cors_put = await client.options(
        "/api/v1/memories/00000000-0000-0000-0000-000000000001/tags",
        headers={
            "Origin": "https://wikime.dev",
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert cors_put.status_code == 200
    assert "PUT" in (cors_put.headers.get("access-control-allow-methods") or "")


@pytest.mark.asyncio
async def test_publish_wake_signal_publishes_payload_free_and_survives_redis_outage() -> None:
    """publish_wake_signal sends only PUBLISH '1' and returns False without raising on Redis failure."""
    published: list[tuple[str, str]] = []

    class _OkRedis:
        async def publish(self, channel: str, payload: str) -> int:
            published.append((channel, payload))
            return 1

    ok = await app_wake.publish_wake_signal(
        "redis://127.0.0.1:6379/0",
        app_wake.WAKE_CHANNEL_OUTBOX,
        enabled=True,
        redis_client=_OkRedis(),
    )
    assert ok is True
    assert published == [("wikime:wake:outbox", "1")]

    class _FailingRedis:
        async def publish(self, channel: str, payload: str) -> int:
            raise RedisConnectionError("redis down")

    failed = await app_wake.publish_wake_signal(
        "redis://127.0.0.1:6379/0",
        app_wake.WAKE_CHANNEL_KNOWLEDGE,
        enabled=True,
        redis_client=_FailingRedis(),
    )
    assert failed is False

    disabled = await app_wake.publish_wake_signal(
        "redis://127.0.0.1:6379/0",
        app_wake.WAKE_CHANNEL_OUTBOX,
        enabled=False,
        redis_client=_OkRedis(),
    )
    assert disabled is False
    assert len(published) == 1


@pytest.mark.asyncio
async def test_post_commit_wake_signals_on_signup_oauth_and_knowledge_enqueues(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    fake_email_service: FakeEmailService,
    oauth_harness: OAuthTestHarness,
    knowledge_harness: KnowledgeTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auth and knowledge enqueue flows publish wake signals AFTER DB commit and retain rows if wake fails."""
    wake_events: list[tuple[str, bool]] = []
    knowledge_harness.update_settings(
        RESEND_ENABLED=True,
        RESEND_API_KEY="re_test_valid_api_key_2026",
        RESEND_FROM_EMAIL="WikiMe <no-reply@wikime.dev>",
        RESEND_WELCOME_FROM_EMAIL="WikiMe <welcome-no-reply@wikime.dev>",
        GOOGLE_OAUTH_ENABLED=True,
        GOOGLE_CLIENT_ID=oauth_harness.google_client_id,
        GOOGLE_CLIENT_SECRET="test-google-client-secret-2026",
        GOOGLE_REDIRECT_URI="https://testserver/api/v1/auth/oauth/google/callback",
        GITHUB_OAUTH_ENABLED=True,
        GITHUB_CLIENT_ID="test-github-client-id",
        GITHUB_CLIENT_SECRET="test-github-client-secret-2026",
        GITHUB_REDIRECT_URI="https://testserver/api/v1/auth/oauth/github/callback",
        REDIS_URL="redis://127.0.0.1:6379/0",
        REDIS_ENABLED=True,
        REDIS_WAKE_ENABLED=True,
    )

    # 1. Signup verify: wake failure does NOT roll back committed user/outbox
    async def _failing_wake(redis_url: str, channel: str, *, enabled: bool = True, **_kwargs: Any) -> bool:
        wake_events.append((channel, enabled))
        return False

    monkeypatch.setattr(app_wake, "publish_wake_signal", _failing_wake)

    start_resp = await client.post(
        "/api/v1/auth/signup/start",
        json={
            "display_name": "Wake User",
            "email": "wake.user@example.com",
            "password": "CorrectHorseBatteryStaple!",
        },
    )
    assert start_resp.status_code == 200
    otp_code = fake_email_service.otp_emails[-1]["otp_code"]

    verify_resp = await client.post(
        "/api/v1/auth/signup/verify",
        json={"email": "wake.user@example.com", "code": otp_code},
    )
    assert verify_resp.status_code == 200
    assert wake_events == [("wikime:wake:outbox", True)]

    async with db_pool.acquire() as conn:
        outbox_count = await conn.fetchval(
            "SELECT COUNT(*) FROM email_outbox WHERE recipient_email = 'wake.user@example.com';"
        )
        assert int(outbox_count or 0) == 1

    # 2. OAuth callback (new user): publishes outbox wake signal
    wake_events.clear()
    oauth_start = await client.get("/api/v1/auth/oauth/github/start", follow_redirects=False)
    assert oauth_start.status_code == 302
    state = oauth_start.headers["location"].split("state=")[1].split("&")[0]
    oauth_cb = await client.get(
        f"/api/v1/auth/oauth/github/callback?code=gh_code_1&state={state}",
        follow_redirects=False,
    )
    assert oauth_cb.status_code == 302
    assert wake_events == [("wikime:wake:outbox", True)]

    # 3. Knowledge service job enqueues: wake runs strictly AFTER transaction commit (not inside tx!)
    tx_states_at_wake: list[tuple[str, bool]] = []

    async def _check_tx_wake(redis_url: str, channel: str, *, enabled: bool = True, **_kwargs: Any) -> bool:
        tx_states_at_wake.append((channel, conn_for_check.is_in_transaction()))
        return False  # Simulate Redis outage; committed job must remain!

    monkeypatch.setattr(app_wake, "publish_wake_signal", _check_tx_wake)

    user_info = await create_user_with_workspace(db_pool, email="knowledge.wake@example.com")
    from app.auth.deps import AuthContext

    auth = AuthContext(
        user_id=user_info["user_id"],
        email=user_info["email"],
        display_name=user_info["display_name"],
        org_id=user_info["org_id"],
        workspace_id=user_info["workspace_id"],
        workspace_name="Personal",
        role="owner",
    )
    svc = IngestService(cfg=knowledge_harness.cfg, ai_client=FakeAiClient())
    mem_svc = MemorySearchService(
        cfg=knowledge_harness.cfg,
        ai_client=FakeAiClient(),
        qdrant_store=FakeQdrantStore(),
    )

    async with db_pool.acquire() as conn_for_check:
        http_status, submit_body = await svc.submit_ingest(
            conn_for_check,
            auth=auth,
            text="Neon computes suspend automatically after idle periods.",
            title="Neon Suspend Note",
            staged_files=[],
            idempotency_key=None,
        )
        assert http_status == 202
        ingest_id = uuid.UUID(submit_body["ingest_id"])
        assert tx_states_at_wake[-1] == ("wikime:wake:knowledge", False)

        # Job row is committed despite simulated Redis failure
        job_count = await conn_for_check.fetchval(
            "SELECT COUNT(*) FROM knowledge_jobs WHERE ingest_id = $1;",
            ingest_id,
        )
        assert int(job_count or 0) == 1

        # Move draft to AWAITING_REVIEW and test submit_draft_correction + confirm_draft
        await conn_for_check.execute(
            "UPDATE ingest_drafts SET status = 'AWAITING_REVIEW', analyzed_at = NOW() WHERE id = $1;",
            ingest_id,
        )
        corr_status, _ = await svc.submit_draft_correction(
            conn_for_check,
            auth=auth,
            ingest_id=ingest_id,
            body=IngestCorrectionRequest(review_revision=1, text="Updated Neon suspend detail."),
        )
        assert corr_status == 202
        assert tx_states_at_wake[-1] == ("wikime:wake:knowledge", False)

        # Return draft to AWAITING_REVIEW at rev 2 and test confirm_draft
        await conn_for_check.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                analyzed_source_revision_id = source_revision_id,
                analyzed_at = NOW()
            WHERE id = $1;
            """,
            ingest_id,
        )
        conf_status, conf_body = await svc.confirm_draft(
            conn_for_check,
            auth=auth,
            ingest_id=ingest_id,
            body=ConfirmIngestRequest(review_revision=2),
        )
        assert conf_status == 202
        assert tx_states_at_wake[-1] == ("wikime:wake:knowledge", False)

        # Test tag update wake signal
        item_id = uuid.UUID(conf_body["item_id"])
        await mem_svc.update_memory_tags(
            conn_for_check,
            auth=auth,
            item_id=item_id,
            tags=["neon", "postgres"],
        )
        assert tx_states_at_wake[-1] == ("wikime:wake:knowledge", False)


@pytest.mark.asyncio
async def test_outbox_worker_stops_get_emails_polling_reconciles_24h_stale_and_uses_local_timer(
    db_pool: asyncpg.Pool,
) -> None:
    """Worker never calls GET /emails, moves >24h accepted rows to needs_reconciliation, and schedules local retry timer."""
    cfg = build_test_auth_settings(
        REDIS_ENABLED=False,
        REDIS_WAKE_ENABLED=False,
        OUTBOX_RECONCILIATION_AGE_HOURS=24,
        OUTBOX_DAILY_RECOVERY_HOUR_UTC=3,
    )
    email_service = FakeEmailService()

    async def _forbid_get_status(*_args: Any, **_kwargs: Any) -> str | None:
        raise AssertionError("Worker must NOT poll Resend GET /emails!")

    email_service.get_email_delivery_status = _forbid_get_status  # type: ignore[method-assign]

    now = datetime.now(UTC)
    async with db_pool.acquire() as conn:
        stale_id = await _seed_user_and_outbox(
            conn,
            email="stale.25h@example.com",
            delivery_status="accepted",
            provider_delivery_status="accepted",
            resend_message_id="re_stale_25h",
            accepted_at=now - timedelta(hours=25),
        )
        fresh_id = await _seed_user_and_outbox(
            conn,
            email="fresh.1h@example.com",
            delivery_status="accepted",
            provider_delivery_status="accepted",
            resend_message_id="re_fresh_1h",
            accepted_at=now - timedelta(hours=1),
        )
        due_soon_id = await _seed_user_and_outbox(
            conn,
            email="retry.soon@example.com",
            delivery_status="failed",
            provider_delivery_status="failed",
            attempt_count=1,
            next_attempt_at=now + timedelta(milliseconds=120),
        )

        # Verify get_next_outbox_wakeup_at sees retry_soon
        wakeup_at = await get_next_outbox_wakeup_at(conn, max_attempts=cfg.OUTBOX_MAX_ATTEMPTS)
        assert wakeup_at is not None
        assert abs((wakeup_at - (now + timedelta(milliseconds=120))).total_seconds()) < 1.0

    runner = OutboxWorkerRunner(
        cfg=cfg,
        pool=db_pool,
        email_service=email_service,
        claim_owner="test-v1046-worker",
    )
    # Iteration 1 = startup scan (escalates stale >24h); Iteration 2 = wakes on local retry timer (~120ms) and sends due_soon_id
    await runner.run_forever(max_iterations=2)

    async with db_pool.acquire() as conn:
        stale_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", stale_id)
        assert stale_row["delivery_status"] == "needs_reconciliation"
        assert stale_row["provider_delivery_status"] == "ambiguous"
        audit = json.loads(stale_row["reconciliation_audit"])
        assert len(audit) == 1
        assert audit[0]["reason"] == "stale_accepted_timeout"

        fresh_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", fresh_id)
        assert fresh_row["delivery_status"] == "accepted"

        retry_row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", due_soon_id)
        assert retry_row["delivery_status"] == "accepted"
        assert retry_row["attempt_count"] == 2

        # When no pending/failed/sending rows remain, get_next_outbox_wakeup_at returns None
        assert await get_next_outbox_wakeup_at(conn, max_attempts=cfg.OUTBOX_MAX_ATTEMPTS) is None


@pytest.mark.asyncio
async def test_outbox_worker_daily_0300_utc_recovery_and_redis_reconnect_without_pg_queries(
    db_pool: asyncpg.Pool,
) -> None:
    """03:00 UTC recovery escalates stale rows; Redis pub/sub reconnect backoff never acquires PG connections."""
    cfg = build_test_auth_settings(
        REDIS_URL="redis://127.0.0.1:6379/0",
        REDIS_ENABLED=True,
        REDIS_WAKE_ENABLED=True,
        OUTBOX_DAILY_RECOVERY_HOUR_UTC=3,
        OUTBOX_RECONCILIATION_AGE_HOURS=24,
    )
    email_service = FakeEmailService()

    # 1. Test Redis listener outage & reconnect WITHOUT touching PostgreSQL pool
    class _SpyPool:
        acquire_calls = 0

        @asynccontextmanager
        async def acquire(self) -> AsyncIterator[Any]:
            self.acquire_calls += 1
            raise AssertionError("Redis reconnect loop must NOT acquire PostgreSQL connections!")
            yield  # pragma: no cover

    class _BrokenPubSub:
        async def subscribe(self, _channel: str) -> None:
            raise RedisConnectionError("simulated redis outage")

        async def aclose(self) -> None:
            return None

    class _BrokenRedis:
        def __init__(self) -> None:
            self.attempts = 0

        def pubsub(self, **_kwargs: Any) -> _BrokenPubSub:
            self.attempts += 1
            return _BrokenPubSub()

    broken_redis = _BrokenRedis()
    spy_pool = _SpyPool()
    outage_runner = OutboxWorkerRunner(
        cfg=cfg,
        pool=spy_pool,  # type: ignore[arg-type]
        email_service=email_service,
        redis_client=broken_redis,
        redis_reconnect_base_seconds=0.02,
        redis_reconnect_max_seconds=0.05,
    )
    listener_task = asyncio.create_task(outage_runner._listen_redis_wakes())
    await asyncio.sleep(0.12)
    outage_runner.request_stop()
    await listener_task
    assert broken_redis.attempts >= 2
    assert spy_pool.acquire_calls == 0

    # 2. Test 03:00 UTC recovery window using controllable clock
    fake_now = [datetime(2026, 12, 15, 2, 59, 59, 900000, tzinfo=UTC)]

    def _clock() -> datetime:
        return fake_now[0]

    async with db_pool.acquire() as conn:
        stale_id = await _seed_user_and_outbox(
            conn,
            email="daily0300@example.com",
            delivery_status="accepted",
            provider_delivery_status="accepted",
            resend_message_id="re_daily_0300",
            accepted_at=datetime.now(UTC) - timedelta(hours=26),
        )
        # First verify reconcile_stale_accepted_emails won't touch <24h rows and catches 26h row
        # Set accepted_at to 23h ago first for startup scan, then age it before 03:00 UTC scan!
        await conn.execute(
            "UPDATE email_outbox SET accepted_at = NOW() - INTERVAL '23 hours' WHERE id = $1;",
            stale_id,
        )

    cfg_no_redis = cfg.model_copy(update={"REDIS_ENABLED": False, "REDIS_WAKE_ENABLED": False})
    clock_runner = OutboxWorkerRunner(
        cfg=cfg_no_redis,
        pool=db_pool,
        email_service=email_service,
        now_fn=_clock,
    )

    async def _advance_to_0300_and_wait() -> None:
        # Run startup scan (23h row not stale yet), then wait 100ms for 03:00 UTC daily_recovery
        task = asyncio.create_task(clock_runner.run_forever(max_iterations=2))
        await asyncio.sleep(0.05)
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE email_outbox SET accepted_at = NOW() - INTERVAL '25 hours' WHERE id = $1;",
                stale_id,
            )
        fake_now[0] = datetime(2026, 12, 15, 3, 0, 1, tzinfo=UTC)
        await task

    await _advance_to_0300_and_wait()

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", stale_id)
        assert row["delivery_status"] == "needs_reconciliation"
        assert row["provider_delivery_status"] == "ambiguous"


@pytest.mark.asyncio
async def test_outbox_worker_wakes_on_redis_pubsub_signal(
    db_pool: asyncpg.Pool,
) -> None:
    """When Redis pub/sub delivers a wake signal, dormant worker wakes immediately and processes the new row."""
    cfg = build_test_auth_settings(
        REDIS_URL="redis://127.0.0.1:6379/0",
        REDIS_ENABLED=True,
        REDIS_WAKE_ENABLED=True,
    )
    email_service = FakeEmailService()

    msg_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    class _FakePubSub:
        async def subscribe(self, _channel: str) -> None:
            return None

        async def get_message(self, **_kwargs: Any) -> dict[str, Any] | None:
            return await msg_queue.get()

        async def aclose(self) -> None:
            return None

    class _FakeRedis:
        def pubsub(self, **_kwargs: Any) -> _FakePubSub:
            return _FakePubSub()

    runner = OutboxWorkerRunner(
        cfg=cfg,
        pool=db_pool,
        email_service=email_service,
        redis_client=_FakeRedis(),
    )

    worker_task = asyncio.create_task(runner.run_forever(max_iterations=2))
    await asyncio.sleep(0.05)

    # Seed new pending row AFTER startup scan while worker is dormant
    async with db_pool.acquire() as conn:
        new_id = await _seed_user_and_outbox(conn, email="woken.by.redis@example.com")

    await msg_queue.put({"type": "message", "channel": "wikime:wake:outbox", "data": "1"})
    await asyncio.wait_for(worker_task, timeout=3.0)

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", new_id)
        assert row["delivery_status"] == "accepted"
        assert len(email_service.welcome_emails) == 1


@pytest.mark.asyncio
async def test_resend_webhook_rejects_invalid_or_expired_signatures_before_db_access(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid, tampered, missing, or expired Svix signatures return 401 with ZERO DB pool calls."""
    secret = "whsec_" + base64.b64encode(b"super-secret-svix-signing-key-2026").decode("ascii")
    cfg = build_test_auth_settings(
        RESEND_WEBHOOK_ENABLED=True,
        RESEND_WEBHOOK_SECRET=secret,
        RESEND_WEBHOOK_TOLERANCE_SECONDS=300,
    )
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: cfg

    db_called = False

    def _forbid_db_pool() -> Any:
        nonlocal db_called
        db_called = True
        raise AssertionError("Signature verification must happen BEFORE get_db_pool()!")

    monkeypatch.setattr(app_webhooks, "get_db_pool", _forbid_db_pool)

    payload = {
        "type": "email.delivered",
        "created_at": "2026-12-15T10:00:00Z",
        "data": {"email_id": "re_sig_test_1"},
    }
    raw_body = json.dumps(payload).encode("utf-8")
    now_ts = int(datetime.now(UTC).timestamp())

    # Missing headers -> 401, no DB call
    r1 = await client.post("/api/v1/webhooks/resend", content=raw_body)
    assert r1.status_code == 401
    assert db_called is False

    # Bad signature -> 401, no DB call
    r2 = await client.post(
        "/api/v1/webhooks/resend",
        content=raw_body,
        headers={
            "svix-id": "msg_bad_1",
            "svix-timestamp": str(now_ts),
            "svix-signature": "v1,aW52YWxpZHNpZ25hdHVyZQ==",
        },
    )
    assert r2.status_code == 401
    assert db_called is False

    # Expired / replayed timestamp -> 401, no DB call
    expired_ts = now_ts - 1000
    expired_headers = _sign_svix(
        svix_id="msg_expired_1",
        svix_timestamp=expired_ts,
        raw_body=raw_body,
        secret=secret,
    )
    r3 = await client.post("/api/v1/webhooks/resend", content=raw_body, headers=expired_headers)
    assert r3.status_code == 401
    assert db_called is False

    # Unconfigured secret fails closed 503 with no DB call
    cfg_missing = build_test_auth_settings(RESEND_WEBHOOK_ENABLED=True, RESEND_WEBHOOK_SECRET="")
    app.dependency_overrides[get_settings] = lambda: cfg_missing
    r4 = await client.post("/api/v1/webhooks/resend", content=raw_body, headers=expired_headers)
    assert r4.status_code == 503
    assert db_called is False


@pytest.mark.asyncio
async def test_resend_webhook_idempotency_ordering_and_db_outage_503(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Webhook handles duplicate event_id, out-of-order delivered vs bounced, key rotation, and 503 on DB outage."""
    secret = "whsec_" + base64.b64encode(b"resend-webhook-test-key-v1-2026!").decode("ascii")
    cfg = build_test_auth_settings(
        RESEND_WEBHOOK_ENABLED=True,
        RESEND_WEBHOOK_SECRET=secret,
        RESEND_WEBHOOK_TOLERANCE_SECONDS=300,
    )
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: cfg

    async with db_pool.acquire() as conn:
        outbox_id = await _seed_user_and_outbox(
            conn,
            email="webhook.order@example.com",
            delivery_status="accepted",
            provider_delivery_status="accepted",
            resend_message_id="re_wh_order_1",
            accepted_at=datetime.now(UTC),
        )

    now_ts = int(datetime.now(UTC).timestamp())

    # 1. email.delivery_delayed keeps status accepted with provider_delivery_status='delivery_delayed'
    delayed_body = json.dumps(
        {
            "type": "email.delivery_delayed",
            "created_at": "2026-12-15T10:00:00Z",
            "data": {"email_id": "re_wh_order_1"},
        }
    ).encode("utf-8")
    delayed_headers = _sign_svix(
        svix_id="msg_delayed_1",
        svix_timestamp=now_ts,
        raw_body=delayed_body,
        secret=secret,
    )
    # Include a rotated extra v1 signature token to verify multi-signature support
    delayed_headers["svix-signature"] = "v1,ZmFrZW9sZGtleQ== " + delayed_headers["svix-signature"]
    r_delayed = await client.post("/api/v1/webhooks/resend", content=delayed_body, headers=delayed_headers)
    assert r_delayed.status_code == 200
    assert r_delayed.json()["status"] == "delivery_delayed"

    # Duplicate event_id returns 200 duplicate without mutating state
    r_dup = await client.post("/api/v1/webhooks/resend", content=delayed_body, headers=delayed_headers)
    assert r_dup.status_code == 200
    assert r_dup.json()["status"] == "duplicate"

    # 2. Later email.bounced (10:02:00Z) arrives BEFORE older email.delivered (10:01:00Z)
    bounced_body = json.dumps(
        {
            "type": "email.bounced",
            "created_at": "2026-12-15T10:02:00Z",
            "data": {"email_id": "re_wh_order_1"},
        }
    ).encode("utf-8")
    r_bounced = await client.post(
        "/api/v1/webhooks/resend",
        content=bounced_body,
        headers=_sign_svix(
            svix_id="msg_bounced_2",
            svix_timestamp=now_ts,
            raw_body=bounced_body,
            secret=secret,
        ),
    )
    assert r_bounced.status_code == 200
    assert r_bounced.json()["status"] == "needs_reconciliation"

    # Older email.delivered (10:01:00Z) arrives out-of-order -> CANNOT erase later bounce!
    stale_delivered_body = json.dumps(
        {
            "type": "email.delivered",
            "created_at": "2026-12-15T10:01:00Z",
            "data": {"email_id": "re_wh_order_1"},
        }
    ).encode("utf-8")
    r_stale = await client.post(
        "/api/v1/webhooks/resend",
        content=stale_delivered_body,
        headers=_sign_svix(
            svix_id="msg_delivered_older",
            svix_timestamp=now_ts,
            raw_body=stale_delivered_body,
            secret=secret,
        ),
    )
    assert r_stale.status_code == 200
    assert r_stale.json()["status"] == "stale_skipped"

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", outbox_id)
        assert row["delivery_status"] == "needs_reconciliation"
        assert row["provider_delivery_status"] == "bounced"
        assert row["delivered_at"] is None
        assert row["last_event_id"] == "msg_bounced_2"
        audit = json.loads(row["reconciliation_audit"])
        assert [entry["action"] for entry in audit] == [
            "applied_delivery_delayed",
            "applied_terminal_failure",
            "stale_skipped",
        ]

    # 3. DB outage on verified webhook returns 503 so Resend retries
    def _down_pool() -> Any:
        raise RuntimeError("Database pool unavailable")

    monkeypatch.setattr(app_webhooks, "get_db_pool", _down_pool)
    retry_body = json.dumps(
        {
            "type": "email.delivered",
            "created_at": "2026-12-15T10:05:00Z",
            "data": {"email_id": "re_wh_order_1"},
        }
    ).encode("utf-8")
    r_503 = await client.post(
        "/api/v1/webhooks/resend",
        content=retry_body,
        headers=_sign_svix(
            svix_id="msg_retry_503",
            svix_timestamp=now_ts,
            raw_body=retry_body,
            secret=secret,
        ),
    )
    assert r_503.status_code == 503
    assert r_503.json()["code"] == "DATABASE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_resend_webhook_event_before_email_id_race_applies_on_send_commit(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
) -> None:
    """Webhook arriving before resend_message_id is saved queues in inbox and applies when send commits."""
    secret = "whsec_" + base64.b64encode(b"resend-race-test-secret-2026!!").decode("ascii")
    cfg = build_test_auth_settings(
        RESEND_WEBHOOK_ENABLED=True,
        RESEND_WEBHOOK_SECRET=secret,
    )
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: cfg

    # FakeEmailService will return "re_welcome_1" for the first welcome email
    email_service = FakeEmailService()
    expected_message_id = "re_welcome_1"
    now_ts = int(datetime.now(UTC).timestamp())

    # Send BOTH an older delivered (10:00) and a newer bounced (10:01) BEFORE outbox saves resend_message_id!
    # Also test normal delivered-only case on a second row.
    body_delivered = json.dumps(
        {
            "type": "email.delivered",
            "created_at": "2026-12-15T10:00:00Z",
            "data": {"email_id": expected_message_id},
        }
    ).encode("utf-8")
    r_early = await client.post(
        "/api/v1/webhooks/resend",
        content=body_delivered,
        headers=_sign_svix(
            svix_id="msg_early_delivered",
            svix_timestamp=now_ts,
            raw_body=body_delivered,
            secret=secret,
        ),
    )
    assert r_early.status_code == 200
    assert r_early.json()["status"] == "queued_for_match"

    async with db_pool.acquire() as conn:
        inbox_row = await conn.fetchrow(
            "SELECT * FROM email_webhook_inbox WHERE event_id = 'msg_early_delivered';"
        )
        assert inbox_row is not None
        assert inbox_row["applied_at"] is None
        assert inbox_row["outbox_id"] is None

        outbox_id = await _seed_user_and_outbox(conn, email="race.delivered@example.com")
        # Simulate claimed row being delivered
        claimed_row = await conn.fetchrow(
            """
            SELECT id, event_key, template_type, recipient_email, recipient_name,
                   attempt_count, resend_message_id, delivery_status, provider_delivery_status,
                   idempotency_window_expires_at,
                   FALSE AS ambiguous_expired,
                   FALSE AS lease_exhausted
            FROM email_outbox
            WHERE id = $1;
            """,
            outbox_id,
        )
        outcome = await _deliver_claimed_row(conn, claimed_row, email_service, cfg)
        assert outcome == "delivered"

        final_outbox = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", outbox_id)
        assert final_outbox["resend_message_id"] == expected_message_id
        assert final_outbox["delivery_status"] == "delivered"
        assert final_outbox["provider_delivery_status"] == "delivered"
        assert final_outbox["last_event_id"] == "msg_early_delivered"

        final_inbox = await conn.fetchrow(
            "SELECT * FROM email_webhook_inbox WHERE event_id = 'msg_early_delivered';"
        )
        assert final_inbox["applied_at"] is not None
        assert final_inbox["outbox_id"] == outbox_id

    # Second race: out-of-order bounced (10:02) and delivered (10:01) both arrive BEFORE email_id save
    race2_msg_id = "re_welcome_2"
    bounced_early = json.dumps(
        {
            "type": "email.bounced",
            "created_at": "2026-12-15T10:02:00Z",
            "data": {"email_id": race2_msg_id},
        }
    ).encode("utf-8")
    delivered_early = json.dumps(
        {
            "type": "email.delivered",
            "created_at": "2026-12-15T10:01:00Z",
            "data": {"email_id": race2_msg_id},
        }
    ).encode("utf-8")
    assert (
        await client.post(
            "/api/v1/webhooks/resend",
            content=bounced_early,
            headers=_sign_svix(
                svix_id="msg_race2_bounced",
                svix_timestamp=now_ts,
                raw_body=bounced_early,
                secret=secret,
            ),
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/v1/webhooks/resend",
            content=delivered_early,
            headers=_sign_svix(
                svix_id="msg_race2_delivered",
                svix_timestamp=now_ts,
                raw_body=delivered_early,
                secret=secret,
            ),
        )
    ).status_code == 200

    async with db_pool.acquire() as conn:
        outbox_id_2 = await _seed_user_and_outbox(conn, email="race2.bounced@example.com")
        claimed_row_2 = await conn.fetchrow(
            """
            SELECT id, event_key, template_type, recipient_email, recipient_name,
                   attempt_count, resend_message_id, delivery_status, provider_delivery_status,
                   idempotency_window_expires_at,
                   FALSE AS ambiguous_expired,
                   FALSE AS lease_exhausted
            FROM email_outbox
            WHERE id = $1;
            """,
            outbox_id_2,
        )
        outcome_2 = await _deliver_claimed_row(conn, claimed_row_2, email_service, cfg)
        assert outcome_2 == "needs_reconciliation"

        final_outbox_2 = await conn.fetchrow("SELECT * FROM email_outbox WHERE id = $1;", outbox_id_2)
        assert final_outbox_2["delivery_status"] == "needs_reconciliation"
        assert final_outbox_2["provider_delivery_status"] == "bounced"
        assert final_outbox_2["delivered_at"] is None
