"""Build activation, CAS version/build publication, and rollback operations."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

import asyncpg

from wikime_db.pool import acquire_workspace_lock
from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    in_tx,
    utc_now,
)
from wikime_db.repositories._evidence.errors import (
    InvalidBuildTransitionError,
    KnowledgeRevisionConflictError,
    UnsafeBuildRollbackError,
)
from wikime_db.repositories._evidence.sql import _row_to_build, _row_to_version

if TYPE_CHECKING:
    from wikime_db.repositories._evidence.assertions import AssertionsEvidenceRepository

class BuildActivationRepository:
    """Build activation, CAS version/build publication, and rollback operations."""

    def __init__(
        self,
        pool: asyncpg.Pool | None = None,
        *,
        assertions: AssertionsEvidenceRepository,
    ) -> None:
        self._pool = pool
        self._assertions = assertions

    async def activate_build(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Atomically activate a VALIDATED build after verifying item/version/source integrity."""
        bid = as_uuid(build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            build = await db.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                bid,
                ws_id,
                uid,
            )
            if build is None:
                raise LookupError(f"Build {bid} not found for tenant.")

            if build["state"] not in {"VALIDATED", "ACTIVE"}:
                raise InvalidBuildTransitionError(
                    f"Cannot activate build {bid} from state {build['state']}."
                )

            item = await db.fetchrow(
                """
                SELECT * FROM items
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                build["item_id"],
                ws_id,
                uid,
            )
            if item is None:
                raise LookupError(f"Item {build['item_id']} not found for tenant.")
            if item["deleted_at"] is not None or item["lifecycle_status"] in {
                "DELETED",
                "SUPERSEDED",
            }:
                raise InvalidBuildTransitionError(
                    f"Cannot activate build {bid} for deleted or superseded item {item['id']}."
                )
            if item["current_version_id"] != build["item_version_id"]:
                raise InvalidBuildTransitionError(
                    f"Build {bid} version {build['item_version_id']} does not match "
                    f"item current_version_id {item['current_version_id']}."
                )

            deleted_mvs_count = await db.fetchval(
                """
                SELECT COUNT(*)
                FROM memory_version_sources mvs
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = mvs.source_revision_id
                 AND ksr.workspace_id = mvs.workspace_id
                 AND ksr.user_id = mvs.user_id
                WHERE mvs.item_version_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3
                  AND ksr.deleted_at IS NOT NULL;
                """,
                build["item_version_id"],
                ws_id,
                uid,
            )
            if int(deleted_mvs_count or 0) > 0:
                raise InvalidBuildTransitionError(
                    f"Cannot activate build {bid}: referenced memory_version_sources include a deleted source revision."
                )

            deleted_chunk_src_count = await db.fetchval(
                """
                SELECT COUNT(*)
                FROM knowledge_chunks kc
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = kc.source_revision_id
                 AND ksr.workspace_id = kc.workspace_id
                 AND ksr.user_id = kc.user_id
                WHERE kc.build_id = $1
                  AND kc.workspace_id = $2
                  AND kc.user_id = $3
                  AND ksr.deleted_at IS NOT NULL;
                """,
                bid,
                ws_id,
                uid,
            )
            if int(deleted_chunk_src_count or 0) > 0:
                raise InvalidBuildTransitionError(
                    f"Cannot activate build {bid}: build chunks reference a deleted source revision."
                )

            if (
                build["state"] == "ACTIVE"
                and item["active_knowledge_build_id"] == bid
            ):
                return _row_to_build(build)

            return await self._swap_active_build_pointer(
                db=db,
                target_build_id=bid,
                item_id=item["id"],
                workspace_id=ws_id,
                user_id=uid,
                ts=ts,
            )

    async def rollback_to_build(
        self,
        *,
        target_build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Safely roll back an item's active build pointer to an inactive VALIDATED build."""
        bid = as_uuid(target_build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            target_build = await db.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                bid,
                ws_id,
                uid,
            )
            if target_build is None:
                raise LookupError(f"Target build {bid} not found for tenant.")

            if target_build["state"] != "VALIDATED":
                raise UnsafeBuildRollbackError(
                    f"Rollback target build {bid} must be in VALIDATED state, got {target_build['state']}."
                )

            item = await db.fetchrow(
                """
                SELECT * FROM items
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                target_build["item_id"],
                ws_id,
                uid,
            )
            if item is None:
                raise UnsafeBuildRollbackError(
                    f"Item {target_build['item_id']} not found for rollback."
                )
            if item["deleted_at"] is not None or item["lifecycle_status"] in {
                "DELETED",
                "SUPERSEDED",
            }:
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back deleted or superseded item {item['id']}."
                )
            if item["active_knowledge_build_id"] == bid:
                raise UnsafeBuildRollbackError(
                    f"Target build {bid} is already the active build for item {item['id']}."
                )
            if (
                item["current_version_id"] is None
                or target_build["item_version_id"] != item["current_version_id"]
            ):
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid} for version {target_build['item_version_id']}: "
                    f"item current_version_id is {item['current_version_id']}."
                )

            ver_status = await db.fetchval(
                """
                SELECT status FROM item_versions
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                target_build["item_version_id"],
                ws_id,
                uid,
            )
            if ver_status in {"DELETED", "SUPERSEDED"}:
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: version status is {ver_status}."
                )

            mvs_rows = await db.fetch(
                """
                SELECT mvs.source_revision_id, ksr.deleted_at
                FROM memory_version_sources mvs
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = mvs.source_revision_id
                 AND ksr.workspace_id = mvs.workspace_id
                 AND ksr.user_id = mvs.user_id
                WHERE mvs.item_version_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3;
                """,
                target_build["item_version_id"],
                ws_id,
                uid,
            )
            if any(r["deleted_at"] is not None for r in mvs_rows):
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: current version references a deleted source revision."
                )
            current_source_ids = {r["source_revision_id"] for r in mvs_rows}

            chunk_rows = await db.fetch(
                """
                SELECT DISTINCT kc.source_revision_id, ksr.deleted_at
                FROM knowledge_chunks kc
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = kc.source_revision_id
                 AND ksr.workspace_id = kc.workspace_id
                 AND ksr.user_id = kc.user_id
                WHERE kc.build_id = $1
                  AND kc.workspace_id = $2
                  AND kc.user_id = $3;
                """,
                bid,
                ws_id,
                uid,
            )
            if any(r["deleted_at"] is not None for r in chunk_rows):
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: build chunks reference a deleted source revision."
                )
            chunk_source_ids = {r["source_revision_id"] for r in chunk_rows}

            if chunk_source_ids and chunk_source_ids != current_source_ids:
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: chunk source revisions {chunk_source_ids} "
                    f"do not match current version sources {current_source_ids}."
                )

            return await self._swap_active_build_pointer(
                db=db,
                target_build_id=bid,
                item_id=item["id"],
                workspace_id=ws_id,
                user_id=uid,
                ts=ts,
            )

    async def _swap_active_build_pointer(
        self,
        *,
        db: asyncpg.Connection,
        target_build_id: uuid.UUID,
        item_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        ts: datetime,
    ) -> dict[str, Any]:
        """Demote any prior ACTIVE build for item_id, promote target build, and bump revisions."""
        await db.execute(
            """
            UPDATE knowledge_index_builds
            SET state = 'VALIDATED',
                updated_at = $4
            WHERE item_id = $1
              AND workspace_id = $2
              AND user_id = $3
              AND state = 'ACTIVE'
              AND id <> $5;
            """,
            item_id,
            workspace_id,
            user_id,
            ts,
            target_build_id,
        )

        activated = await db.fetchrow(
            """
            UPDATE knowledge_index_builds
            SET state = 'ACTIVE',
                activated_at = $4,
                updated_at = $4
            WHERE id = $1
              AND workspace_id = $2
              AND user_id = $3
            RETURNING *;
            """,
            target_build_id,
            workspace_id,
            user_id,
            ts,
        )
        assert activated is not None

        await db.execute(
            """
            UPDATE items
            SET active_knowledge_build_id = $2,
                knowledge_revision = knowledge_revision + 1,
                updated_at = $3
            WHERE id = $1;
            """,
            item_id,
            target_build_id,
            ts,
        )

        await db.execute(
            """
            UPDATE workspaces
            SET knowledge_revision = knowledge_revision + 1
            WHERE id = $1;
            """,
            workspace_id,
        )

        return _row_to_build(activated)

    async def get_workspace_knowledge_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> int:
        """Return the current authoritative workspaces.knowledge_revision."""
        ws_id = as_uuid(workspace_id)
        async with borrow_conn(self._pool, conn) as db:
            rev = await db.fetchval(
                """
                SELECT knowledge_revision
                FROM workspaces
                WHERE id = $1;
                """,
                ws_id,
            )
            if rev is None:
                raise LookupError(f"Workspace {ws_id} not found.")
            return int(rev)

    async def atomic_activate_version_and_build(
        self,
        *,
        ingest_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str | None = None,
        expected_review_revision: int,
        expected_knowledge_revision: int,
        expected_prior_version_id: uuid.UUID | str | None = None,
        expected_prior_build_id: uuid.UUID | str | None = None,
        assertion_decisions: Sequence[Mapping[str, Any]] = (),
        superseded_item_ids: Sequence[uuid.UUID | str] = (),
        title: str | None = None,
        summary: str | None = None,
        normalized_content_hash: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Atomically verify revisions, swap active version/build pointers, and publish draft."""
        ing_id = as_uuid(ingest_id)
        bid = as_uuid(build_id)
        iid = as_uuid(item_id)
        ver_id = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        src_rev_id = (
            as_uuid(source_revision_id) if source_revision_id is not None else None
        )
        prior_ver_id = (
            as_uuid(expected_prior_version_id)
            if expected_prior_version_id is not None
            else None
        )
        prior_bid = (
            as_uuid(expected_prior_build_id)
            if expected_prior_build_id is not None
            else None
        )
        superseded_targets = list(
            dict.fromkeys(
                target_id
                for raw_id in superseded_item_ids
                if (target_id := as_uuid(raw_id)) != iid
            )
        )
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            await acquire_workspace_lock(db, ws_id, uid)

            ws_row = await db.fetchrow(
                """
                SELECT id, knowledge_revision
                FROM workspaces
                WHERE id = $1
                FOR UPDATE;
                """,
                ws_id,
            )
            if ws_row is None:
                raise LookupError(f"Workspace {ws_id} not found.")

            draft_row = await db.fetchrow(
                """
                SELECT * FROM ingest_drafts
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                ing_id,
                ws_id,
                uid,
            )
            if draft_row is None:
                raise LookupError(f"Ingest draft {ing_id} not found for tenant.")

            item_row = await db.fetchrow(
                """
                SELECT * FROM items
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                iid,
                ws_id,
                uid,
            )
            if item_row is None:
                raise LookupError(f"Item {iid} not found for tenant.")

            ver_row = await db.fetchrow(
                """
                SELECT * FROM item_versions
                WHERE id = $1 AND item_id = $2 AND workspace_id = $3 AND user_id = $4
                FOR UPDATE;
                """,
                ver_id,
                iid,
                ws_id,
                uid,
            )
            if ver_row is None:
                raise LookupError(
                    f"Item version {ver_id} for item {iid} not found for tenant."
                )

            build_row = await db.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                bid,
                ws_id,
                uid,
            )
            if build_row is None:
                raise LookupError(f"Build {bid} not found for tenant.")

            latest_state = {
                "workspace_id": str(ws_id),
                "knowledge_revision": int(ws_row["knowledge_revision"]),
                "ingest_id": str(ing_id),
                "draft_status": draft_row["status"],
                "review_revision": int(draft_row["review_revision"]),
                "source_revision_id": (
                    str(draft_row["source_revision_id"])
                    if draft_row["source_revision_id"] is not None
                    else None
                ),
                "item_id": str(iid),
                "current_version_id": (
                    str(item_row["current_version_id"])
                    if item_row["current_version_id"] is not None
                    else None
                ),
                "active_knowledge_build_id": (
                    str(item_row["active_knowledge_build_id"])
                    if item_row["active_knowledge_build_id"] is not None
                    else None
                ),
                "build_id": str(bid),
                "build_state": build_row["state"],
            }

            # 1. Verify workspace knowledge_revision
            actual_ws_rev = int(ws_row["knowledge_revision"])
            if actual_ws_rev != int(expected_knowledge_revision):
                raise KnowledgeRevisionConflictError(
                    f"Workspace {ws_id} knowledge_revision mismatch: "
                    f"expected {expected_knowledge_revision}, got {actual_ws_rev}.",
                    field_name="knowledge_revision",
                    expected=int(expected_knowledge_revision),
                    actual=actual_ws_rev,
                    latest_state=latest_state,
                )

            # 2. Verify draft review_revision and active review/indexing status
            actual_review_rev = int(draft_row["review_revision"])
            if actual_review_rev != int(expected_review_revision) or draft_row[
                "status"
            ] not in {"AWAITING_REVIEW", "INDEXING"}:
                raise KnowledgeRevisionConflictError(
                    f"Draft {ing_id} review_revision/status conflict: "
                    f"expected rev={expected_review_revision} in AWAITING_REVIEW/INDEXING, "
                    f"got rev={actual_review_rev} status={draft_row['status']}.",
                    field_name="review_revision",
                    expected=int(expected_review_revision),
                    actual=actual_review_rev,
                    latest_state=latest_state,
                )

            # 3. Verify source_revision_id matches draft and is not soft-deleted
            if src_rev_id is not None:
                draft_src_rev_id = draft_row["source_revision_id"]
                if draft_src_rev_id != src_rev_id:
                    raise KnowledgeRevisionConflictError(
                        f"Draft {ing_id} source_revision_id mismatch: "
                        f"expected {src_rev_id}, got {draft_src_rev_id}.",
                        field_name="source_revision_id",
                        expected=str(src_rev_id),
                        actual=str(draft_src_rev_id)
                        if draft_src_rev_id is not None
                        else None,
                        latest_state=latest_state,
                    )
                rev_row = await db.fetchrow(
                    """
                    SELECT id, deleted_at
                    FROM knowledge_source_revisions
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                    FOR UPDATE;
                    """,
                    src_rev_id,
                    ws_id,
                    uid,
                )
                if rev_row is None or rev_row["deleted_at"] is not None:
                    raise KnowledgeRevisionConflictError(
                        f"Source revision {src_rev_id} is missing or deleted.",
                        field_name="source_revision_id",
                        expected=str(src_rev_id),
                        actual=None if rev_row is None else "deleted",
                        latest_state=latest_state,
                    )

            # 4. Verify item is not deleted/superseded
            if item_row["deleted_at"] is not None or item_row["lifecycle_status"] in {
                "DELETED",
                "SUPERSEDED",
            }:
                raise InvalidBuildTransitionError(
                    f"Cannot activate build {bid} for deleted or superseded item {iid}."
                )

            # 5. Verify expected_prior_version_id
            actual_prior_ver = item_row["current_version_id"]
            if actual_prior_ver != prior_ver_id:
                raise KnowledgeRevisionConflictError(
                    f"Item {iid} current_version_id mismatch: "
                    f"expected {prior_ver_id}, got {actual_prior_ver}.",
                    field_name="prior_version_id",
                    expected=str(prior_ver_id) if prior_ver_id is not None else None,
                    actual=str(actual_prior_ver)
                    if actual_prior_ver is not None
                    else None,
                    latest_state=latest_state,
                )

            # 6. Verify expected_prior_build_id
            actual_prior_bid = item_row["active_knowledge_build_id"]
            if actual_prior_bid != prior_bid:
                raise KnowledgeRevisionConflictError(
                    f"Item {iid} active_knowledge_build_id mismatch: "
                    f"expected {prior_bid}, got {actual_prior_bid}.",
                    field_name="prior_build_id",
                    expected=str(prior_bid) if prior_bid is not None else None,
                    actual=str(actual_prior_bid)
                    if actual_prior_bid is not None
                    else None,
                    latest_state=latest_state,
                )

            # 7. Verify build is VALIDATED, belongs to (iid, ver_id), and references no deleted sources
            if (
                build_row["state"] != "VALIDATED"
                or build_row["item_id"] != iid
                or build_row["item_version_id"] != ver_id
            ):
                raise InvalidBuildTransitionError(
                    f"Build {bid} cannot be activated: state={build_row['state']}, "
                    f"item_id={build_row['item_id']}, item_version_id={build_row['item_version_id']}."
                )

            deleted_mvs_count = await db.fetchval(
                """
                SELECT COUNT(*)
                FROM memory_version_sources mvs
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = mvs.source_revision_id
                 AND ksr.workspace_id = mvs.workspace_id
                 AND ksr.user_id = mvs.user_id
                WHERE mvs.item_version_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3
                  AND ksr.deleted_at IS NOT NULL;
                """,
                ver_id,
                ws_id,
                uid,
            )
            if int(deleted_mvs_count or 0) > 0:
                raise InvalidBuildTransitionError(
                    f"Cannot activate build {bid}: referenced memory_version_sources include a deleted source revision."
                )

            deleted_chunk_src_count = await db.fetchval(
                """
                SELECT COUNT(*)
                FROM knowledge_chunks kc
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = kc.source_revision_id
                 AND ksr.workspace_id = kc.workspace_id
                 AND ksr.user_id = kc.user_id
                WHERE kc.build_id = $1
                  AND kc.workspace_id = $2
                  AND kc.user_id = $3
                  AND ksr.deleted_at IS NOT NULL;
                """,
                bid,
                ws_id,
                uid,
            )
            if int(deleted_chunk_src_count or 0) > 0:
                raise InvalidBuildTransitionError(
                    f"Cannot activate build {bid}: build chunks reference a deleted source revision."
                )

            # All checks passed — perform atomic state mutations
            if prior_ver_id is not None and prior_ver_id != ver_id:
                await db.execute(
                    """
                    UPDATE item_versions
                    SET status = 'SUPERSEDED'
                    WHERE id = $1
                      AND item_id = $2
                      AND workspace_id = $3
                      AND user_id = $4;
                    """,
                    prior_ver_id,
                    iid,
                    ws_id,
                    uid,
                )

            updated_version = await db.fetchrow(
                """
                UPDATE item_versions
                SET status = 'INDEXED',
                    approved_at = COALESCE(approved_at, $5),
                    indexed_at = $5
                WHERE id = $1
                  AND item_id = $2
                  AND workspace_id = $3
                  AND user_id = $4
                RETURNING *;
                """,
                ver_id,
                iid,
                ws_id,
                uid,
                ts,
            )
            assert updated_version is not None

            await db.execute(
                """
                UPDATE knowledge_index_builds
                SET state = 'VALIDATED',
                    updated_at = $4
                WHERE item_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND state = 'ACTIVE'
                  AND id <> $5;
                """,
                iid,
                ws_id,
                uid,
                ts,
                bid,
            )

            activated_build = await db.fetchrow(
                """
                UPDATE knowledge_index_builds
                SET state = 'ACTIVE',
                    activated_at = $4,
                    updated_at = $4
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                RETURNING *;
                """,
                bid,
                ws_id,
                uid,
                ts,
            )
            assert activated_build is not None

            updated_item = await db.fetchrow(
                """
                UPDATE items
                SET current_version_id = $2,
                    active_knowledge_build_id = $3,
                    lifecycle_status = 'INDEXED',
                    status = 'ready',
                    title = COALESCE($4, title),
                    summary = COALESCE($5, summary),
                    normalized_content_hash = COALESCE($6, normalized_content_hash),
                    knowledge_revision = knowledge_revision + 1,
                    updated_at = $7
                WHERE id = $1
                  AND workspace_id = $8
                  AND user_id = $9
                RETURNING *;
                """,
                iid,
                ver_id,
                bid,
                title,
                summary,
                normalized_content_hash,
                ts,
                ws_id,
                uid,
            )
            assert updated_item is not None

            new_ws_rev = await db.fetchval(
                """
                UPDATE workspaces
                SET knowledge_revision = knowledge_revision + 1
                WHERE id = $1
                RETURNING knowledge_revision;
                """,
                ws_id,
            )
            assert new_ws_rev is not None
            new_ws_rev_int = int(new_ws_rev)

            if assertion_decisions:
                await self._assertions.record_memory_version_assertions(
                    item_version_id=ver_id,
                    workspace_id=ws_id,
                    user_id=uid,
                    assertions=assertion_decisions,
                    now=ts,
                    conn=db,
                )

            superseded_ids_actual: list[uuid.UUID] = []
            if superseded_targets:
                superseded_rows = await db.fetch(
                    """
                    UPDATE items
                    SET lifecycle_status = 'SUPERSEDED',
                        knowledge_revision = knowledge_revision + 1,
                        updated_at = $4
                    WHERE id = ANY($1::uuid[])
                      AND workspace_id = $2
                      AND user_id = $3
                      AND deleted_at IS NULL
                      AND lifecycle_status <> 'DELETED'
                    RETURNING id;
                    """,
                    superseded_targets,
                    ws_id,
                    uid,
                    ts,
                )
                superseded_ids_actual = [row["id"] for row in superseded_rows]

            await db.execute(
                """
                UPDATE ingest_drafts
                SET status = 'INDEXED',
                    item_id = $4,
                    item_version_id = $5,
                    analyzed_knowledge_revision = $6,
                    updated_at = $7
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3;
                """,
                ing_id,
                ws_id,
                uid,
                iid,
                ver_id,
                new_ws_rev_int,
                ts,
            )

            return {
                "item": dict(updated_item),
                "version": _row_to_version(updated_version),
                "build": _row_to_build(activated_build),
                "previous_version_id": prior_ver_id,
                "previous_build_id": prior_bid,
                "superseded_item_ids": superseded_ids_actual,
                "knowledge_revision": new_ws_rev_int,
            }

    async def rollback_build_safely(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        target_build_id: uuid.UUID | str,
        expected_manifest_fingerprint: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Verify manifest, deletion tombstones, and revision/correction safety before rolling back."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        bid = as_uuid(target_build_id)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            target_build = await db.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                FOR UPDATE;
                """,
                bid,
                ws_id,
                uid,
            )
            if target_build is None:
                raise LookupError(f"Target build {bid} not found for tenant.")

            if (
                expected_manifest_fingerprint is not None
                and str(target_build["manifest_fingerprint"])
                != expected_manifest_fingerprint
            ):
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: manifest_fingerprint mismatch "
                    f"({target_build['manifest_fingerprint']!r} != {expected_manifest_fingerprint!r})."
                )

            target_rev_ids: set[uuid.UUID] = set()
            chunk_rev_rows = await db.fetch(
                """
                SELECT DISTINCT kc.source_revision_id
                FROM knowledge_chunks kc
                WHERE kc.build_id = $1
                  AND kc.workspace_id = $2
                  AND kc.user_id = $3;
                """,
                bid,
                ws_id,
                uid,
            )
            for row in chunk_rev_rows:
                target_rev_ids.add(as_uuid(row["source_revision_id"]))

            manifest_json = decode_jsonb(target_build.get("manifest_json"), default={})
            if isinstance(manifest_json, Mapping):
                raw_manifest_rev = manifest_json.get("source_revision_id")
                if raw_manifest_rev is not None:
                    try:
                        target_rev_ids.add(as_uuid(raw_manifest_rev))
                    except (TypeError, ValueError):
                        pass

            if target_rev_ids:
                target_rev_rows = await db.fetch(
                    """
                    SELECT id, deleted_at
                    FROM knowledge_source_revisions
                    WHERE workspace_id = $1
                      AND user_id = $2
                      AND id = ANY($3::uuid[]);
                    """,
                    ws_id,
                    uid,
                    list(target_rev_ids),
                )
                found_rev_ids = {as_uuid(r["id"]) for r in target_rev_rows}
                missing_rev_ids = target_rev_ids - found_rev_ids
                if missing_rev_ids:
                    raise UnsafeBuildRollbackError(
                        f"Cannot roll back to build {bid}: missing referenced source revisions {sorted(str(x) for x in missing_rev_ids)}."
                    )
                if any(r["deleted_at"] is not None for r in target_rev_rows):
                    raise UnsafeBuildRollbackError(
                        f"Cannot roll back to build {bid}: references a deleted source revision."
                    )

                descendant_rows = await db.fetch(
                    """
                    WITH RECURSIVE succ AS (
                        SELECT id, source_kind, provenance_quality, deleted_at, ARRAY[id] AS visited
                        FROM knowledge_source_revisions
                        WHERE workspace_id = $1
                          AND user_id = $2
                          AND predecessor_revision_id = ANY($3::uuid[])
                        UNION ALL
                        SELECT ksr.id, ksr.source_kind, ksr.provenance_quality, ksr.deleted_at, s.visited || ksr.id
                        FROM succ s
                        JOIN knowledge_source_revisions ksr
                          ON ksr.predecessor_revision_id = s.id
                         AND ksr.workspace_id = $1
                         AND ksr.user_id = $2
                        WHERE NOT (ksr.id = ANY(s.visited))
                          AND cardinality(s.visited) < 100
                    )
                    SELECT id, source_kind, provenance_quality, deleted_at
                    FROM succ;
                    """,
                    ws_id,
                    uid,
                    list(target_rev_ids),
                )
                newer_non_deleted = [
                    r
                    for r in descendant_rows
                    if r["deleted_at"] is None
                    and as_uuid(r["id"]) not in target_rev_ids
                ]
                if newer_non_deleted:
                    raise UnsafeBuildRollbackError(
                        f"Cannot roll back to build {bid}: target references a pre-correction or superseded source revision."
                    )

            item_rev_rows = await db.fetch(
                """
                WITH RECURSIVE item_revs AS (
                    SELECT mvs.source_revision_id AS rev_id
                    FROM memory_version_sources mvs
                    JOIN item_versions iv
                      ON iv.id = mvs.item_version_id
                     AND iv.workspace_id = mvs.workspace_id
                     AND iv.user_id = mvs.user_id
                    WHERE iv.item_id = $1
                      AND iv.workspace_id = $2
                      AND iv.user_id = $3
                    UNION
                    SELECT kc.source_revision_id AS rev_id
                    FROM knowledge_chunks kc
                    JOIN knowledge_index_builds kb
                      ON kb.id = kc.build_id
                     AND kb.workspace_id = kc.workspace_id
                     AND kb.user_id = kc.user_id
                    WHERE kb.item_id = $1
                      AND kb.workspace_id = $2
                      AND kb.user_id = $3
                    UNION
                    SELECT d.source_revision_id AS rev_id
                    FROM ingest_drafts d
                    WHERE d.item_id = $1
                      AND d.workspace_id = $2
                      AND d.user_id = $3
                      AND d.source_revision_id IS NOT NULL
                ),
                rev_chain AS (
                    SELECT
                        ksr.id AS root_id,
                        ksr.id AS cur_id,
                        ksr.predecessor_revision_id,
                        1 AS depth,
                        ARRAY[ksr.id] AS visited
                    FROM item_revs ir
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = ir.rev_id
                     AND ksr.workspace_id = $2
                     AND ksr.user_id = $3
                    WHERE ksr.deleted_at IS NULL
                    UNION ALL
                    SELECT
                        rc.root_id,
                        prev.id,
                        prev.predecessor_revision_id,
                        rc.depth + 1,
                        rc.visited || prev.id
                    FROM rev_chain rc
                    JOIN knowledge_source_revisions prev
                      ON prev.id = rc.predecessor_revision_id
                     AND prev.workspace_id = $2
                     AND prev.user_id = $3
                    WHERE rc.predecessor_revision_id IS NOT NULL
                      AND NOT (prev.id = ANY(rc.visited))
                      AND rc.depth < 100
                ),
                rev_numbers AS (
                    SELECT root_id AS id, MAX(depth)::int AS revision_number
                    FROM rev_chain
                    GROUP BY root_id
                )
                SELECT
                    ksr.id,
                    ksr.source_kind,
                    ksr.provenance_quality,
                    rn.revision_number
                FROM rev_numbers rn
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = rn.id
                 AND ksr.workspace_id = $2
                 AND ksr.user_id = $3;
                """,
                target_build["item_id"],
                ws_id,
                uid,
            )

            target_max_rev_num = max(
                (
                    int(r["revision_number"])
                    for r in item_rev_rows
                    if as_uuid(r["id"]) in target_rev_ids
                ),
                default=1,
            )
            for r in item_rev_rows:
                rid = as_uuid(r["id"])
                if rid in target_rev_ids:
                    continue
                if (
                    r["source_kind"] == "correction"
                    or r["provenance_quality"] == "user_correction"
                ):
                    raise UnsafeBuildRollbackError(
                        f"Cannot roll back to build {bid}: newer user correction revision {rid} exists."
                    )
                if target_rev_ids and int(r["revision_number"]) > target_max_rev_num:
                    raise UnsafeBuildRollbackError(
                        f"Cannot roll back to build {bid}: source revision {rid} has higher revision_number "
                        f"({r['revision_number']} > {target_max_rev_num})."
                    )

            return await self.rollback_to_build(
                target_build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                now=now,
                conn=db,
            )
