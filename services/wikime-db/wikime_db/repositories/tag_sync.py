"""Repository for canonical item tags and the vector payload sync job queue (V1_044 A1).

PostgreSQL owns tags and `tag_revision`. Qdrant payload `tags` / `tag_revision` is only a hint
that a sync worker converges toward the *current* canonical revision.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import asyncpg

from wikime_db.repositories._base import as_uuid, borrow_conn
from wikime_db.repositories.evidence import _in_tx
from wikime_db.tags import normalize_tags

DEFAULT_MAX_SYNC_ATTEMPTS = 5
_BACKOFF_BASE_SECONDS = 5.0
_BACKOFF_CAP_SECONDS = 600.0
_MAX_ERROR_CHARS = 2000


class KnowledgeTagSyncRepository:
    """Tenant-scoped tag edits plus idempotent, lease-based vector sync jobs."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    # ------------------------------------------------------------------
    # Canonical tags
    # ------------------------------------------------------------------

    async def set_item_tags(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        tags: Sequence[str],
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Replace item tags atomically, bump `tag_revision`, and raise the sync job target.

        Raises LookupError for a foreign/deleted item or a user lacking workspace membership,
        and `wikime_db.tags.InvalidTagError` for invalid input. An unchanged tag set is a no-op.
        """
        normalized = normalize_tags(tags)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db) as tx:
            locked = await tx.fetchval(
                """
                SELECT i.id
                FROM items i
                WHERE i.id = $1
                  AND i.workspace_id = $2
                  AND i.user_id = $3
                  AND i.deleted_at IS NULL
                  AND EXISTS (
                      SELECT 1 FROM workspace_members wm
                      WHERE wm.workspace_id = i.workspace_id
                        AND wm.user_id = i.user_id
                  )
                FOR UPDATE OF i;
                """,
                iid,
                ws_id,
                uid,
            )
            if locked is None:
                raise LookupError(f"Item {iid} not found.")

            current = await tx.fetchrow(
                """
                SELECT tags, tag_revision
                FROM knowledge_item_tags
                WHERE item_id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                iid,
                ws_id,
                uid,
            )
            if current is not None and list(current["tags"]) == normalized:
                return {
                    "item_id": iid,
                    "tags": normalized,
                    "tag_revision": int(current["tag_revision"]),
                    "changed": False,
                }
            if current is None and not normalized:
                return {
                    "item_id": iid,
                    "tags": [],
                    "tag_revision": 0,
                    "changed": False,
                }

            revision = int(
                await tx.fetchval(
                    """
                    INSERT INTO knowledge_item_tags
                        (item_id, workspace_id, user_id, tags, tag_revision)
                    VALUES ($1, $2, $3, $4::text[], 1)
                    ON CONFLICT (item_id) DO UPDATE
                    SET tags = EXCLUDED.tags,
                        tag_revision = knowledge_item_tags.tag_revision + 1,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING tag_revision;
                    """,
                    iid,
                    ws_id,
                    uid,
                    normalized,
                )
            )
            await tx.execute(
                """
                INSERT INTO knowledge_vector_sync_jobs
                    (item_id, workspace_id, user_id, target_revision, state)
                VALUES ($1, $2, $3, $4, 'PENDING')
                ON CONFLICT (item_id) DO UPDATE
                SET target_revision = GREATEST(
                        knowledge_vector_sync_jobs.target_revision,
                        EXCLUDED.target_revision
                    ),
                    state = CASE
                        WHEN knowledge_vector_sync_jobs.state = 'RUNNING' THEN 'RUNNING'
                        ELSE 'PENDING'
                    END,
                    attempts = CASE
                        WHEN knowledge_vector_sync_jobs.state = 'RUNNING'
                            THEN knowledge_vector_sync_jobs.attempts
                        ELSE 0
                    END,
                    next_attempt_at = CASE
                        WHEN knowledge_vector_sync_jobs.state = 'RUNNING'
                            THEN knowledge_vector_sync_jobs.next_attempt_at
                        ELSE CURRENT_TIMESTAMP
                    END,
                    last_error = NULL,
                    completed_at = NULL,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                iid,
                ws_id,
                uid,
                revision,
            )
            return {
                "item_id": iid,
                "tags": normalized,
                "tag_revision": revision,
                "changed": True,
            }

    async def get_item_tags(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Return canonical tags for a live tenant-owned item, or None when item is unavailable.

        An item that was never tagged returns `tags=[]` and `tag_revision=0`.
        """
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT i.id AS item_id,
                       COALESCE(kit.tags, '{}'::text[]) AS tags,
                       COALESCE(kit.tag_revision, 0) AS tag_revision
                FROM items i
                LEFT JOIN knowledge_item_tags kit
                  ON kit.item_id = i.id
                 AND kit.workspace_id = i.workspace_id
                 AND kit.user_id = i.user_id
                WHERE i.id = $1
                  AND i.workspace_id = $2
                  AND i.user_id = $3
                  AND i.deleted_at IS NULL
                  AND EXISTS (
                      SELECT 1 FROM workspace_members wm
                      WHERE wm.workspace_id = i.workspace_id
                        AND wm.user_id = i.user_id
                  );
                """,
                as_uuid(item_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
            )
            if row is None:
                return None
            return {
                "item_id": row["item_id"],
                "tags": list(row["tags"]),
                "tag_revision": int(row["tag_revision"]),
            }

    async def get_item_sync_state(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Return current canonical tags/revision plus the active build id for sync workers.

        Returns None if the item is missing, deleted, or not indexed (nothing to patch).
        """
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT i.id AS item_id,
                       i.active_knowledge_build_id AS active_build_id,
                       COALESCE(kit.tags, '{}'::text[]) AS tags,
                       COALESCE(kit.tag_revision, 0) AS tag_revision
                FROM items i
                LEFT JOIN knowledge_item_tags kit
                  ON kit.item_id = i.id
                 AND kit.workspace_id = i.workspace_id
                 AND kit.user_id = i.user_id
                WHERE i.id = $1
                  AND i.workspace_id = $2
                  AND i.user_id = $3
                  AND i.deleted_at IS NULL;
                """,
                as_uuid(item_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
            )
            if row is None:
                return None
            return {
                "item_id": row["item_id"],
                "active_build_id": row["active_build_id"],
                "tags": list(row["tags"]),
                "tag_revision": int(row["tag_revision"]),
            }

    # ------------------------------------------------------------------
    # Sync job queue
    # ------------------------------------------------------------------

    async def claim_vector_sync_jobs(
        self,
        *,
        worker_id: str,
        limit: int = 10,
        lease_seconds: float = 60.0,
        max_attempts: int = DEFAULT_MAX_SYNC_ATTEMPTS,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Claim due PENDING jobs and expired RUNNING leases with FOR UPDATE SKIP LOCKED.

        Each claim consumes one attempt, so a crash-looping job is bounded: an expired lease
        with exhausted attempts is marked FAILED instead of being claimed again.
        """
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id is required.")
        clamped_limit = max(1, int(limit))
        lease = max(1.0, float(lease_seconds))
        max_att = max(1, int(max_attempts))

        async with borrow_conn(self._pool, conn) as db, _in_tx(db) as tx:
            await tx.execute(
                """
                UPDATE knowledge_vector_sync_jobs
                SET state = 'FAILED',
                    last_error = COALESCE(last_error, 'lease expired after max attempts'),
                    locked_by = NULL,
                    locked_until = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE state = 'RUNNING'
                  AND locked_until < CURRENT_TIMESTAMP
                  AND attempts >= $1;
                """,
                max_att,
            )
            rows = await tx.fetch(
                """
                WITH due AS (
                    SELECT item_id
                    FROM knowledge_vector_sync_jobs
                    WHERE (state = 'PENDING' AND next_attempt_at <= CURRENT_TIMESTAMP)
                       OR (state = 'RUNNING' AND locked_until < CURRENT_TIMESTAMP)
                    ORDER BY next_attempt_at ASC, item_id ASC
                    LIMIT $1
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE knowledge_vector_sync_jobs j
                SET state = 'RUNNING',
                    attempts = j.attempts + 1,
                    locked_by = $2,
                    locked_until = CURRENT_TIMESTAMP + make_interval(secs => $3),
                    updated_at = CURRENT_TIMESTAMP
                FROM due
                WHERE j.item_id = due.item_id
                RETURNING j.item_id, j.workspace_id, j.user_id, j.target_revision,
                          j.applied_revision, j.attempts, j.locked_by;
                """,
                clamped_limit,
                worker_id,
                lease,
            )
            return [dict(r) for r in sorted(rows, key=lambda r: str(r["item_id"]))]

    async def complete_vector_sync_job(
        self,
        *,
        item_id: uuid.UUID | str,
        worker_id: str,
        applied_revision: int,
        conn: asyncpg.Connection | None = None,
    ) -> str:
        """Finish a claimed job. Returns DONE, REQUEUED (revision moved on) or LOST (lease gone).

        DONE is recorded only when `applied_revision` equals the current canonical
        `tag_revision`; otherwise the job is re-queued at the newer revision.
        """
        iid = as_uuid(item_id)
        async with borrow_conn(self._pool, conn) as db, _in_tx(db) as tx:
            job = await tx.fetchrow(
                """
                SELECT state, locked_by
                FROM knowledge_vector_sync_jobs
                WHERE item_id = $1
                FOR UPDATE;
                """,
                iid,
            )
            if job is None or job["state"] != "RUNNING" or job["locked_by"] != worker_id:
                return "LOST"
            current = await tx.fetchval(
                "SELECT tag_revision FROM knowledge_item_tags WHERE item_id = $1;",
                iid,
            )
            current_rev = int(current or 0)
            if int(applied_revision) >= current_rev:
                await tx.execute(
                    """
                    UPDATE knowledge_vector_sync_jobs
                    SET state = 'DONE',
                        applied_revision = $2,
                        target_revision = GREATEST(target_revision, $2),
                        attempts = 0,
                        last_error = NULL,
                        locked_by = NULL,
                        locked_until = NULL,
                        completed_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE item_id = $1;
                    """,
                    iid,
                    current_rev,
                )
                return "DONE"
            await tx.execute(
                """
                UPDATE knowledge_vector_sync_jobs
                SET state = 'PENDING',
                    applied_revision = $2,
                    target_revision = $3,
                    attempts = 0,
                    locked_by = NULL,
                    locked_until = NULL,
                    next_attempt_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE item_id = $1;
                """,
                iid,
                int(applied_revision),
                current_rev,
            )
            return "REQUEUED"

    async def fail_vector_sync_job(
        self,
        *,
        item_id: uuid.UUID | str,
        worker_id: str,
        error: str,
        max_attempts: int = DEFAULT_MAX_SYNC_ATTEMPTS,
        conn: asyncpg.Connection | None = None,
    ) -> str:
        """Record a failed attempt. Returns RETRY (backoff), FAILED (attempts exhausted) or LOST."""
        iid = as_uuid(item_id)
        message = (error or "unknown error")[:_MAX_ERROR_CHARS]
        async with borrow_conn(self._pool, conn) as db, _in_tx(db) as tx:
            job = await tx.fetchrow(
                """
                SELECT state, locked_by, attempts
                FROM knowledge_vector_sync_jobs
                WHERE item_id = $1
                FOR UPDATE;
                """,
                iid,
            )
            if job is None or job["state"] != "RUNNING" or job["locked_by"] != worker_id:
                return "LOST"
            attempts = int(job["attempts"])
            if attempts >= max(1, int(max_attempts)):
                await tx.execute(
                    """
                    UPDATE knowledge_vector_sync_jobs
                    SET state = 'FAILED', last_error = $2,
                        locked_by = NULL, locked_until = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE item_id = $1;
                    """,
                    iid,
                    message,
                )
                return "FAILED"
            delay = min(_BACKOFF_CAP_SECONDS, _BACKOFF_BASE_SECONDS * (2 ** (attempts - 1)))
            await tx.execute(
                """
                UPDATE knowledge_vector_sync_jobs
                SET state = 'PENDING', last_error = $2,
                    locked_by = NULL, locked_until = NULL,
                    next_attempt_at = CURRENT_TIMESTAMP + make_interval(secs => $3),
                    updated_at = CURRENT_TIMESTAMP
                WHERE item_id = $1;
                """,
                iid,
                message,
                float(delay),
            )
            return "RETRY"

    async def get_vector_sync_job(
        self,
        *,
        item_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Return the sync job row for an item (operational/test visibility)."""
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                "SELECT * FROM knowledge_vector_sync_jobs WHERE item_id = $1;",
                as_uuid(item_id),
            )
            return dict(row) if row is not None else None
