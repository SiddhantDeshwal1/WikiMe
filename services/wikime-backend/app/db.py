import logging
from collections.abc import AsyncIterator

import asyncpg

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None


async def init_db_pool(
    postgres_url: str,
    *,
    min_size: int = 2,
    max_size: int = 10,
) -> asyncpg.Pool:
    """Initialize and store the shared asyncpg connection pool."""
    global _pool
    if not postgres_url or not postgres_url.strip():
        raise ValueError(
            "POSTGRES_URL must be configured before initializing the DB pool."
        )

    if _pool is not None:
        await _pool.close()
        _pool = None

    _pool = await asyncpg.create_pool(
        dsn=postgres_url,
        min_size=min_size,
        max_size=max_size,
        command_timeout=30,
    )
    return _pool


async def close_db_pool() -> None:
    """Close the shared asyncpg connection pool if open."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_db_pool() -> asyncpg.Pool:
    """Return the active asyncpg connection pool or raise if uninitialized."""
    if _pool is None:
        raise RuntimeError("Database pool has not been initialized.")
    return _pool


async def get_conn() -> AsyncIterator[asyncpg.Connection]:
    """FastAPI dependency that yields a pooled asyncpg connection."""
    pool = get_db_pool()
    async with pool.acquire() as conn:
        yield conn


async def check_db_health() -> bool:
    """Execute a lightweight SELECT 1 probe against PostgreSQL."""
    if _pool is None:
        return False
    try:
        async with _pool.acquire() as conn:
            result = await conn.fetchval("SELECT 1")
            return result == 1
    except Exception:
        logger.warning("Database health check failed", exc_info=True)
        return False
