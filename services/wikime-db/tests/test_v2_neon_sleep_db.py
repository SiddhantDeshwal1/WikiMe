"""Tests for V1_046 Neon-sleep pool lifecycle and webhook/reconciliation schema."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import close_pool, create_pool
from wikime_db import pool as db_pool

ALL_MANAGED_TABLES = (
    "schema_migrations",
    "knowledge_vector_sync_jobs",
    "knowledge_item_tags",
    "knowledge_chunk_identifiers",
    "knowledge_chunks",
    "knowledge_index_builds",
    "memory_version_assertions",
    "assertion_relationships",
    "assertion_evidence",
    "knowledge_assertions",
    "knowledge_blocks",
    "memory_version_sources",
    "knowledge_source_revisions",
    "ai_token_usage_events",
    "daily_ai_token_usage",
    "api_idempotency_keys",
    "conversation_messages",
    "conversations",
    "conflicts",
    "knowledge_jobs",
    "memory_chunks",
    "upload_sources",
    "ingest_drafts",
    "item_versions",
    "email_webhook_inbox",
    "email_outbox",
    "auth_exchange_codes",
    "oauth_states",
    "oauth_identities",
    "signup_challenges",
    "audit_logs",
    "items",
    "refresh_sessions",
    "workspace_members",
    "user_credentials",
    "users",
    "workspaces",
    "organizations",
)


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail(
                "POSTGRES_URL must be set in CI to run Neon-sleep DB tests."
            )
        pytest.skip("POSTGRES_URL is not set; skipping Neon-sleep DB tests.")
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def clean_pg_url() -> str:
    """Provide a reachable PostgreSQL URL with a clean schema before and after each test."""
    postgres_url = _get_test_postgres_url()
    try:
        conn = await asyncpg.connect(postgres_url, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        if os.getenv("CI"):
            pytest.fail(f"Unable to connect to PostgreSQL in CI: {exc}")
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    try:
        await _drop_all_managed_tables(conn)
    finally:
        await conn.close()

    try:
        yield postgres_url
    finally:
        cleanup_conn = await asyncpg.connect(postgres_url, timeout=5.0)
        try:
            await _drop_all_managed_tables(cleanup_conn)
        finally:
            await cleanup_conn.close()


def test_create_pool_neon_sleep_defaults() -> None:
    """create_pool defaults to min_size=0 and max_inactive_connection_lifetime=60.0."""
    sig = inspect.signature(create_pool)
    assert sig.parameters["min_size"].default == 0
    assert sig.parameters["max_size"].default == 10
    assert sig.parameters["command_timeout"].default == 60.0
    assert sig.parameters["max_inactive_connection_lifetime"].default == 60.0


@pytest.mark.asyncio
async def test_create_pool_passes_inactive_lifetime_only_when_not_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create_pool omits max_inactive_connection_lifetime when None and keeps verify-full SSL."""
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    captured_calls: list[dict[str, Any]] = []

    class _FakePool:
        async def close(self) -> None:
            return None

    async def fake_create_pool(**kwargs: Any) -> _FakePool:
        captured_calls.append(kwargs)
        return _FakePool()

    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)

    dsn = "postgresql://u:p@ep-test.neon.tech:5432/wikime?sslmode=verify-full"

    pool_default = await db_pool.create_pool(dsn)
    await close_pool(pool_default)

    pool_none = await db_pool.create_pool(dsn, max_inactive_connection_lifetime=None)
    await close_pool(pool_none)

    assert len(captured_calls) == 2
    assert captured_calls[0]["min_size"] == 0
    assert captured_calls[0]["max_size"] == 10
    assert captured_calls[0]["command_timeout"] == 60.0
    assert captured_calls[0]["max_inactive_connection_lifetime"] == 60.0
    assert captured_calls[0]["ssl"] is True

    assert "max_inactive_connection_lifetime" not in captured_calls[1]
    assert captured_calls[1]["min_size"] == 0
    assert captured_calls[1]["ssl"] is True


