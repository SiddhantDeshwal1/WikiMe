"""Repository for API idempotency keys and deterministic request hashing."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import asyncpg

from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)


def compute_request_hash(payload: bytes | str | Mapping[str, Any]) -> str:
    """Return a deterministic SHA-256 hex digest for an API request payload."""
    if isinstance(payload, bytes):
        raw = payload
    elif isinstance(payload, str):
        raw = payload.encode("utf-8")
    else:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(slots=True, frozen=True)
class IdempotencyLookupResult:
    """Outcome of checking or reserving an API idempotency key."""

    status: str  # "new" | "replay" | "conflict" | "in_progress"
    record: dict[str, Any] | None = None


class IdempotencyRepository:
    """PostgreSQL-backed API idempotency registry."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def get_or_reserve(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        scope: str,
        idempotency_key: str,
        request_hash: str,
        ttl_seconds: int = 86400,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> IdempotencyLookupResult:
        """Reserve an idempotency key or return prior replay/conflict state."""
        ts = utc_now(now)
        expires_at = ts + timedelta(seconds=max(1, int(ttl_seconds)))
        uid = as_uuid(user_id)
        ws_id = as_uuid(workspace_id)

        async with borrow_conn(self._pool, conn) as db:
            await db.execute(
                """
                DELETE FROM api_idempotency_keys
                WHERE user_id = $1
                  AND workspace_id = $2
                  AND scope = $3
                  AND idempotency_key = $4
                  AND expires_at <= $5;
                """,
                uid,
                ws_id,
                scope,
                idempotency_key,
                ts,
            )

            inserted = await db.fetchrow(
                """
                INSERT INTO api_idempotency_keys (
                    user_id, workspace_id, scope, idempotency_key,
                    request_hash, expires_at, created_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (user_id, workspace_id, scope, idempotency_key) DO NOTHING
                RETURNING *;
                """,
                uid,
                ws_id,
                scope,
                idempotency_key,
                request_hash,
                expires_at,
                ts,
            )
            if inserted is not None:
                rec = dict(inserted)
                rec["response_body"] = decode_jsonb(rec.get("response_body"), default=None)
                return IdempotencyLookupResult(status="new", record=rec)

            existing = await db.fetchrow(
                """
                SELECT * FROM api_idempotency_keys
                WHERE user_id = $1
                  AND workspace_id = $2
                  AND scope = $3
                  AND idempotency_key = $4;
                """,
                uid,
                ws_id,
                scope,
                idempotency_key,
            )
            if existing is None:
                return IdempotencyLookupResult(status="in_progress", record=None)

            rec = dict(existing)
            rec["response_body"] = decode_jsonb(rec.get("response_body"), default=None)
            if rec["request_hash"] != request_hash:
                return IdempotencyLookupResult(status="conflict", record=rec)
            if rec["response_status"] is None:
                return IdempotencyLookupResult(status="in_progress", record=rec)
            return IdempotencyLookupResult(status="replay", record=rec)

    async def store_response(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        scope: str,
        idempotency_key: str,
        response_status: int,
        response_body: Mapping[str, Any] | list[Any] | None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Persist HTTP status and JSON body for a reserved idempotency key."""
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE api_idempotency_keys
                SET response_status = $5,
                    response_body = $6::jsonb
                WHERE user_id = $1
                  AND workspace_id = $2
                  AND scope = $3
                  AND idempotency_key = $4
                RETURNING *;
                """,
                as_uuid(user_id),
                as_uuid(workspace_id),
                scope,
                idempotency_key,
                int(response_status),
                encode_jsonb(response_body, default={})
                if response_body is not None
                else None,
            )
            if row is None:
                return None
            rec = dict(row)
            rec["response_body"] = decode_jsonb(rec.get("response_body"), default=None)
            return rec

    async def delete_expired(
        self,
        *,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> int:
        """Purge expired idempotency key rows."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                "DELETE FROM api_idempotency_keys WHERE expires_at <= $1 RETURNING id;",
                ts,
            )
            return len(rows)
