"""Index builds, chunk/identifier staging, build state transitions, and orphan listing."""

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
    in_tx,
    utc_now,
)
from wikime_db.repositories._evidence.errors import (
    BUILD_STATE_TRANSITIONS,
    InvalidBuildTransitionError,
)
from wikime_db.repositories._evidence.sql import _row_to_build, _row_to_chunk


class IndexBuildsRepository:
    """Index builds, chunk/identifier staging, build state transitions, and orphan listing."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def create_index_build(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest_fingerprint: str,
        manifest_json: Mapping[str, Any] | None = None,
        expected_summary_count: int = 0,
        expected_chunk_count: int = 0,
        expected_identifier_count: int = 0,
        embedding_fingerprint: str | None = None,
        generation_label: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Create a new knowledge_index_builds record starting in PENDING state."""
        iid = as_uuid(item_id)
        ver_id = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            ver_row = await db.fetchrow(
                """
                SELECT iv.id
                FROM item_versions iv
                JOIN items i ON i.id = iv.item_id
                WHERE iv.id = $1
                  AND iv.item_id = $2
                  AND iv.workspace_id = $3
                  AND iv.user_id = $4
                  AND i.workspace_id = $3
                  AND i.user_id = $4;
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

            row = await db.fetchrow(
                """
                INSERT INTO knowledge_index_builds (
                    item_id, item_version_id, workspace_id, user_id,
                    manifest_fingerprint, manifest_json,
                    expected_summary_count, expected_chunk_count,
                    expected_identifier_count, state,
                    created_at, updated_at,
                    embedding_fingerprint, generation_label
                )
                VALUES (
                    $1, $2, $3, $4,
                    $5, $6::jsonb,
                    $7, $8,
                    $9, 'PENDING',
                    $10, $10,
                    $11, $12
                )
                RETURNING *;
                """,
                iid,
                ver_id,
                ws_id,
                uid,
                manifest_fingerprint,
                encode_jsonb(
                    dict(manifest_json) if manifest_json is not None else {},
                    default={},
                ),
                max(0, int(expected_summary_count)),
                max(0, int(expected_chunk_count)),
                max(0, int(expected_identifier_count)),
                ts,
                embedding_fingerprint,
                generation_label,
            )
            assert row is not None
            return _row_to_build(row)

    async def list_active_build_embedding_fingerprints(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Group the ACTIVE builds queryable by (workspace_id, user_id) by embedding fingerprint.

        Only builds currently pointed to by a live, INDEXED item are considered, so a
        deleted item or an inactive/failed generation cannot influence the guard.
        A row with ``embedding_fingerprint`` None marks a build with no recorded fingerprint.
        """
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT b.embedding_fingerprint,
                       COUNT(*)::int AS build_count,
                       MIN(b.id::text) AS sample_build_id,
                       MIN(b.manifest_json::text) AS sample_manifest_json
                FROM items i
                JOIN knowledge_index_builds b
                  ON b.id = i.active_knowledge_build_id
                 AND b.workspace_id = i.workspace_id
                 AND b.user_id = i.user_id
                WHERE i.workspace_id = $1
                  AND i.user_id = $2
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND b.state = 'ACTIVE'
                GROUP BY b.embedding_fingerprint
                ORDER BY b.embedding_fingerprint NULLS FIRST;
                """,
                ws_id,
                uid,
            )
            out: list[dict[str, Any]] = []
            for r in rows:
                manifest = decode_jsonb(r["sample_manifest_json"], default={})
                embedding = manifest.get("embedding") if isinstance(manifest, Mapping) else None
                out.append(
                    {
                        "embedding_fingerprint": r["embedding_fingerprint"],
                        "build_count": int(r["build_count"]),
                        "sample_build_id": r["sample_build_id"],
                        "manifest_embedding": dict(embedding)
                        if isinstance(embedding, Mapping)
                        else None,
                    }
                )
            return out

    async def find_index_build_by_manifest(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest_fingerprint: str,
        states: Sequence[str] = ("PENDING", "BUILDING", "VALIDATED", "ACTIVE"),
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Return the newest tenant-scoped build for a version + manifest fingerprint."""
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT *
                FROM knowledge_index_builds
                WHERE item_id = $1
                  AND item_version_id = $2
                  AND workspace_id = $3
                  AND user_id = $4
                  AND manifest_fingerprint = $5
                  AND state = ANY($6::text[])
                ORDER BY created_at DESC
                LIMIT 1;
                """,
                as_uuid(item_id),
                as_uuid(item_version_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
                manifest_fingerprint,
                list(states),
            )
            return _row_to_build(row) if row is not None else None

    async def get_active_index_build(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Return the ACTIVE build an item currently points to (tenant-scoped)."""
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT b.*
                FROM items i
                JOIN knowledge_index_builds b
                  ON b.id = i.active_knowledge_build_id
                 AND b.workspace_id = i.workspace_id
                 AND b.user_id = i.user_id
                WHERE i.id = $1
                  AND i.workspace_id = $2
                  AND i.user_id = $3
                  AND i.deleted_at IS NULL
                  AND b.state = 'ACTIVE';
                """,
                as_uuid(item_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
            )
            return _row_to_build(row) if row is not None else None

    async def list_build_chunks(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return every chunk row of a build ordered by chunk_index (tenant-scoped)."""
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT *
                FROM knowledge_chunks
                WHERE build_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                ORDER BY chunk_index ASC, id ASC;
                """,
                as_uuid(build_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
            )
            return [_row_to_chunk(r) for r in rows]

    async def list_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return every identifier row of a build (tenant-scoped)."""
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT *
                FROM knowledge_chunk_identifiers
                WHERE build_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                ORDER BY char_start ASC, id ASC;
                """,
                as_uuid(build_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
            )
            return [dict(r) for r in rows]

    async def get_item_version_summary(
        self,
        *,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> str:
        """Return the stored summary text of an item version (empty string if none)."""
        async with borrow_conn(self._pool, conn) as db:
            value = await db.fetchval(
                """
                SELECT summary FROM item_versions
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                as_uuid(item_version_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
            )
            return str(value or "")

    async def merge_build_manifest_section(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        section: str,
        patch: Mapping[str, Any],
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Shallow-merge ``patch`` into ``manifest_json[section]`` of a PENDING/BUILDING build."""
        bid = as_uuid(build_id)
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE knowledge_index_builds
                SET manifest_json = jsonb_set(
                        manifest_json,
                        ARRAY[$4::text],
                        COALESCE(manifest_json -> $4::text, '{}'::jsonb) || $5::jsonb,
                        true
                    ),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND state IN ('PENDING', 'BUILDING')
                RETURNING *;
                """,
                bid,
                as_uuid(workspace_id),
                as_uuid(user_id),
                section,
                encode_jsonb(dict(patch), default={}),
            )
            if row is None:
                raise InvalidBuildTransitionError(
                    f"Build {bid} is not PENDING/BUILDING; manifest section is immutable."
                )
            return _row_to_build(row)

    async def get_index_build(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch a single index build scoped to (workspace_id, user_id)."""
        bid = as_uuid(build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                bid,
                ws_id,
                uid,
            )
            return _row_to_build(row) if row is not None else None

    async def transition_build_state(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        to_state: str,
        failure_code: str | None = None,
        failure_message: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Transition a build along BUILD_STATE_TRANSITIONS strictly within tenant scope."""
        bid = as_uuid(build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        if to_state not in BUILD_STATE_TRANSITIONS:
            raise InvalidBuildTransitionError(f"Unknown target build state: {to_state}.")

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            current = await db.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                bid,
                ws_id,
                uid,
            )
            if current is None:
                raise LookupError(f"Build {bid} not found for tenant.")

            from_state = current["state"]
            allowed = BUILD_STATE_TRANSITIONS.get(from_state, frozenset())
            if to_state not in allowed:
                raise InvalidBuildTransitionError(
                    f"Cannot transition build {bid} from {from_state} to {to_state}."
                )

            row = await db.fetchrow(
                """
                UPDATE knowledge_index_builds
                SET state = $4,
                    validated_at = CASE
                        WHEN $4 = 'VALIDATED' THEN COALESCE(validated_at, $5)
                        ELSE validated_at
                    END,
                    activated_at = CASE
                        WHEN $4 = 'ACTIVE' THEN $5
                        ELSE activated_at
                    END,
                    failed_at = CASE
                        WHEN $4 = 'FAILED' THEN $5
                        ELSE failed_at
                    END,
                    failure_code = CASE
                        WHEN $4 = 'FAILED' THEN $6
                        ELSE failure_code
                    END,
                    failure_message = CASE
                        WHEN $4 = 'FAILED' THEN $7
                        ELSE failure_message
                    END,
                    updated_at = $5
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                RETURNING *;
                """,
                bid,
                ws_id,
                uid,
                to_state,
                ts,
                failure_code,
                failure_message,
            )
            assert row is not None
            return _row_to_build(row)

    async def insert_build_chunks(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunks: Sequence[Mapping[str, Any]],
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Insert build-scoped knowledge_chunks for a PENDING or BUILDING build."""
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
            if build["state"] not in {"PENDING", "BUILDING"}:
                raise InvalidBuildTransitionError(
                    f"Cannot insert chunks into build {bid} in state {build['state']}."
                )

            inserted: list[dict[str, Any]] = []
            for idx, chunk in enumerate(chunks):
                rev_id = as_uuid(chunk["source_revision_id"])
                rev_ok = await db.fetchval(
                    """
                    SELECT id FROM knowledge_source_revisions
                    WHERE id = $1
                      AND workspace_id = $2
                      AND user_id = $3
                      AND deleted_at IS NULL;
                    """,
                    rev_id,
                    ws_id,
                    uid,
                )
                if rev_ok is None:
                    raise LookupError(
                        f"Active source revision {rev_id} not found for tenant."
                    )

                exact_text = chunk["exact_text"]
                contextual_prefix = chunk.get("contextual_prefix", "")
                retrieval_text = chunk.get("retrieval_text")
                if retrieval_text is None:
                    retrieval_text = (
                        f"{contextual_prefix}\n{exact_text}"
                        if contextual_prefix
                        else exact_text
                    )
                parent_block_id = chunk.get("parent_block_id")
                qdrant_point_id = chunk.get("qdrant_point_id")

                row = await db.fetchrow(
                    """
                    INSERT INTO knowledge_chunks (
                        build_id, item_id, item_version_id, source_revision_id,
                        workspace_id, user_id, parent_block_id,
                        section_heading_path, chunk_index,
                        exact_text, contextual_prefix, retrieval_text,
                        exact_token_count, retrieval_token_count,
                        source_spans, qdrant_point_id, created_at
                    )
                    VALUES (
                        $1, $2, $3, $4,
                        $5, $6, $7,
                        $8::jsonb, $9,
                        $10, $11, $12,
                        $13, $14,
                        $15::jsonb, $16, $17
                    )
                    RETURNING *;
                    """,
                    bid,
                    build["item_id"],
                    build["item_version_id"],
                    rev_id,
                    ws_id,
                    uid,
                    as_uuid(parent_block_id) if parent_block_id is not None else None,
                    encode_jsonb(
                        list(chunk.get("section_heading_path", [])), default=[]
                    ),
                    int(chunk.get("chunk_index", idx)),
                    exact_text,
                    contextual_prefix,
                    retrieval_text,
                    max(0, int(chunk.get("exact_token_count", 0))),
                    max(0, int(chunk.get("retrieval_token_count", 0))),
                    encode_jsonb(list(chunk.get("source_spans", [])), default=[]),
                    as_uuid(qdrant_point_id) if qdrant_point_id is not None else None,
                    ts,
                )
                assert row is not None
                inserted.append(_row_to_chunk(row))
            return inserted

    async def insert_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        identifiers: Sequence[Mapping[str, Any]],
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Insert exact and case-folded identifiers for chunks of a PENDING/BUILDING build."""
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
            if build["state"] not in {"PENDING", "BUILDING"}:
                raise InvalidBuildTransitionError(
                    f"Cannot insert identifiers into build {bid} in state {build['state']}."
                )

            inserted: list[dict[str, Any]] = []
            for entry in identifiers:
                chunk_id = as_uuid(entry["chunk_id"])
                rev_id_raw = entry.get("source_revision_id")
                if rev_id_raw is None:
                    rev_id = await db.fetchval(
                        """
                        SELECT source_revision_id
                        FROM knowledge_chunks
                        WHERE id = $1 AND build_id = $2 AND workspace_id = $3 AND user_id = $4;
                        """,
                        chunk_id,
                        bid,
                        ws_id,
                        uid,
                    )
                    if rev_id is None:
                        raise LookupError(
                            f"Chunk {chunk_id} not found in build {bid} for tenant."
                        )
                else:
                    rev_id = as_uuid(rev_id_raw)

                exact_identifier = str(entry["exact_identifier"])
                folded_identifier = str(
                    entry.get("folded_identifier") or exact_identifier.casefold()
                )
                char_start = int(entry["char_start"])
                char_end = int(entry["char_end"])
                if char_start < 0 or char_start >= char_end:
                    raise ValueError(
                        f"Invalid identifier span [{char_start}, {char_end})."
                    )

                row = await db.fetchrow(
                    """
                    INSERT INTO knowledge_chunk_identifiers (
                        build_id, chunk_id, source_revision_id,
                        workspace_id, user_id,
                        exact_identifier, folded_identifier,
                        char_start, char_end, created_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                    RETURNING *;
                    """,
                    bid,
                    chunk_id,
                    rev_id,
                    ws_id,
                    uid,
                    exact_identifier,
                    folded_identifier,
                    char_start,
                    char_end,
                    ts,
                )
                assert row is not None
                inserted.append(dict(row))
            return inserted

    async def list_active_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List chunks belonging strictly to active builds of non-deleted items and sources."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id) if item_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT
                    kc.*,
                    i.title AS item_title,
                    i.current_version_id,
                    i.active_knowledge_build_id,
                    b.state AS build_state,
                    b.manifest_fingerprint
                FROM knowledge_chunks kc
                JOIN knowledge_index_builds b
                  ON b.id = kc.build_id
                 AND b.workspace_id = kc.workspace_id
                 AND b.user_id = kc.user_id
                JOIN items i
                  ON i.id = kc.item_id
                 AND i.workspace_id = kc.workspace_id
                 AND i.user_id = kc.user_id
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = kc.source_revision_id
                 AND ksr.workspace_id = kc.workspace_id
                 AND ksr.user_id = kc.user_id
                WHERE kc.workspace_id = $1
                  AND kc.user_id = $2
                  AND b.state = 'ACTIVE'
                  AND i.active_knowledge_build_id = b.id
                  AND i.deleted_at IS NULL
                  AND ksr.deleted_at IS NULL
                  AND ($3::uuid IS NULL OR kc.item_id = $3::uuid)
                ORDER BY kc.item_id ASC, kc.chunk_index ASC;
                """,
                ws_id,
                uid,
                iid,
            )
            return [_row_to_chunk(r) for r in rows]

    async def list_orphaned_or_superseded_builds(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        stale_before: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """List orphaned inactive builds, superseded builds, and active items for reconciliation."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            superseded_rows = await db.fetch(
                """
                SELECT b.*,
                       i.lifecycle_status AS item_lifecycle_status,
                       i.deleted_at AS item_deleted_at,
                       i.current_version_id AS item_current_version_id,
                       i.active_knowledge_build_id AS item_active_knowledge_build_id,
                       iv.status AS item_version_status
                FROM knowledge_index_builds b
                JOIN items i
                  ON i.id = b.item_id
                 AND i.workspace_id = b.workspace_id
                 AND i.user_id = b.user_id
                JOIN item_versions iv
                  ON iv.id = b.item_version_id
                 AND iv.workspace_id = b.workspace_id
                 AND iv.user_id = b.user_id
                WHERE b.workspace_id = $1
                  AND b.user_id = $2
                  AND (
                      i.deleted_at IS NOT NULL
                      OR i.lifecycle_status IN ('SUPERSEDED', 'DELETED', 'DISCARDED')
                      OR iv.status IN ('SUPERSEDED', 'DELETED', 'DISCARDED')
                      OR (
                          i.current_version_id IS NOT NULL
                          AND b.item_version_id <> i.current_version_id
                          AND b.id IS DISTINCT FROM i.active_knowledge_build_id
                          AND iv.status <> 'INDEXING'
                      )
                  )
                ORDER BY b.created_at ASC, b.id ASC;
                """,
                ws_id,
                uid,
            )

            orphaned_rows = await db.fetch(
                """
                SELECT b.*,
                       i.lifecycle_status AS item_lifecycle_status,
                       i.current_version_id AS item_current_version_id,
                       i.active_knowledge_build_id AS item_active_knowledge_build_id,
                       iv.status AS item_version_status
                FROM knowledge_index_builds b
                JOIN items i
                  ON i.id = b.item_id
                 AND i.workspace_id = b.workspace_id
                 AND i.user_id = b.user_id
                JOIN item_versions iv
                  ON iv.id = b.item_version_id
                 AND iv.workspace_id = b.workspace_id
                 AND iv.user_id = b.user_id
                WHERE b.workspace_id = $1
                  AND b.user_id = $2
                  AND b.state IN ('PENDING', 'BUILDING', 'VALIDATED', 'FAILED')
                  AND b.id IS DISTINCT FROM i.active_knowledge_build_id
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status NOT IN ('SUPERSEDED', 'DELETED', 'DISCARDED')
                  AND iv.status NOT IN ('SUPERSEDED', 'DELETED', 'DISCARDED')
                  AND (
                      i.current_version_id IS NULL
                      OR b.item_version_id = i.current_version_id
                      OR iv.status = 'INDEXING'
                  )
                  AND ($3::timestamptz IS NULL OR b.updated_at <= $3)
                ORDER BY b.created_at ASC, b.id ASC;
                """,
                ws_id,
                uid,
                stale_before,
            )

            active_rows = await db.fetch(
                """
                SELECT i.id AS item_id,
                       i.current_version_id,
                       i.active_knowledge_build_id,
                       i.lifecycle_status,
                       i.knowledge_revision,
                       b.state AS build_state,
                       b.manifest_fingerprint
                FROM items i
                LEFT JOIN knowledge_index_builds b
                  ON b.id = i.active_knowledge_build_id
                 AND b.workspace_id = i.workspace_id
                 AND b.user_id = i.user_id
                WHERE i.workspace_id = $1
                  AND i.user_id = $2
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status NOT IN ('DELETED', 'SUPERSEDED', 'DISCARDED')
                  AND i.active_knowledge_build_id IS NOT NULL
                ORDER BY i.updated_at DESC, i.id ASC;
                """,
                ws_id,
                uid,
            )

            return {
                "orphaned_inactive": [_row_to_build(r) for r in orphaned_rows],
                "superseded_builds": [_row_to_build(r) for r in superseded_rows],
                "active_items": [dict(r) for r in active_rows],
            }

    async def mark_build_failed(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        failure_code: str,
        failure_message: str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Idempotently transition PENDING/BUILDING/VALIDATED build to FAILED."""
        bid = as_uuid(build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
            current = await db.fetchrow(
                """
                SELECT * FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                bid,
                ws_id,
                uid,
            )
            if current is None:
                raise LookupError(f"Build {bid} not found for tenant.")

            if current["state"] == "FAILED":
                return _row_to_build(current)

            if current["state"] not in {"PENDING", "BUILDING", "VALIDATED"}:
                raise InvalidBuildTransitionError(
                    f"Cannot mark build {bid} in state {current['state']} as FAILED."
                )

            row = await db.fetchrow(
                """
                UPDATE knowledge_index_builds
                SET state = 'FAILED',
                    failed_at = $4,
                    failure_code = $5,
                    failure_message = $6,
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
                failure_code,
                failure_message,
            )
            assert row is not None
            return _row_to_build(row)
