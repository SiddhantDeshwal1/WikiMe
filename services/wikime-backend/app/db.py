import logging
import os
import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None


def _redact_postgres_url(postgres_url: str) -> str:
    """Return PostgreSQL target without embedded credentials for safe logging."""
    if not postgres_url or not postgres_url.strip():
        return "<empty>"
    try:
        parts = urlsplit(postgres_url.strip())
    except ValueError:
        return "<invalid-postgres-url>"

    host_part = parts.netloc.rsplit("@", 1)[-1]
    query_part = ""
    if parts.query:
        safe_params = [
            (key, "***" if key.lower() in {"password", "sslpassword"} else value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
        ]
        query_part = urlencode(safe_params)

    if parts.scheme and host_part:
        return urlunsplit((parts.scheme, host_part, parts.path, query_part, ""))
    if host_part:
        return f"{host_part}{parts.path}" + (f"?{query_part}" if query_part else "")
    return "<redacted>"


def normalize_postgres_url(postgres_url: str) -> str:
    """Normalize a PostgreSQL DSN for asyncpg compatibility.

    Strips the libpq-only ``channel_binding`` query parameter (which asyncpg
    otherwise forwards as an unknown PostgreSQL startup parameter) while
    preserving ``sslmode`` and all other connection parameters.
    """
    stripped = postgres_url.strip()
    if not stripped:
        return ""

    parts = urlsplit(stripped)
    if not parts.query:
        return stripped

    query_params = parse_qsl(parts.query, keep_blank_values=True)
    filtered_params = [
        (key, value)
        for key, value in query_params
        if key.lower() != "channel_binding"
    ]
    if len(filtered_params) == len(query_params):
        return stripped

    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(filtered_params),
            parts.fragment,
        )
    )


def resolve_asyncpg_ssl(postgres_url: str) -> Any:
    """Return an explicit asyncpg ``ssl`` argument when system CA trust is needed.

    asyncpg 0.32.0 handles ``sslmode=verify-full`` / ``verify-ca`` by looking only
    for ``sslrootcert``, ``PGSSLROOTCERT``, or ``~/.postgresql/root.crt`` rather
    than falling back to system CA certificates. When ``sslmode`` requires
    certificate verification and no custom root cert file is configured, return
    ``True`` (for ``verify-full``) or a system-CA ``SSLContext`` (for
    ``verify-ca``) so asyncpg uses the container's ``ca-certificates`` bundle.
    """
    stripped = postgres_url.strip()
    if not stripped:
        return None

    parts = urlsplit(stripped)
    params = {
        key.lower(): value
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    }
    sslmode = params.get("sslmode", "").strip().lower()
    if sslmode not in {"verify-full", "verify-ca"}:
        return None

    sslrootcert = params.get("sslrootcert", "").strip()
    if sslrootcert and sslrootcert.lower() != "system":
        return None
    if os.getenv("PGSSLROOTCERT", "").strip():
        return None
    if sslrootcert.lower() != "system":
        try:
            if (Path.home() / ".postgresql" / "root.crt").is_file():
                return None
        except RuntimeError:
            pass

    if sslmode == "verify-full":
        return True

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


async def init_db_pool(
    postgres_url: str,
    *,
    min_size: int = 2,
    max_size: int = 10,
    max_inactive_connection_lifetime: float | None = None,
) -> asyncpg.Pool:
    """Initialize and store the shared asyncpg connection pool."""
    global _pool
    normalized_url = normalize_postgres_url(postgres_url)
    if not normalized_url:
        raise ValueError(
            "POSTGRES_URL must be configured before initializing the DB pool."
        )

    if _pool is not None:
        await _pool.close()
        _pool = None

    logger.info(
        "Initializing PostgreSQL pool (%s)...",
        _redact_postgres_url(normalized_url),
    )
    ssl_arg = resolve_asyncpg_ssl(normalized_url)
    pool_kwargs: dict[str, Any] = {
        "dsn": normalized_url,
        "min_size": min_size,
        "max_size": max_size,
        "command_timeout": 30,
    }
    if max_inactive_connection_lifetime is not None:
        pool_kwargs["max_inactive_connection_lifetime"] = (
            max_inactive_connection_lifetime
        )
    if ssl_arg is not None:
        pool_kwargs["ssl"] = ssl_arg
    _pool = await asyncpg.create_pool(**pool_kwargs)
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
