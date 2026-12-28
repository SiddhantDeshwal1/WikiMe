"""Source-wide reference inspection, deletion cascade, and unreferenced pruning."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

import asyncpg

from wikime_db.pool import acquire_workspace_lock
from wikime_db.repositories._base import as_uuid, borrow_conn, in_tx, utc_now

if TYPE_CHECKING:
    from wikime_db.repositories._evidence.sources import SourceRevisionsRepository

class SourceRetentionRepository:
    """Source-wide reference inspection, deletion cascade, and unreferenced pruning."""

    def __init__(
        self,
        pool: asyncpg.Pool | None = None,
        *,
        sources: SourceRevisionsRepository,
    ) -> None:
        self._pool = pool
        self._sources = sources

    async def list_source_revision_references(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """List non-deleted memories and active drafts referencing a source revision."""
        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            rev = await self._sources.get_source_revision(
                source_revision_id=rev_id,
                workspace_id=ws_id,
                user_id=uid,
                include_deleted=False,
                conn=db,
            )
            if rev is None:
                return None

            memory_rows = await db.fetch(
                """
                SELECT
                    i.id AS item_id,
                    i.title,
                    iv.id AS item_version_id,
                    mvs.source_role,
                    COALESCE(i.current_version_id = iv.id, FALSE) AS is_current_version
                FROM memory_version_sources mvs
                JOIN item_versions iv
                  ON iv.id = mvs.item_version_id
                 AND iv.workspace_id = mvs.workspace_id
                 AND iv.user_id = mvs.user_id
                JOIN items i
                  ON i.id = iv.item_id
                 AND i.workspace_id = iv.workspace_id
                 AND i.user_id = iv.user_id
                WHERE mvs.source_revision_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status <> 'DELETED'
                ORDER BY is_current_version DESC, i.updated_at DESC, iv.version_number DESC, mvs.id ASC;
                """,
                rev_id,
                ws_id,
                uid,
            )

            draft_rows = await db.fetch(
                """
                SELECT
                    id AS ingest_id,
                    status,
                    proposed_title AS title
                FROM ingest_drafts
                WHERE source_revision_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND status NOT IN ('DISCARDED', 'INDEXED')
                ORDER BY updated_at DESC, id ASC;
                """,
                rev_id,
                ws_id,
                uid,
            )

            return {
                "source_revision": rev,
                "memories": [dict(r) for r in memory_rows],
                "drafts": [dict(r) for r in draft_rows],
            }

    async def delete_source_revision_everywhere(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        deleted_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Atomically soft-delete a source revision and cascade revocations across memories, builds, and drafts."""
        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(deleted_at)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            await acquire_workspace_lock(db, ws_id, uid)

            rev_row = await db.fetchrow(
                """
                SELECT id
                FROM knowledge_source_revisions
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL
                FOR UPDATE;
                """,
                rev_id,
                ws_id,
                uid,
            )
            if rev_row is None:
                return None

            await db.execute(
                """
                UPDATE knowledge_source_revisions
                SET deleted_at = $4
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL;
                """,
                rev_id,
                ws_id,
                uid,
                ts,
            )

            await db.execute(
                """
                UPDATE knowledge_assertions
                SET deleted_at = $4
                WHERE source_revision_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL;
                """,
                rev_id,
                ws_id,
                uid,
                ts,
            )

            await db.execute(
                """
                UPDATE memory_version_assertions mva
                SET inclusion_status = 'EXCLUDED'
                FROM knowledge_assertions ka
                WHERE mva.assertion_id = ka.id
                  AND ka.source_revision_id = $1
                  AND mva.workspace_id = $2
                  AND mva.user_id = $3
                  AND ka.workspace_id = $2
                  AND ka.user_id = $3
                  AND mva.inclusion_status <> 'EXCLUDED';
                """,
                rev_id,
                ws_id,
                uid,
            )

            ref_build_rows = await db.fetch(
                """
                SELECT b.id, b.item_id, b.state
                FROM knowledge_index_builds b
                WHERE b.workspace_id = $2
                  AND b.user_id = $3
                  AND (
                      EXISTS (
                          SELECT 1
                          FROM knowledge_chunks kc
                          WHERE kc.build_id = b.id
                            AND kc.source_revision_id = $1
                            AND kc.workspace_id = $2
                            AND kc.user_id = $3
                      )
                      OR EXISTS (
                          SELECT 1
                          FROM memory_version_sources mvs
                          WHERE mvs.item_version_id = b.item_version_id
                            AND mvs.source_revision_id = $1
                            AND mvs.workspace_id = $2
                            AND mvs.user_id = $3
                      )
                  )
                ORDER BY b.created_at ASC, b.id ASC
                FOR UPDATE;
                """,
                rev_id,
                ws_id,
                uid,
            )

            to_fail_ids = [
                r["id"]
                for r in ref_build_rows
                if r["state"] in {"PENDING", "BUILDING", "VALIDATED", "ACTIVE"}
            ]
            invalidated_build_ids: list[uuid.UUID] = []
            build_item_ids: list[uuid.UUID] = []
            if to_fail_ids:
                failed_rows = await db.fetch(
                    """
                    UPDATE knowledge_index_builds
                    SET state = 'FAILED',
                        failed_at = $4,
                        failure_code = 'SOURCE_DELETED',
                        failure_message = 'Referenced source revision deleted.',
                        updated_at = $4
                    WHERE id = ANY($1::uuid[])
                      AND workspace_id = $2
                      AND user_id = $3
                      AND state IN ('PENDING', 'BUILDING', 'VALIDATED', 'ACTIVE')
                    RETURNING id, item_id;
                    """,
                    to_fail_ids,
                    ws_id,
                    uid,
                    ts,
                )
                failed_by_id = {r["id"]: r["item_id"] for r in failed_rows}
                for bid in to_fail_ids:
                    if bid in failed_by_id:
                        invalidated_build_ids.append(bid)
                        build_item_ids.append(failed_by_id[bid])

            mvs_item_rows = await db.fetch(
                """
                SELECT DISTINCT iv.item_id
                FROM memory_version_sources mvs
                JOIN item_versions iv
                  ON iv.id = mvs.item_version_id
                 AND iv.workspace_id = mvs.workspace_id
                 AND iv.user_id = mvs.user_id
                JOIN items i
                  ON i.id = iv.item_id
                 AND i.workspace_id = iv.workspace_id
                 AND i.user_id = iv.user_id
                WHERE mvs.source_revision_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status <> 'DELETED'
                ORDER BY iv.item_id ASC;
                """,
                rev_id,
                ws_id,
                uid,
            )

            candidate_item_ids = list(
                dict.fromkeys([r["item_id"] for r in mvs_item_rows] + build_item_ids)
            )
            affected_item_ids: list[uuid.UUID] = []
            if candidate_item_ids or invalidated_build_ids:
                impacted_rows = await db.fetch(
                    """
                    UPDATE items
                    SET active_knowledge_build_id = CASE
                            WHEN active_knowledge_build_id = ANY($4::uuid[]) THEN NULL
                            ELSE active_knowledge_build_id
                        END,
                        knowledge_revision = knowledge_revision + 1,
                        updated_at = $5
                    WHERE workspace_id = $2
                      AND user_id = $3
                      AND deleted_at IS NULL
                      AND (
                          id = ANY($1::uuid[])
                          OR active_knowledge_build_id = ANY($4::uuid[])
                      )
                    RETURNING id;
                    """,
                    candidate_item_ids,
                    ws_id,
                    uid,
                    invalidated_build_ids,
                    ts,
                )
                affected_item_ids = sorted(
                    (r["id"] for r in impacted_rows),
                    key=str,
                )

            await db.execute(
                """
                UPDATE ingest_drafts
                SET analyzed_source_revision_id = NULL,
                    updated_at = $4
                WHERE workspace_id = $2
                  AND user_id = $3
                  AND status NOT IN ('DISCARDED', 'INDEXED')
                  AND (
                      source_revision_id = $1
                      OR analyzed_source_revision_id = $1
                  );
                """,
                rev_id,
                ws_id,
                uid,
                ts,
            )

            new_ws_rev = await db.fetchval(
                """
                UPDATE workspaces
                SET knowledge_revision = knowledge_revision + 1
                WHERE id = $1
                RETURNING knowledge_revision;
                """,
                ws_id,
            )
            if new_ws_rev is None:
                raise LookupError(f"Workspace {ws_id} not found.")

            return {
                "source_revision_id": rev_id,
                "affected_item_ids": affected_item_ids,
                "invalidated_build_ids": invalidated_build_ids,
                "knowledge_revision": int(new_ws_rev),
            }

    async def revoke_memory_and_prune_unreferenced_sources(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        deleted_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Revoke an item and prune any source revisions no longer referenced by active items or drafts."""
        iid = as_uuid(item_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(deleted_at)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            await acquire_workspace_lock(db, ws_id, uid)

            item_row = await db.fetchrow(
                """
                SELECT id, deleted_at, lifecycle_status
                FROM items
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                FOR UPDATE;
                """,
                iid,
                ws_id,
                uid,
            )

            candidate_rows = await db.fetch(
                """
                SELECT ksr.id, ksr.created_at
                FROM knowledge_source_revisions ksr
                WHERE ksr.workspace_id = $2
                  AND ksr.user_id = $3
                  AND ksr.deleted_at IS NULL
                  AND (
                      EXISTS (
                          SELECT 1
                          FROM memory_version_sources mvs
                          JOIN item_versions iv
                            ON iv.id = mvs.item_version_id
                           AND iv.workspace_id = mvs.workspace_id
                           AND iv.user_id = mvs.user_id
                          WHERE iv.item_id = $1
                            AND mvs.source_revision_id = ksr.id
                            AND mvs.workspace_id = $2
                            AND mvs.user_id = $3
                      )
                      OR EXISTS (
                          SELECT 1
                          FROM ingest_drafts d
                          WHERE d.item_id = $1
                            AND d.workspace_id = $2
                            AND d.user_id = $3
                            AND d.status NOT IN ('DISCARDED', 'INDEXED')
                            AND (
                                d.source_revision_id = ksr.id
                                OR d.analyzed_source_revision_id = ksr.id
                            )
                      )
                  )
                ORDER BY ksr.created_at ASC, ksr.id ASC
                FOR UPDATE;
                """,
                iid,
                ws_id,
                uid,
            )

            if item_row is not None:
                if (
                    item_row["deleted_at"] is None
                    or item_row["lifecycle_status"] != "DELETED"
                ):
                    await db.execute(
                        """
                        UPDATE items
                        SET lifecycle_status = 'DELETED',
                            status = 'deleted',
                            active_knowledge_build_id = NULL,
                            knowledge_revision = knowledge_revision + 1,
                            deleted_at = COALESCE(deleted_at, $4),
                            updated_at = $4
                        WHERE id = $1
                          AND workspace_id = $2
                          AND user_id = $3;
                        """,
                        iid,
                        ws_id,
                        uid,
                        ts,
                    )
                else:
                    await db.execute(
                        """
                        UPDATE items
                        SET active_knowledge_build_id = NULL,
                            updated_at = $4
                        WHERE id = $1
                          AND workspace_id = $2
                          AND user_id = $3
                          AND active_knowledge_build_id IS NOT NULL;
                        """,
                        iid,
                        ws_id,
                        uid,
                        ts,
                    )

                await db.execute(
                    """
                    UPDATE item_versions
                    SET status = 'DELETED'
                    WHERE item_id = $1
                      AND workspace_id = $2
                      AND user_id = $3
                      AND status NOT IN ('SUPERSEDED', 'DELETED', 'DISCARDED');
                    """,
                    iid,
                    ws_id,
                    uid,
                )

                await db.execute(
                    """
                    UPDATE knowledge_index_builds
                    SET state = 'FAILED',
                        failed_at = $4,
                        failure_code = 'MEMORY_DELETED',
                        failure_message = 'Memory revoked.',
                        updated_at = $4
                    WHERE item_id = $1
                      AND workspace_id = $2
                      AND user_id = $3
                      AND state IN ('PENDING', 'BUILDING', 'VALIDATED', 'ACTIVE');
                    """,
                    iid,
                    ws_id,
                    uid,
                    ts,
                )

                await db.execute(
                    """
                    UPDATE ingest_drafts
                    SET status = 'DISCARDED',
                        analyzed_source_revision_id = NULL,
                        updated_at = $4
                    WHERE item_id = $1
                      AND workspace_id = $2
                      AND user_id = $3
                      AND status NOT IN ('DISCARDED', 'INDEXED');
                    """,
                    iid,
                    ws_id,
                    uid,
                    ts,
                )

            retained_source_revision_ids: list[uuid.UUID] = []
            pruned_source_revision_ids: list[uuid.UUID] = []

            if candidate_rows:
                candidate_ids = [r["id"] for r in candidate_rows]
                still_referenced_rows = await db.fetch(
                    """
                    SELECT DISTINCT t.cand_id
                    FROM unnest($1::uuid[]) AS t(cand_id)
                    WHERE EXISTS (
                        SELECT 1
                        FROM memory_version_sources mvs
                        JOIN item_versions iv
                          ON iv.id = mvs.item_version_id
                         AND iv.workspace_id = mvs.workspace_id
                         AND iv.user_id = mvs.user_id
                        JOIN items i
                          ON i.id = iv.item_id
                         AND i.workspace_id = iv.workspace_id
                         AND i.user_id = iv.user_id
                        WHERE mvs.source_revision_id = t.cand_id
                          AND mvs.workspace_id = $2
                          AND mvs.user_id = $3
                          AND i.id <> $4
                          AND i.deleted_at IS NULL
                          AND i.lifecycle_status <> 'DELETED'
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM ingest_drafts d
                        WHERE (
                            d.source_revision_id = t.cand_id
                            OR d.analyzed_source_revision_id = t.cand_id
                        )
                          AND d.workspace_id = $2
                          AND d.user_id = $3
                          AND d.item_id IS DISTINCT FROM $4
                          AND d.status NOT IN ('DISCARDED', 'INDEXED')
                    );
                    """,
                    candidate_ids,
                    ws_id,
                    uid,
                    iid,
                )
                retained_set = {r["cand_id"] for r in still_referenced_rows}

                for cand_id in candidate_ids:
                    if cand_id in retained_set:
                        retained_source_revision_ids.append(cand_id)
                    else:
                        pruned_source_revision_ids.append(cand_id)

                if pruned_source_revision_ids:
                    await db.execute(
                        """
                        UPDATE knowledge_source_revisions
                        SET deleted_at = $4
                        WHERE id = ANY($1::uuid[])
                          AND workspace_id = $2
                          AND user_id = $3
                          AND deleted_at IS NULL;
                        """,
                        pruned_source_revision_ids,
                        ws_id,
                        uid,
                        ts,
                    )
                    await db.execute(
                        """
                        UPDATE knowledge_assertions
                        SET deleted_at = $4
                        WHERE source_revision_id = ANY($1::uuid[])
                          AND workspace_id = $2
                          AND user_id = $3
                          AND deleted_at IS NULL;
                        """,
                        pruned_source_revision_ids,
                        ws_id,
                        uid,
                        ts,
                    )
                    await db.execute(
                        """
                        UPDATE memory_version_assertions mva
                        SET inclusion_status = 'EXCLUDED'
                        FROM knowledge_assertions ka
                        WHERE mva.assertion_id = ka.id
                          AND ka.source_revision_id = ANY($1::uuid[])
                          AND mva.workspace_id = $2
                          AND mva.user_id = $3
                          AND ka.workspace_id = $2
                          AND ka.user_id = $3
                          AND mva.inclusion_status <> 'EXCLUDED';
                        """,
                        pruned_source_revision_ids,
                        ws_id,
                        uid,
                    )

            new_ws_rev = await db.fetchval(
                """
                UPDATE workspaces
                SET knowledge_revision = knowledge_revision + 1
                WHERE id = $1
                RETURNING knowledge_revision;
                """,
                ws_id,
            )
            if new_ws_rev is None:
                raise LookupError(f"Workspace {ws_id} not found.")

            return {
                "item_id": iid,
                "retained_source_revision_ids": retained_source_revision_ids,
                "pruned_source_revision_ids": pruned_source_revision_ids,
                "knowledge_revision": int(new_ws_rev),
            }