@pytest.mark.asyncio
async def test_pool_idle_zero_sessions_eviction_and_cold_reconnect(
    clean_pg_url: str,
) -> None:
    """Pool starts with 0 PG sessions, opens on acquire, evicts idle connections, and reconnects."""
    observer_conn = await asyncpg.connect(clean_pg_url, timeout=5.0)
    app_name = f"wikime_sleep_test_{uuid.uuid4().hex[:12]}"
    pool = await create_pool(
        clean_pg_url,
        max_inactive_connection_lifetime=0.2,
        server_settings={"application_name": app_name},
    )
    try:
        # 1. Immediately after create_pool (min_size=0), zero sessions exist in pg_stat_activity
        assert pool.get_size() == 0
        initial_sessions = await observer_conn.fetchval(
            "SELECT COUNT(*) FROM pg_stat_activity WHERE application_name = $1;",
            app_name,
        )
        assert initial_sessions == 0

        # 2. Acquiring opens a real connection
        async with pool.acquire() as conn:
            first_pid = await conn.fetchval("SELECT pg_backend_pid();")
            assert isinstance(first_pid, int)
            active_sessions = await observer_conn.fetchval(
                "SELECT COUNT(*) FROM pg_stat_activity WHERE application_name = $1;",
                app_name,
            )
            assert active_sessions == 1
            assert pool.get_size() == 1

        # 3. After max_inactive_connection_lifetime=0.2 elapses, idle connection is evicted
        evicted = False
        for _ in range(30):
            await asyncio.sleep(0.1)
            remaining = await observer_conn.fetchval(
                "SELECT COUNT(*) FROM pg_stat_activity WHERE application_name = $1;",
                app_name,
            )
            if remaining == 0 and pool.get_size() == 0:
                evicted = True
                break
        assert evicted is True, "Expected idle asyncpg pool connection to be evicted."

        # 4. Cold reconnect after pool idle eviction works seamlessly
        async with pool.acquire() as conn:
            second_pid = await conn.fetchval("SELECT pg_backend_pid();")
            assert await conn.fetchval("SELECT 1;") == 1
            assert second_pid != first_pid
            reconnected_sessions = await observer_conn.fetchval(
                "SELECT COUNT(*) FROM pg_stat_activity WHERE application_name = $1;",
                app_name,
            )
            assert reconnected_sessions == 1
    finally:
        await close_pool(pool)
        await observer_conn.close()


@pytest.mark.asyncio
async def test_webhook_inbox_and_email_outbox_reconcile_live_pg(
    clean_pg_url: str,
) -> None:
    """email_webhook_inbox unique (provider, event_id) and email_outbox reconciliation columns work cleanly."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    pool = await create_pool(clean_pg_url)
    try:
        async with pool.acquire() as conn:
            user_id = await conn.fetchval(
                """
                INSERT INTO users (email, display_name, email_verified_at)
                VALUES ('sleep-webhook@wikime.dev', 'Sleep Webhook', CURRENT_TIMESTAMP)
                RETURNING id;
                """
            )
            outbox_id = await conn.fetchval(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name,
                    delivery_status, resend_message_id, accepted_at, provider_delivery_status
                )
                VALUES (
                    $1, 'welcome:sleep-webhook', 'welcome', 'sleep-webhook@wikime.dev', 'Sleep Webhook',
                    'accepted', 're_live_123', CURRENT_TIMESTAMP, 'accepted'
                )
                RETURNING id;
                """,
                user_id,
            )

            event_ts = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
            inbox_id = await conn.fetchval(
                """
                INSERT INTO email_webhook_inbox (
                    provider, event_id, provider_event_at, email_id, event_type,
                    raw_payload, applied_at, outbox_id
                )
                VALUES (
                    'resend', 'evt_live_001', $1, 're_live_123', 'email.delivered',
                    $2::jsonb, CURRENT_TIMESTAMP, $3
                )
                RETURNING id;
                """,
                event_ts,
                json.dumps({"type": "email.delivered", "data": {"email_id": "re_live_123"}}),
                outbox_id,
            )
            assert inbox_id is not None

            # Duplicate (provider, event_id) must fail
            with pytest.raises(asyncpg.UniqueViolationError):
                await conn.execute(
                    """
                    INSERT INTO email_webhook_inbox (
                        provider, event_id, provider_event_at, email_id, event_type
                    )
                    VALUES ('resend', 'evt_live_001', $1, 're_live_123', 'email.delivered');
                    """,
                    event_ts,
                )

            # Update email_outbox reconciliation columns and needs_reconciliation transition
            audit_entry = [
                {
                    "at": "2026-12-15T10:05:00Z",
                    "from": "accepted",
                    "to": "needs_reconciliation",
                    "reason": "test_reconcile",
                }
            ]
            await conn.execute(
                """
                UPDATE email_outbox
                SET delivery_status = 'needs_reconciliation',
                    provider_delivery_status = 'ambiguous',
                    last_provider_event_at = $2,
                    last_event_id = 'evt_live_001',
                    last_event_type = 'email.delivered',
                    reconciliation_audit = $3::jsonb
                WHERE id = $1;
                """,
                outbox_id,
                event_ts,
                json.dumps(audit_entry),
            )

            updated = await conn.fetchrow(
                """
                SELECT delivery_status, provider_delivery_status,
                       last_provider_event_at, last_event_id, reconciliation_audit
                FROM email_outbox
                WHERE id = $1;
                """,
                outbox_id,
            )
            assert updated is not None
            assert updated["delivery_status"] == "needs_reconciliation"
            assert updated["provider_delivery_status"] == "ambiguous"
            assert updated["last_provider_event_at"] == event_ts
            assert updated["last_event_id"] == "evt_live_001"
            assert json.loads(updated["reconciliation_audit"]) == audit_entry
    finally:
        await close_pool(pool)
