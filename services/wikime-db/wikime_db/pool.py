"""PostgreSQL connection pool and workspace advisory locking helpers."""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg


async def create_pool(
    postgres_url: str,
    *,
    min_size: int = 2,
    max_size: int = 10,
    command_timeout: float = 60.0,
    **kwargs: Any,
) -> asyncpg.Pool:
    """Create and return an initialized asyncpg connection pool."""
    if not postgres_url or not isinstance(postgres_url, str):
        raise ValueError("postgres_url must be a non-empty connection string.")
    return await asyncpg.create_pool(
        dsn=postgres_url,
        min_size=min_size,
        max_size=max_size,
        command_timeout=command_timeout,
        **kwargs,
    )


async def close_pool(pool: asyncpg.Pool | None) -> None:
    """Gracefully close an asyncpg connection pool if present."""
    if pool is not None:
        await pool.close()


async def acquire_workspace_lock(
    conn: asyncpg.Connection,
    workspace_id: uuid.UUID | str,
    user_id: uuid.UUID | str,
) -> None:
    """Acquire a transaction-scoped advisory lock keyed by (workspace_id, user_id).

    Must be called inside an active transaction (`async with conn.transaction():`).
    Serializes concurrent publication/mutation writes for the same tenant user
    without blocking other workspaces or users.
    """
    if not conn.is_in_transaction():
        raise RuntimeError(
            "acquire_workspace_lock must be called inside an active PostgreSQL transaction."
        )
    lock_key = f"{workspace_id}:{user_id}"
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0));",
        lock_key,
    )
