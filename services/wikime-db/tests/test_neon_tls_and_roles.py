"""Unit and optional integration tests for Neon TLS DSN normalization and runtime role grants."""

from __future__ import annotations

import importlib.util
import logging
import os
import ssl
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg
import pytest

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

import main as db_main
from main import (
    DEFAULT_MIGRATIONS_DIR,
    Settings,
    _grant_app_role_privileges,
    _redact_postgres_url,
    normalize_postgres_url,
    resolve_app_role,
    resolve_asyncpg_ssl,
    run_migrations,
    validate_pg_identifier,
    wait_for_postgres,
)

try:
    from wikime_db import pool as db_pool
except ModuleNotFoundError as exc:
    if exc.name != "qdrant_client":
        raise
    _pool_spec = importlib.util.spec_from_file_location(
        "wikime_db.pool", DB_SERVICE_DIR / "wikime_db" / "pool.py"
    )
    assert _pool_spec is not None and _pool_spec.loader is not None
    db_pool = importlib.util.module_from_spec(_pool_spec)
    _pool_spec.loader.exec_module(db_pool)


def test_normalize_postgres_url_strips_channel_binding_and_preserves_sslmode() -> None:
    """Strips libpq-only channel_binding while keeping sslmode and other query params."""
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
        "?sslmode=require&application_name=wikime_migrate&CHANNEL_BINDING=prefer&connect_timeout=10"
    )
    assert normalize_postgres_url(multi_param_url) == (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech:5432/wikime"
        "?sslmode=require&application_name=wikime_migrate&connect_timeout=10"
    )

    only_cb_url = (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech/wikime"
        "?channel_binding=require"
    )
    assert normalize_postgres_url(only_cb_url) == (
        "postgresql://wikime_app:s3cr3t@ep-cool-123.us-east-2.aws.neon.tech/wikime"
    )

    local_url = "  postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime  "
    assert normalize_postgres_url(local_url) == (
        "postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime"
    )
    assert normalize_postgres_url("   ") == ""


