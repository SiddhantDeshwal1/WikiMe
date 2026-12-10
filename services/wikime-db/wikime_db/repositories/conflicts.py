"""Repository for conflict records detected during upload review or publish recheck."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import asyncpg

from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)

VALID_RESOLUTION_ACTIONS: frozenset[str] = frozenset(
    {"KEEP_BOTH", "REPLACE_EXISTING", "MERGE", "DISCARD_NEW"}
)


def _row_to_conflict(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["claim_comparison"] = decode_jsonb(data.get("claim_comparison"), default={})
    return data


class ConflictRepository:
    """Data access for conflicts table."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def create_conflict(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        existing_item_id: uuid.UUID | str,
        existing_version_id: uuid.UUID | str | None = None,
        review_revision: int = 1,
        conflict_scope: str = "upload_review",
        match_kind: str,
        similarity_score: float,
        requires_resolution: bool = True,
        claim_comparison: Mapping[str, Any] | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Insert a conflict record for an ingest draft."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                INSERT INTO conflicts (
                    ingest_id, workspace_id, user_id, existing_item_id,
                    existing_version_id, review_revision, conflict_scope,
                    match_kind, similarity_score, requires_resolution,
                    claim_comparison, resolution_status, created_at, updated_at
                )
                VALUES (
                    $1, $2, $3, $4,
                    $5, $6, $7,
                    $8, $9, $10,
                    $11::jsonb, 'PENDING', $12, $12
                )
                RETURNING *;
                """,
                as_uuid(ingest_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
                as_uuid(existing_item_id),
                as_uuid(existing_version_id) if existing_version_id is not None else None,
                int(review_revision),
                conflict_scope,
                match_kind,
                float(similarity_score),
                bool(requires_resolution),
                encode_jsonb(
                    dict(claim_comparison) if claim_comparison is not None else {},
                    default={},
                ),
                ts,
            )
            assert row is not None
            return _row_to_conflict(row)

    async def list_conflicts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        ingest_id: uuid.UUID | str | None = None,
        status: str | None = "PENDING",
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List conflicts scoped by workspace_id, user_id, optional ingest_id and status."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(ingest_id) if ingest_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT c.*, i.title AS existing_title, i.summary AS existing_summary
                FROM conflicts c
                LEFT JOIN items i ON i.id = c.existing_item_id
                WHERE c.workspace_id = $1
                  AND c.user_id = $2
                  AND ($3::uuid IS NULL OR c.ingest_id = $3::uuid)
                  AND ($4::text IS NULL OR c.resolution_status = $4::text)
                ORDER BY c.similarity_score DESC, c.created_at DESC;
                """,
                ws_id,
                uid,
                iid,
                status,
            )
            return [_row_to_conflict(r) for r in rows]

    async def get_conflict(
        self,
        *,
        conflict_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch a single conflict scoped to workspace and user."""
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT * FROM conflicts
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                as_uuid(conflict_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
            )
            return _row_to_conflict(row) if row is not None else None

    async def resolve_conflict(
        self,
        *,
        conflict_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        action: str,
        merged_draft_version_id: uuid.UUID | str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Resolve a PENDING conflict with one of the 4 canonical resolution actions."""
        if action not in VALID_RESOLUTION_ACTIONS:
            raise ValueError(f"Unsupported conflict resolution action: {action}")
        ts = utc_now(now)
        cid = as_uuid(conflict_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE conflicts
                SET resolution_status = 'RESOLVED',
                    resolution_action = $4,
                    merged_draft_version_id = COALESCE($5, merged_draft_version_id),
                    resolved_at = $6,
                    updated_at = $6
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND resolution_status = 'PENDING'
                RETURNING *;
                """,
                cid,
                ws_id,
                uid,
                action,
                as_uuid(merged_draft_version_id)
                if merged_draft_version_id is not None
                else None,
                ts,
            )
            if row is None:
                raise LookupError(f"Pending conflict {cid} not found.")
            return _row_to_conflict(row)

    async def count_unresolved_mandatory(
        self,
        *,
        ingest_id: uuid.UUID | str,
        review_revision: int,
        conn: asyncpg.Connection | None = None,
    ) -> int:
        """Count unresolved mandatory conflicts for the current draft revision."""
        async with borrow_conn(self._pool, conn) as db:
            count = await db.fetchval(
                """
                SELECT COUNT(*)
                FROM conflicts
                WHERE ingest_id = $1
                  AND review_revision = $2
                  AND requires_resolution = TRUE
                  AND resolution_status = 'PENDING';
                """,
                as_uuid(ingest_id),
                int(review_revision),
            )
            return int(count or 0)

    async def supersede_old_conflicts(
        self,
        *,
        ingest_id: uuid.UUID | str,
        below_revision: int,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> int:
        """Mark pending conflicts from older revisions as SUPERSEDED_BY_EDIT."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                UPDATE conflicts
                SET resolution_status = 'SUPERSEDED_BY_EDIT',
                    updated_at = $3
                WHERE ingest_id = $1
                  AND review_revision < $2
                  AND resolution_status = 'PENDING'
                RETURNING id;
                """,
                as_uuid(ingest_id),
                int(below_revision),
                ts,
            )
            return len(rows)

    async def get_resolved_actions_for_ingest(
        self,
        *,
        ingest_id: uuid.UUID | str,
        review_revision: int,
        actions: Sequence[str] | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch resolved conflicts for a draft revision (e.g. REPLACE_EXISTING targets)."""
        action_list = list(actions) if actions else None
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT *
                FROM conflicts
                WHERE ingest_id = $1
                  AND review_revision = $2
                  AND resolution_status = 'RESOLVED'
                  AND ($3::text[] IS NULL OR resolution_action = ANY($3::text[]))
                ORDER BY resolved_at ASC;
                """,
                as_uuid(ingest_id),
                int(review_revision),
                action_list,
            )
            return [_row_to_conflict(r) for r in rows]
