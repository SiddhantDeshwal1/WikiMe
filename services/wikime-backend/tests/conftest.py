"""Pytest configuration and async fixtures for wikime-backend authentication tests."""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

MIGRATION_SQL_PATH = (
    BACKEND_DIR.parent / "wikime-db" / "migrations" / "0001_initial_auth_schema.sql"
)

# Configure deterministic test environment before importing app.config / app.main
os.environ.setdefault("ENVIRONMENT", "production")
os.environ.setdefault(
    "JWT_SECRET",
    "wikime-pytest-jwt-signing-key-9f8e7d6c5b4a3210-fedcba9876543210",
)
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("ACCESS_TOKEN_TTL_MINUTES", "15")
os.environ.setdefault("REFRESH_TOKEN_TTL_DAYS", "14")
os.environ.setdefault("COOKIE_SECURE", "true")
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "https://wikime.dev")
os.environ.setdefault("LOGIN_MAX_ATTEMPTS", "5")
os.environ.setdefault("LOGIN_LOCKOUT_MINUTES", "15")

from app.config import get_settings
from app.db import get_db_pool
from app.main import app
from app.security import hash_password


def _require_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI to run backend auth tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL-backed backend tests.")
    return url


async def _ensure_schema_initialized(postgres_url: str) -> None:
    if not MIGRATION_SQL_PATH.is_file():
        pytest.fail(f"Migration SQL file not found at {MIGRATION_SQL_PATH}")

    try:
        conn = await asyncpg.connect(postgres_url, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        if os.getenv("CI"):
            pytest.fail(f"Unable to connect to PostgreSQL in CI: {exc}")
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    try:
        sql_script = MIGRATION_SQL_PATH.read_text(encoding="utf-8")
        await conn.execute(sql_script)
    finally:
        await conn.close()


async def _truncate_auth_tables(conn: asyncpg.Connection) -> None:
    await conn.execute(
        """
        TRUNCATE TABLE
            refresh_sessions,
            workspace_members,
            user_credentials,
            users,
            workspaces,
            organizations
        RESTART IDENTITY CASCADE;
        """
    )


@pytest_asyncio.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Provide an ASGI AsyncClient running app lifespan against a clean PostgreSQL schema."""
    postgres_url = _require_postgres_url()
    await _ensure_schema_initialized(postgres_url)

    os.environ["POSTGRES_URL"] = postgres_url
    get_settings.cache_clear()
    # Update the module-level settings instance imported by app.main
    from app import config as app_config

    app_config.settings.POSTGRES_URL = postgres_url

    async with LifespanManager(app) as manager:
        pool = get_db_pool()
        async with pool.acquire() as conn:
            await _truncate_auth_tables(conn)

        transport = ASGITransport(app=manager.app)
        async with AsyncClient(
            transport=transport,
            base_url="https://testserver",
        ) as async_client:
            try:
                yield async_client
            finally:
                app.dependency_overrides.clear()
                async with pool.acquire() as conn:
                    await _truncate_auth_tables(conn)


@pytest_asyncio.fixture
async def db_pool(client: AsyncClient) -> asyncpg.Pool:
    """Expose the active asyncpg pool initialized by the app lifespan."""
    return get_db_pool()


@pytest_asyncio.fixture
async def seeded_user(db_pool: asyncpg.Pool) -> dict[str, Any]:
    """Seed an active owner user with Argon2id credentials and Personal workspace."""
    email = "owner@wikime.dev"
    password = "CorrectHorseBatteryStaple!"
    display_name = "WikiMe Owner"
    password_hash = hash_password(password)

    async with db_pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            "WikiMe",
        )
        workspace_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
            org_id,
            "Personal",
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, is_active)
            VALUES ($1, $2, TRUE)
            RETURNING id;
            """,
            email,
            display_name,
        )
        await conn.execute(
            """
            INSERT INTO user_credentials (user_id, password_hash)
            VALUES ($1, $2);
            """,
            user_id,
            password_hash,
        )
        await conn.execute(
            """
            INSERT INTO workspace_members (workspace_id, user_id, role)
            VALUES ($1, $2, 'owner');
            """,
            workspace_id,
            user_id,
        )

    return {
        "user_id": user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id)),
        "email": email,
        "password": password,
        "display_name": display_name,
        "org_id": org_id if isinstance(org_id, uuid.UUID) else uuid.UUID(str(org_id)),
        "workspace_id": (
            workspace_id
            if isinstance(workspace_id, uuid.UUID)
            else uuid.UUID(str(workspace_id))
        ),
        "workspace_name": "Personal",
        "role": "owner",
    }
