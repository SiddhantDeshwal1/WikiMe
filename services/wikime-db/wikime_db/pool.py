"""PostgreSQL connection pool and workspace advisory locking helpers."""

from __future__ import annotations

import os
import ssl
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg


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


async def create_pool(
    postgres_url: str,
    *,
    min_size: int = 0,
    max_size: int = 10,
    command_timeout: float = 60.0,
    max_inactive_connection_lifetime: float | None = 60.0,
    **kwargs: Any,
) -> asyncpg.Pool:
    """Create and return an initialized asyncpg connection pool."""
    if not postgres_url or not isinstance(postgres_url, str):
        raise ValueError("postgres_url must be a non-empty connection string.")
    normalized_url = normalize_postgres_url(postgres_url)
    if not normalized_url:
        raise ValueError("postgres_url must be a non-empty connection string.")

    pool_kwargs: dict[str, Any] = {
        "dsn": normalized_url,
        "min_size": min_size,
        "max_size": max_size,
        "command_timeout": command_timeout,
        **kwargs,
    }
    if max_inactive_connection_lifetime is not None:
        pool_kwargs["max_inactive_connection_lifetime"] = (
            max_inactive_connection_lifetime
        )
    if "ssl" not in pool_kwargs or pool_kwargs["ssl"] is None:
        ssl_arg = resolve_asyncpg_ssl(normalized_url)
        if ssl_arg is not None:
            pool_kwargs["ssl"] = ssl_arg

    return await asyncpg.create_pool(**pool_kwargs)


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
