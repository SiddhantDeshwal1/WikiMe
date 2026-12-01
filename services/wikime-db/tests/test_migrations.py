"""Integration tests for wikime-db migrations and idempotent owner seeding."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import (
    DEFAULT_MIGRATIONS_DIR,
    run_migrations,
    run_seed_owner,
)

SAMPLE_ARGON2ID_HASH_A = (
    "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQxMjM0NTY$AAAAAAAAAAAAAAAAAAAAAA"
)
SAMPLE_ARGON2ID_HASH_B = (
    "$argon2id$v=19$m=65536,t=3,p=4$b3RoZXJzYWx0Nzg5MA$BBBBBBBBBBBBBBBBBBBBBB"
)

ALL_MANAGED_TABLES = (
    "schema_migrations",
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
            pytest.fail("POSTGRES_URL must be set in CI to run database migration tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL migration tests.")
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


@pytest.mark.asyncio
async def test_run_migrations_applies_initial_schema_and_records_version(
    clean_pg_url: str,
) -> None:
    """Running migrations on an empty database applies 0001 and records its SHA-256 checksum."""
    applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    assert "0001_initial_auth_schema.sql" in applied

    migration_sql = (DEFAULT_MIGRATIONS_DIR / "0001_initial_auth_schema.sql").read_text(
        encoding="utf-8"
    )
    expected_checksum = hashlib.sha256(migration_sql.encode("utf-8")).hexdigest()

    conn = await asyncpg.connect(clean_pg_url)
    try:
        recorded = await conn.fetchrow(
            "SELECT version, checksum FROM schema_migrations WHERE version = $1;",
            "0001_initial_auth_schema.sql",
        )
        assert recorded is not None
        assert recorded["checksum"] == expected_checksum

        tables = await conn.fetch(
            """
            SELECT tablename
            FROM pg_tables
            WHERE schemaname = 'public';
            """
        )
        table_names = {row["tablename"] for row in tables}
        assert {
            "schema_migrations",
            "organizations",
            "workspaces",
            "users",
            "user_credentials",
            "workspace_members",
            "refresh_sessions",
            "items",
            "audit_logs",
        }.issubset(table_names)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_run_migrations_is_idempotent(clean_pg_url: str) -> None:
    """A second migration run performs no new migrations and preserves existing rows."""
    first_applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert first_applied == ["0001_initial_auth_schema.sql"]

    conn = await asyncpg.connect(clean_pg_url)
    try:
        await conn.execute(
            "INSERT INTO organizations (name) VALUES ($1);",
            "SentinelOrg",
        )
    finally:
        await conn.close()

    second_applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert second_applied == []

    conn = await asyncpg.connect(clean_pg_url)
    try:
        org_count = await conn.fetchval(
            "SELECT COUNT(*) FROM organizations WHERE name = $1;",
            "SentinelOrg",
        )
        assert org_count == 1
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_run_migrations_detects_checksum_mismatch(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Modifying an already-applied migration file raises a checksum mismatch error."""
    migration_file = tmp_path / "0001_initial_auth_schema.sql"
    migration_file.write_text(
        (DEFAULT_MIGRATIONS_DIR / "0001_initial_auth_schema.sql").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )

    await run_migrations(
        clean_pg_url,
        migrations_dir=tmp_path,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    migration_file.write_text(
        migration_file.read_text(encoding="utf-8") + "\n-- tampered\n",
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        await run_migrations(
            clean_pg_url,
            migrations_dir=tmp_path,
            max_retries=2,
            retry_delay_seconds=0.1,
        )


@pytest.mark.asyncio
async def test_seed_owner_creates_and_does_not_overwrite_password_hash(
    clean_pg_url: str,
) -> None:
    """seed-owner creates initial org/workspace/user/credentials and never overwrites an existing hash."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    created_first = await run_seed_owner(
        clean_pg_url,
        owner_email="  Owner@WikiMe.Dev ",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_A,
        owner_display_name="Owner One",
        default_org_name="WikiMe",
        default_workspace_name="Personal",
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert created_first is True

    created_second = await run_seed_owner(
        clean_pg_url,
        owner_email="owner@wikime.dev",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_B,
        owner_display_name="Different Name",
        default_org_name="WikiMe",
        default_workspace_name="Personal",
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert created_second is False

    conn = await asyncpg.connect(clean_pg_url)
    try:
        user_rows = await conn.fetch(
            "SELECT id, email, display_name, is_active FROM users WHERE email = $1;",
            "owner@wikime.dev",
        )
        assert len(user_rows) == 1
        user_row = user_rows[0]
        assert user_row["display_name"] == "Owner One"
        assert user_row["is_active"] is True

        cred_row = await conn.fetchrow(
            "SELECT password_hash, failed_attempts, locked_until FROM user_credentials WHERE user_id = $1;",
            user_row["id"],
        )
        assert cred_row is not None
        assert cred_row["password_hash"] == SAMPLE_ARGON2ID_HASH_A
        assert cred_row["password_hash"] != SAMPLE_ARGON2ID_HASH_B
        assert cred_row["failed_attempts"] == 0
        assert cred_row["locked_until"] is None

        membership_row = await conn.fetchrow(
            """
            SELECT wm.role, w.name AS workspace_name, o.name AS org_name
            FROM workspace_members wm
            JOIN workspaces w ON w.id = wm.workspace_id
            JOIN organizations o ON o.id = w.org_id
            WHERE wm.user_id = $1;
            """,
            user_row["id"],
        )
        assert membership_row is not None
        assert membership_row["role"] == "owner"
        assert membership_row["workspace_name"] == "Personal"
        assert membership_row["org_name"] == "WikiMe"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_seed_owner_rejects_plaintext_or_invalid_inputs(clean_pg_url: str) -> None:
    """seed-owner rejects plaintext passwords and malformed email addresses before DB writes."""
    with pytest.raises(ValueError, match=r"(?i)argon2id"):
        await run_seed_owner(
            clean_pg_url,
            owner_email="owner@wikime.dev",
            owner_password_hash="plaintext-password",
            max_retries=1,
            retry_delay_seconds=0.1,
        )

    with pytest.raises(ValueError, match="OWNER_EMAIL"):
        await run_seed_owner(
            clean_pg_url,
            owner_email="not-an-email",
            owner_password_hash=SAMPLE_ARGON2ID_HASH_A,
            max_retries=1,
            retry_delay_seconds=0.1,
        )


@pytest.mark.asyncio
async def test_backend_auth_queries_succeed_after_migration(clean_pg_url: str) -> None:
    """Backend auth SELECT and refresh_sessions INSERT/UPDATE queries succeed post-migration."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    await run_seed_owner(
        clean_pg_url,
        owner_email="authcheck@wikime.dev",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_A,
        owner_display_name="Auth Check",
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        auth_row = await conn.fetchrow(
            """
            SELECT
                u.id AS user_id,
                u.email,
                u.display_name,
                u.is_active,
                uc.password_hash,
                uc.failed_attempts,
                uc.locked_until,
                wm.workspace_id,
                wm.role,
                w.org_id,
                w.name AS workspace_name
            FROM users u
            JOIN user_credentials uc ON uc.user_id = u.id
            JOIN workspace_members wm ON wm.user_id = u.id
            JOIN workspaces w ON w.id = wm.workspace_id
            WHERE u.email = $1
            LIMIT 1;
            """,
            "authcheck@wikime.dev",
        )
        assert auth_row is not None
        assert auth_row["email"] == "authcheck@wikime.dev"

        family_id = uuid.uuid4()
        token_hash = hashlib.sha256(b"test-refresh-token").hexdigest()
        session_id = await conn.fetchval(
            """
            INSERT INTO refresh_sessions (
                user_id, family_id, token_hash, expires_at, user_agent, ip_address
            )
            VALUES ($1, $2, $3, CURRENT_TIMESTAMP + INTERVAL '14 days', $4, $5)
            RETURNING id;
            """,
            auth_row["user_id"],
            family_id,
            token_hash,
            "pytest",
            "127.0.0.1",
        )
        assert session_id is not None

        fetched_session = await conn.fetchrow(
            """
            SELECT id, user_id, family_id, revoked_at, replaced_by_id
            FROM refresh_sessions
            WHERE token_hash = $1;
            """,
            token_hash,
        )
        assert fetched_session is not None
        assert fetched_session["family_id"] == family_id
        assert fetched_session["revoked_at"] is None
    finally:
        await conn.close()