def test_redact_postgres_url_hides_credentials() -> None:
    """Credential redaction strips userinfo and password query params."""
    url = (
        "postgresql://wikime_migrate:TopSecretPass!@ep-cool.neon.tech:5432/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    redacted = _redact_postgres_url(url)
    assert "TopSecretPass!" not in redacted
    assert "wikime_migrate" not in redacted
    assert redacted == (
        "postgresql://ep-cool.neon.tech:5432/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )

    at_in_pass = "postgresql://user:p@ss@word@localhost:5432/wikime"
    assert _redact_postgres_url(at_in_pass) == "postgresql://localhost:5432/wikime"

    query_pass = "postgresql://localhost:5432/wikime?password=secret123&sslmode=require"
    redacted_query = _redact_postgres_url(query_pass)
    assert "secret123" not in redacted_query
    assert "sslmode=require" in redacted_query

    assert _redact_postgres_url("") == "<empty>"
    assert _redact_postgres_url("postgresql://[::1") == "<invalid-postgres-url>"


@pytest.mark.parametrize(
    "valid_role",
    ["wikime_app", "_app_role", "a123", "a" * 63],
)
def test_validate_pg_identifier_accepts_valid_roles(valid_role: str) -> None:
    """Valid PostgreSQL lowercase role identifiers pass validation."""
    assert validate_pg_identifier(f"  {valid_role} ") == valid_role


@pytest.mark.parametrize(
    "invalid_role",
    [
        "",
        "   ",
        "WikimeApp",
        "1wikime_app",
        "wikime-app",
        "wikime app",
        "wikime_app; DROP TABLE users;",
        '"wikime_app"',
        "a" * 64,
    ],
)
def test_validate_pg_identifier_rejects_invalid_roles(invalid_role: str) -> None:
    """Unsafe or malformed PostgreSQL role identifiers raise ValueError."""
    with pytest.raises(ValueError, match="Invalid PostgreSQL role identifier"):
        validate_pg_identifier(invalid_role)


def test_resolve_app_role_behavior() -> None:
    """Resolves runtime role only when POSTGRES_MIGRATE_USER is set and distinct."""
    assert resolve_app_role("wikime_dev", None) is None
    assert resolve_app_role("wikime_dev", "") is None
    assert resolve_app_role("wikime", "wikime") is None
    assert resolve_app_role(None, "wikime_migrate") is None
    assert resolve_app_role("wikime_app", "wikime_migrate") == "wikime_app"

    with pytest.raises(ValueError, match="Invalid PostgreSQL role identifier"):
        resolve_app_role("wikime_app; DROP TABLE users;", "wikime_migrate")


def test_settings_loads_postgres_user_and_migrate_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings reads POSTGRES_URL, POSTGRES_USER, and POSTGRES_MIGRATE_USER from env."""
    monkeypatch.setenv(
        "POSTGRES_URL",
        "postgresql://wikime_migrate:secret@ep-test.neon.tech/wikime?sslmode=verify-full",
    )
    monkeypatch.setenv("POSTGRES_USER", "wikime_app")
    monkeypatch.setenv("POSTGRES_MIGRATE_USER", "wikime_migrate")

    cfg = Settings()
    assert cfg.postgres_user == "wikime_app"
    assert cfg.postgres_migrate_user == "wikime_migrate"
    assert "sslmode=verify-full" in cfg.postgres_url


class _FakeConn:
    """Minimal fake asyncpg connection recording executed SQL statements."""

    def __init__(self, current_user: str) -> None:
        self.current_user = current_user
        self.executed: list[str] = []
        self.in_tx = False

    async def fetchval(self, query: str) -> str:
        assert query == "SELECT current_user;"
        return self.current_user

    async def execute(self, statement: str) -> None:
        self.executed.append(statement)

    @asynccontextmanager
    async def transaction(self) -> Any:
        self.in_tx = True
        try:
            yield
        finally:
            self.in_tx = False


@pytest.mark.asyncio
async def test_grant_app_role_privileges_skips_when_same_as_current_user() -> None:
    """Single-role setups where current_user == app_role execute no GRANT DDL."""
    conn = _FakeConn(current_user="wikime_dev")
    await _grant_app_role_privileges(conn, "wikime_dev")
    assert conn.executed == []


@pytest.mark.asyncio
async def test_grant_app_role_privileges_executes_least_privilege_ddl() -> None:
    """Distinct runtime role receives schema usage, DML, sequence, and default grants."""
    conn = _FakeConn(current_user="wikime_migrate")
    await _grant_app_role_privileges(conn, "wikime_app")

    assert conn.executed == [
        "GRANT USAGE ON SCHEMA public TO wikime_app;",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO wikime_app;",
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO wikime_app;",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO wikime_app;",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO wikime_app;",
    ]


@pytest.mark.asyncio
async def test_wait_for_postgres_normalizes_url_and_redacts_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """wait_for_postgres strips channel_binding before connecting and hides secrets in logs."""
    captured_urls: list[str] = []

    class _FakeConnected:
        async def execute(self, _sql: str) -> None:
            return None

        async def close(self) -> None:
            return None

    async def fake_connect(dsn: str, **kwargs: Any) -> _FakeConnected:
        captured_urls.append(dsn)
        assert kwargs.get("ssl") is True
        return _FakeConnected()

    monkeypatch.setattr(asyncpg, "connect", fake_connect)

    raw_url = (
        "postgresql://wikime_migrate:SuperSecret99!@ep-test.neon.tech/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    with caplog.at_level(logging.INFO, logger=db_main.logger.name):
        conn = await wait_for_postgres(raw_url, max_retries=1, retry_delay_seconds=0.01)
        await conn.close()

    assert captured_urls == [
        "postgresql://wikime_migrate:SuperSecret99!@ep-test.neon.tech/wikime?sslmode=verify-full"
    ]
    log_text = caplog.text
    assert "SuperSecret99!" not in log_text
    assert "wikime_migrate" not in log_text
    assert "ep-test.neon.tech/wikime?sslmode=verify-full" in log_text


def test_resolve_asyncpg_ssl_handles_verify_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify-full/verify-ca without custom root cert resolve to system CA SSL."""
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    assert resolve_asyncpg_ssl("postgresql://u:p@host/db?sslmode=verify-full") is True

    verify_ca_ctx = resolve_asyncpg_ssl("postgresql://u:p@host/db?sslmode=verify-ca")
    assert isinstance(verify_ca_ctx, ssl.SSLContext)
    assert verify_ca_ctx.check_hostname is False
    assert verify_ca_ctx.verify_mode == ssl.CERT_REQUIRED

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


def test_pool_normalize_and_resolve_asyncpg_ssl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wikime_db.pool helpers normalize channel_binding and resolve system CA SSL."""
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    raw_url = (
        "postgresql://wikime_app:s3cr3t@ep-test.us-east-2.aws.neon.tech/wikime"
        "?sslmode=verify-full&channel_binding=require"
    )
    normalized = db_pool.normalize_postgres_url(raw_url)
    assert normalized == (
        "postgresql://wikime_app:s3cr3t@ep-test.us-east-2.aws.neon.tech/wikime"
        "?sslmode=verify-full"
    )
    assert db_pool.resolve_asyncpg_ssl(normalized) is True

    verify_ca_ctx = db_pool.resolve_asyncpg_ssl(
        "postgresql://u:p@host/db?sslmode=verify-ca"
    )
    assert isinstance(verify_ca_ctx, ssl.SSLContext)
    assert verify_ca_ctx.check_hostname is False
    assert verify_ca_ctx.verify_mode == ssl.CERT_REQUIRED
    assert db_pool.resolve_asyncpg_ssl("postgresql://u:p@host/db?sslmode=require") is None

    monkeypatch.setenv("PGSSLROOTCERT", "/etc/ssl/custom.crt")
    assert db_pool.resolve_asyncpg_ssl(normalized) is None


@pytest.mark.asyncio
async def test_create_pool_normalizes_dsn_and_sets_ssl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wikime_db.pool.create_pool strips channel_binding and passes ssl=True for verify-full."""
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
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
    pool = await db_pool.create_pool(
        raw_url, min_size=1, max_size=4, command_timeout=45.0
    )
    assert pool is not None
    await db_pool.close_pool(pool)

    assert len(captured_calls) == 1
    assert captured_calls[0]["dsn"] == (
        "postgresql://wikime_app:TopSecretPass99!@ep-test.neon.tech:5432/wikime"
        "?sslmode=verify-full"
    )
    assert captured_calls[0]["ssl"] is True
    assert captured_calls[0]["min_size"] == 1
    assert captured_calls[0]["max_size"] == 4
    assert captured_calls[0]["command_timeout"] == 45.0


@pytest.mark.asyncio
async def test_create_pool_respects_explicit_ssl_and_rejects_blank_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create_pool preserves caller-provided ssl and fails loudly on empty/blank DSN."""
    with pytest.raises(ValueError, match="postgres_url"):
        await db_pool.create_pool("")
    with pytest.raises(ValueError, match="postgres_url"):
        await db_pool.create_pool("   ")

    captured_calls: list[dict[str, Any]] = []
    custom_ctx = ssl.create_default_context()

    async def fake_create_pool(**kwargs: Any) -> object:
        captured_calls.append(kwargs)
        return object()

    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)
    await db_pool.create_pool(
        "postgresql://u:p@ep-test.neon.tech/wikime?sslmode=verify-full&channel_binding=require",
        ssl=custom_ctx,
    )
    assert len(captured_calls) == 1
    assert captured_calls[0]["ssl"] is custom_ctx
    assert captured_calls[0]["dsn"] == (
        "postgresql://u:p@ep-test.neon.tech/wikime?sslmode=verify-full"
    )


@pytest.mark.asyncio
async def test_run_migrations_rejects_invalid_app_role_fast() -> None:
    """Invalid app_role identifier fails immediately before any DB connection attempt."""
    with pytest.raises(ValueError, match="Invalid PostgreSQL role identifier"):
        await run_migrations(
            "postgresql://wikime_dev:secret@localhost:5432/wikime",
            migrations_dir=DEFAULT_MIGRATIONS_DIR,
            max_retries=1,
            retry_delay_seconds=0.01,
            app_role="wikime_app; DROP TABLE users;--",
        )


@pytest.mark.asyncio
async def test_run_migrations_integration_with_channel_binding_and_app_role() -> None:
    """Optional live Postgres test verifying channel_binding stripping and role grants."""
    postgres_url = os.getenv("POSTGRES_URL", "").strip()
    if not postgres_url:
        pytest.skip("POSTGRES_URL is not set; skipping live Neon/Postgres integration test.")

    normalized = normalize_postgres_url(postgres_url)
    sep = "&" if "?" in normalized else "?"
    url_with_cb = f"{normalized}{sep}channel_binding=require"

    try:
        conn = await asyncpg.connect(normalized, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    try:
        current_user = await conn.fetchval("SELECT current_user;")
        # Same-role run with channel_binding=require must succeed cleanly.
        await run_migrations(
            url_with_cb,
            migrations_dir=DEFAULT_MIGRATIONS_DIR,
            max_retries=2,
            retry_delay_seconds=0.1,
            app_role=current_user,
        )

        # If current_user can create roles, also verify distinct role grants end-to-end.
        temp_role = "wikime_test_app_role"
        can_create_role = False
        try:
            await conn.execute(
                f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{temp_role}') THEN
                        CREATE ROLE {temp_role} NOLOGIN;
                    END IF;
                END
                $$;
                """
            )
            can_create_role = True
        except asyncpg.InsufficientPrivilegeError:
            can_create_role = False

        if can_create_role:
            try:
                await run_migrations(
                    url_with_cb,
                    migrations_dir=DEFAULT_MIGRATIONS_DIR,
                    max_retries=2,
                    retry_delay_seconds=0.1,
                    app_role=temp_role,
                )
                can_select = await conn.fetchval(
                    "SELECT has_table_privilege($1, 'public.users', 'SELECT');",
                    temp_role,
                )
                can_insert = await conn.fetchval(
                    "SELECT has_table_privilege($1, 'public.users', 'INSERT');",
                    temp_role,
                )
                can_truncate = await conn.fetchval(
                    "SELECT has_table_privilege($1, 'public.users', 'TRUNCATE');",
                    temp_role,
                )
                assert can_select is True
                assert can_insert is True
                assert can_truncate is False
            finally:
                await conn.execute(
                    f"""
                    REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {temp_role};
                    REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {temp_role};
                    REVOKE ALL ON SCHEMA public FROM {temp_role};
                    ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {temp_role};
                    ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {temp_role};
                    DROP ROLE IF EXISTS {temp_role};
                    """
                )
    finally:
        await conn.close()
