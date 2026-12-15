"""Unit and optional integration tests for Neon TLS DSN normalization and DB pool init."""

from __future__ import annotations

import logging
import os
import ssl
from typing import Any

import asyncpg
import pytest
from app import db as app_db
from app.auth.worker import OutboxWorkerRunner
from app.config import Settings, get_settings, validate_runtime_settings
from app.db import (
    _redact_postgres_url,
    check_db_health,
    close_db_pool,
    init_db_pool,
    normalize_postgres_url,
    resolve_asyncpg_ssl,
)


def test_normalize_postgres_url_strips_channel_binding_and_preserves_sslmode() -> None:
    """Strips libpq-only channel_binding while preserving sslmode and other params."""
    neon_url = (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    assert normalize_postgres_url(neon_url) == (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech/wikime"
        "?sslmode=verify-full"
    )

    multi_param_url = (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech:5432/wikime"
        "?sslmode=require&application_name=wikime_backend&channel_binding=require"
    )
    assert normalize_postgres_url(multi_param_url) == (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech:5432/wikime"
        "?sslmode=require&application_name=wikime_backend"
    )

    only_cb_url = (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech/wikime"
        "?channel_binding=require"
    )
    assert normalize_postgres_url(only_cb_url) == (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech/wikime"
    )

    assert normalize_postgres_url("   ") == ""


def test_redact_postgres_url_hides_credentials() -> None:
    """Redacts embedded user/password and query-string password parameters."""
    url = (
        "postgresql://wikime_app:MySecretPw!@ep-test.neon.tech:5432/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    redacted = _redact_postgres_url(url)
    assert "MySecretPw!" not in redacted
    assert "wikime_app" not in redacted
    assert redacted == (
        "postgresql://ep-test.neon.tech:5432/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )

    assert _redact_postgres_url("") == "<empty>"
    assert _redact_postgres_url("postgresql://[::1") == "<invalid-postgres-url>"


def test_asyncpg_parses_normalized_neon_url_with_verify_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """asyncpg parses normalized Neon URL + resolved SSL without leaking channel_binding."""
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    raw_url = (
        "postgresql://wikime_app:secret@ep-test.us-east-2.aws.neon.tech/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    normalized = normalize_postgres_url(raw_url)
    ssl_arg = resolve_asyncpg_ssl(normalized)
    assert ssl_arg is True

    _, params = asyncpg.connect_utils._parse_connect_dsn_and_args(
        dsn=normalized,
        host=None,
        port=None,
        user=None,
        password=None,
        passfile=None,
        database=None,
        ssl=ssl_arg,
        service=None,
        servicefile=None,
        direct_tls=False,
        server_settings=None,
        target_session_attrs=None,
        krbsrvname=None,
        gsslib=None,
    )
    assert params.server_settings is None
    assert params.sslmode == asyncpg.connect_utils.SSLMode.verify_full
    assert isinstance(params.ssl, ssl.SSLContext)
    assert params.ssl.check_hostname is True
    assert params.ssl.verify_mode == ssl.CERT_REQUIRED


def test_resolve_asyncpg_ssl_respects_custom_cert_and_require_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Custom sslrootcert, PGSSLROOTCERT, and sslmode=require do not override asyncpg."""
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    assert resolve_asyncpg_ssl("postgresql://u:p@host/db?sslmode=require") is None
    assert (
        resolve_asyncpg_ssl(
            "postgresql://u:p@host/db?sslmode=verify-full&sslrootcert=/etc/ssl/custom.crt"
        )
        is None
    )
    assert (
        resolve_asyncpg_ssl(
            "postgresql://u:p@host/db?sslmode=verify-full&sslrootcert=system"
        )
        is True
    )
    monkeypatch.setenv("PGSSLROOTCERT", "/etc/ssl/custom.crt")
    assert resolve_asyncpg_ssl("postgresql://u:p@host/db?sslmode=verify-full") is None


def test_settings_loads_neon_postgres_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings loads Neon POSTGRES_URL and passes production runtime validation."""
    neon_url = (
        "postgresql://wikime_app:secret@ep-test.us-east-2.aws.neon.tech/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("POSTGRES_URL", neon_url)
    monkeypatch.setenv(
        "JWT_SECRET",
        "wikime-test-production-jwt-secret-key-at-least-32-chars",
    )
    get_settings.cache_clear()
    try:
        cfg = get_settings()
        assert isinstance(cfg, Settings)
        assert cfg.POSTGRES_URL == neon_url
        validate_runtime_settings(cfg)
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_init_db_pool_rejects_empty_postgres_url() -> None:
    """init_db_pool fails loudly when POSTGRES_URL is empty or whitespace."""
    with pytest.raises(ValueError, match="POSTGRES_URL"):
        await init_db_pool("   ")


@pytest.mark.asyncio
async def test_init_db_pool_normalizes_dsn_and_redacts_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """init_db_pool passes normalized DSN to asyncpg.create_pool and never logs secrets."""
    captured_calls: list[dict[str, Any]] = []

    class _FakePool:
        async def close(self) -> None:
            return None

    async def fake_create_pool(**kwargs: Any) -> _FakePool:
        captured_calls.append(kwargs)
        return _FakePool()

    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)

    raw_url = (
        "postgresql://wikime_app:TopSecretPass99!@ep-test.neon.tech:5432/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    with caplog.at_level(logging.INFO, logger=app_db.logger.name):
        pool = await init_db_pool(
            raw_url,
            min_size=1,
            max_size=4,
            max_inactive_connection_lifetime=None,
        )
        assert pool is not None
        await close_db_pool()

    assert len(captured_calls) == 1
    assert captured_calls[0]["dsn"] == (
        "postgresql://wikime_app:TopSecretPass99!@ep-test.neon.tech:5432/wikime"
        "?sslmode=verify-full"
    )
    assert captured_calls[0]["ssl"] is True
    assert "max_inactive_connection_lifetime" not in captured_calls[0]
    assert "TopSecretPass99!" not in caplog.text
    assert "wikime_app" not in caplog.text
    assert "ep-test.neon.tech:5432/wikime?sslmode=verify-full" in caplog.text


@pytest.mark.asyncio
async def test_init_db_pool_forwards_scale_to_zero_pool_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """init_db_pool forwards min_size=0 and max_inactive_connection_lifetime when set."""
    captured_calls: list[dict[str, Any]] = []

    class _FakePool:
        async def close(self) -> None:
            return None

    async def fake_create_pool(**kwargs: Any) -> _FakePool:
        captured_calls.append(kwargs)
        return _FakePool()

    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)

    pool = await init_db_pool(
        "postgresql://wikime_app:secret@ep-test.neon.tech:5432/wikime?sslmode=verify-full",
        min_size=0,
        max_size=5,
        max_inactive_connection_lifetime=60.0,
    )
    assert pool is not None
    await close_db_pool()

    assert len(captured_calls) == 1
    assert captured_calls[0]["min_size"] == 0
    assert captured_calls[0]["max_size"] == 5
    assert captured_calls[0]["max_inactive_connection_lifetime"] == 60.0


def test_outbox_worker_dormant_timer_and_daily_recovery_schedule() -> None:
    """OutboxWorkerRunner computes local timer deadlines vs 03:00 UTC daily recovery."""
    from datetime import UTC, datetime, timedelta

    cfg = Settings(
        _env_file=None,
        OUTBOX_DAILY_RECOVERY_HOUR_UTC=3,
    )

    class _DummyPool:
        pass

    class _DummyEmailService:
        pass

    runner = OutboxWorkerRunner(
        cfg=cfg,
        pool=_DummyPool(),  # type: ignore[arg-type]
        email_service=_DummyEmailService(),  # type: ignore[arg-type]
        claim_owner="test-dormant-schedule",
    )

    now = datetime(2026, 12, 15, 2, 0, 0, tzinfo=UTC)
    next_recovery = runner.next_daily_recovery_at(now)
    assert next_recovery == datetime(2026, 12, 15, 3, 0, 0, tzinfo=UTC)

    # At or after 03:00 UTC, schedules next day's 03:00 UTC
    assert runner.next_daily_recovery_at(next_recovery) == datetime(
        2026, 12, 16, 3, 0, 0, tzinfo=UTC
    )

    # No due rows -> sleeps until 03:00 UTC daily recovery
    delay, reason = runner.compute_wait_timeout(
        now=now,
        next_due_at=None,
        next_recovery_at=next_recovery,
    )
    assert reason == "daily_recovery"
    assert delay == 3600.0

    # Earlier retry/lease deadline -> sleeps until local timer
    retry_at = now + timedelta(seconds=90)
    delay, reason = runner.compute_wait_timeout(
        now=now,
        next_due_at=retry_at,
        next_recovery_at=next_recovery,
    )
    assert reason == "local_timer"
    assert delay == 90.0


@pytest.mark.asyncio
async def test_init_db_pool_live_postgres_with_channel_binding() -> None:
    """Optional live Postgres test verifying pool init and healthcheck with channel_binding."""
    postgres_url = os.getenv("POSTGRES_URL", "").strip()
    if not postgres_url:
        pytest.skip("POSTGRES_URL is not set; skipping live Neon/Postgres pool test.")

    normalized = normalize_postgres_url(postgres_url)
    try:
        probe = await asyncpg.connect(normalized, timeout=5.0)
        await probe.close()
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    sep = "&" if "?" in normalized else "?"
    url_with_cb = f"{normalized}{sep}channel_binding=require"
    try:
        await init_db_pool(url_with_cb, min_size=1, max_size=2)
        assert await check_db_health() is True
    finally:
        await close_db_pool()
