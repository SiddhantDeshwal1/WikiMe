"""Shared repository helpers for asyncpg connection borrowing, JSONB, and deterministic time."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import asyncpg


def utc_now(now: datetime | None = None) -> datetime:
    """Return an explicit UTC timestamp or current UTC time for deterministic testing."""
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    """Convert UUID or string representation to uuid.UUID."""
    if isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def encode_jsonb(value: Any, *, default: Any = None) -> str:
    """Serialize Python value into a JSON string for asyncpg JSONB parameters."""
    payload = default if value is None else value
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def decode_jsonb(value: Any, *, default: Any = None) -> Any:
    """Decode asyncpg JSONB column whether returned as str or pre-decoded object."""
    if value is None:
        return default
    if isinstance(value, str):
        return json.loads(value)
    return value


@asynccontextmanager
async def borrow_conn(
    pool: asyncpg.Pool | None,
    conn: asyncpg.Connection | None = None,
) -> AsyncIterator[asyncpg.Connection]:
    """Use an explicit transaction connection or acquire one from the pool."""
    if conn is not None:
        yield conn
        return
    if pool is None:
        raise ValueError("Either pool or conn must be provided.")
    async with pool.acquire() as acquired:
        yield acquired


@asynccontextmanager
async def in_tx(db: asyncpg.Connection) -> AsyncIterator[asyncpg.Connection]:
    """Run inside a transaction unless the caller already opened one."""
    if db.is_in_transaction():
        yield db
        return
    async with db.transaction():
        yield db
