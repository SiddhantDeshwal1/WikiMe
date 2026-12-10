"""Tamper-evident append-only audit_logs repository with SHA-256 hash chaining."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import asyncpg

from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)

GENESIS_HASH = "0" * 64
AUDIT_CHAIN_ADVISORY_LOCK_ID = 738192645


def compute_audit_hash(
    *,
    prev_hash: str,
    created_at: datetime,
    workspace_id: uuid.UUID | str | None,
    actor_id: uuid.UUID | str | None,
    action: str,
    resource_type: str | None,
    resource_id: str | None,
    payload: Mapping[str, Any] | None = None,
) -> str:
    """Compute SHA-256 hash chaining an audit entry to its predecessor."""
    canonical_payload = json.dumps(
        dict(payload) if payload is not None else {},
        sort_keys=True,
        separators=(",", ":"),
    )
    payload_digest = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
    created_iso = created_at.astimezone(UTC).isoformat()
    material = "|".join(
        [
            prev_hash,
            created_iso,
            str(workspace_id) if workspace_id is not None else "",
            str(actor_id) if actor_id is not None else "",
            action,
            resource_type or "",
            resource_id or "",
            payload_digest,
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class AuditRepository:
    """Append-only tamper-evident audit log repository."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def append_event(
        self,
        *,
        action: str,
        workspace_id: uuid.UUID | str | None = None,
        actor_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Append a cryptographically chained audit event inside a transaction."""
        ts = utc_now(now)
        resolved_actor = actor_id if actor_id is not None else user_id
        resolved_user = user_id if user_id is not None else actor_id
        ws_uuid = as_uuid(workspace_id) if workspace_id is not None else None
        actor_uuid = as_uuid(resolved_actor) if resolved_actor is not None else None
        user_uuid = as_uuid(resolved_user) if resolved_user is not None else None
        payload_dict = dict(payload) if payload is not None else {}

        async def _insert(db: asyncpg.Connection) -> dict[str, Any]:
            await db.execute(
                "SELECT pg_advisory_xact_lock($1);",
                AUDIT_CHAIN_ADVISORY_LOCK_ID,
            )
            last_row = await db.fetchrow(
                """
                SELECT current_hash, sha256_hash
                FROM audit_logs
                ORDER BY sequence_num DESC NULLS LAST, created_at DESC
                LIMIT 1;
                """
            )
            if last_row is None:
                prev_hash = GENESIS_HASH
            else:
                prev_hash = (
                    last_row["current_hash"]
                    or last_row["sha256_hash"]
                    or GENESIS_HASH
                )

            current_hash = compute_audit_hash(
                prev_hash=prev_hash,
                created_at=ts,
                workspace_id=ws_uuid,
                actor_id=actor_uuid,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                payload=payload_dict,
            )

            row = await db.fetchrow(
                """
                INSERT INTO audit_logs (
                    user_id, workspace_id, actor_id, action,
                    resource_type, resource_id, payload,
                    prev_hash, current_hash, sha256_hash, created_at
                )
                VALUES (
                    $1, $2, $3, $4,
                    $5, $6, $7::jsonb,
                    $8, $9, $9, $10
                )
                RETURNING *;
                """,
                user_uuid,
                ws_uuid,
                actor_uuid,
                action,
                resource_type,
                resource_id,
                encode_jsonb(payload_dict, default={}),
                prev_hash,
                current_hash,
                ts,
            )
            assert row is not None
            result = dict(row)
            result["payload"] = decode_jsonb(result.get("payload"), default={})
            return result

        async with borrow_conn(self._pool, conn) as db:
            if db.is_in_transaction():
                return await _insert(db)
            async with db.transaction():
                return await _insert(db)

    async def verify_chain(
        self,
        *,
        conn: asyncpg.Connection | None = None,
    ) -> tuple[bool, int, uuid.UUID | None]:
        """Verify SHA-256 hash chain continuity across all chained audit_logs rows."""
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT id, workspace_id, actor_id, action, resource_type,
                       resource_id, payload, prev_hash, current_hash,
                       sha256_hash, created_at, sequence_num
                FROM audit_logs
                WHERE current_hash IS NOT NULL
                ORDER BY sequence_num ASC, created_at ASC;
                """
            )
            expected_prev = GENESIS_HASH
            for idx, row in enumerate(rows):
                if idx == 0:
                    if row["prev_hash"] != expected_prev:
                        return False, idx, row["id"]
                elif row["prev_hash"] != expected_prev:
                    return False, idx, row["id"]

                payload_obj = decode_jsonb(row["payload"], default={})
                recomputed = compute_audit_hash(
                    prev_hash=row["prev_hash"],
                    created_at=row["created_at"],
                    workspace_id=row["workspace_id"],
                    actor_id=row["actor_id"],
                    action=row["action"],
                    resource_type=row["resource_type"],
                    resource_id=row["resource_id"],
                    payload=payload_obj,
                )
                if row["current_hash"] != recomputed:
                    return False, idx, row["id"]
                expected_prev = row["current_hash"]
            return True, len(rows), None
