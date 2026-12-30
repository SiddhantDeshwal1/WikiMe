"""Repository for items, item_versions, memory_chunks, FTS, and authoritative verification."""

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


def _row_to_item(row: asyncpg.Record) -> dict[str, Any]:
    return dict(row)


def _row_to_version(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    for field_name, fallback in (
        ("topics", []),
        ("entities", []),
        ("claims", []),
        ("model_metadata", {}),
    ):
        data[field_name] = decode_jsonb(data.get(field_name), default=fallback)
    return data


class MemoryRepository:
    """Authoritative PostgreSQL storage and hybrid-FTS queries for indexed memories."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def publish_item_version(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        org_id: uuid.UUID | str | None = None,
        title: str,
        summary: str,
        extracted_text: str,
        source_kind: str = "file",
        normalized_content_hash: str | None = None,
        topics: Sequence[str] = (),
        entities: Sequence[str] = (),
        claims: Sequence[Any] = (),
        model_metadata: Mapping[str, Any] | None = None,
        chunks: Sequence[Mapping[str, Any]] = (),
        target_item_id: uuid.UUID | str | None = None,
        created_from_version_id: uuid.UUID | str | None = None,
        canonical_url: str | None = None,
        publish_immediately: bool = True,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Create a version; optionally keep it staged until index parity passes."""
        ts = utc_now(now)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        oid = as_uuid(org_id) if org_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            if target_item_id is None:
                item_row = await db.fetchrow(
                    """
                    INSERT INTO items (
                        user_id, org_id, workspace_id, canonical_url,
                        title, status, summary, source_kind,
                        lifecycle_status, normalized_content_hash,
                        created_at, updated_at
                    )
                    VALUES (
                        $1, $2, $3, $4,
                        $5, CASE WHEN $10 THEN 'indexed' ELSE 'pending' END, $6, $7,
                        CASE WHEN $10 THEN 'INDEXED' ELSE 'INDEXING' END, $8,
                        $9, $9
                    )
                    RETURNING *;
                    """,
                    uid,
                    oid,
                    ws_id,
                    canonical_url,
                    title,
                    summary,
                    source_kind,
                    normalized_content_hash,
                    ts,
                    publish_immediately,
                )
                assert item_row is not None
                item_id = item_row["id"]
                version_number = 1
                prev_version_id = (
                    as_uuid(created_from_version_id)
                    if created_from_version_id is not None
                    else None
                )
            else:
                item_id = as_uuid(target_item_id)
                existing_item = await db.fetchrow(
                    """
                    SELECT id, current_version_id
                    FROM items
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                    FOR UPDATE;
                    """,
                    item_id,
                    ws_id,
                    uid,
                )
                if existing_item is None:
                    raise LookupError(f"Target item {item_id} not found.")

                prev_version_id = (
                    as_uuid(created_from_version_id)
                    if created_from_version_id is not None
                    else existing_item["current_version_id"]
                )
                max_ver = await db.fetchval(
                    "SELECT COALESCE(MAX(version_number), 0) FROM item_versions WHERE item_id = $1;",
                    item_id,
                )
                version_number = int(max_ver) + 1

                if prev_version_id is not None and publish_immediately:
                    await db.execute(
                        """
                        UPDATE item_versions
                        SET status = 'SUPERSEDED'
                        WHERE id = $1 AND status = 'INDEXED';
                        """,
                        prev_version_id,
                    )

            version_row = await db.fetchrow(
                """
                INSERT INTO item_versions (
                    item_id, workspace_id, user_id, version_number,
                    title, summary, topics, entities, claims,
                    extracted_text, normalized_content_hash, model_metadata,
                    status, created_from_version_id, created_at, approved_at, indexed_at
                )
                VALUES (
                    $1, $2, $3, $4,
                    $5, $6, $7::jsonb, $8::jsonb, $9::jsonb,
                    $10, $11, $12::jsonb,
                    CASE WHEN $15 THEN 'INDEXED' ELSE 'INDEXING' END,
                    $13, $14, $14,
                    CASE WHEN $15::boolean THEN $14::timestamptz ELSE NULL::timestamptz END
                )
                RETURNING *;
                """,
                item_id,
                ws_id,
                uid,
                version_number,
                title,
                summary,
                encode_jsonb(list(topics), default=[]),
                encode_jsonb(list(entities), default=[]),
                encode_jsonb(list(claims), default=[]),
                extracted_text,
                normalized_content_hash,
                encode_jsonb(
                    dict(model_metadata) if model_metadata is not None else {},
                    default={},
                ),
                prev_version_id,
                ts,
                publish_immediately,
            )
            assert version_row is not None
            version_id = version_row["id"]

            if publish_immediately:
                await db.execute(
                    """
                    UPDATE items
                    SET title = $2,
                        summary = $3,
                        status = 'indexed',
                        source_kind = COALESCE($4, source_kind),
                        lifecycle_status = 'INDEXED',
                        current_version_id = $5,
                        normalized_content_hash = COALESCE($6, normalized_content_hash),
                        deleted_at = NULL,
                        updated_at = $7
                    WHERE id = $1;
                    """,
                    item_id,
                    title,
                    summary,
                    source_kind,
                    version_id,
                    normalized_content_hash,
                    ts,
                )

            inserted_chunks: list[dict[str, Any]] = []
            for idx, chunk in enumerate(chunks):
                chunk_index = int(chunk.get("chunk_index", idx))
                upload_source_id = chunk.get("upload_source_id")
                qdrant_point_id = chunk.get("qdrant_point_id")
                chunk_row = await db.fetchrow(
                    """
                    INSERT INTO memory_chunks (
                        item_id, item_version_id, workspace_id, user_id,
                        upload_source_id, source_filename, chunk_index,
                        page_number, section_heading, paragraph_start,
                        paragraph_end, char_start, char_end,
                        line_start, line_end,
                        token_count, chunk_text, qdrant_point_id, created_at
                    )
                    VALUES (
                        $1, $2, $3, $4,
                        $5, $6, $7,
                        $8, $9, $10,
                        $11, $12, $13,
                        $14, $15,
                        $16, $17, $18, $19
                    )
                    RETURNING id, item_id, item_version_id, chunk_index,
                              source_filename, page_number, section_heading,
                              paragraph_start, paragraph_end, char_start, char_end,
                              line_start, line_end,
                              token_count, chunk_text, qdrant_point_id, created_at;
                    """,
                    item_id,
                    version_id,
                    ws_id,
                    uid,
                    as_uuid(upload_source_id) if upload_source_id is not None else None,
                    chunk.get("source_filename"),
                    chunk_index,
                    chunk.get("page_number"),
                    chunk.get("section_heading"),
                    chunk.get("paragraph_start"),
                    chunk.get("paragraph_end"),
                    chunk.get("char_start"),
                    chunk.get("char_end"),
                    chunk.get("line_start"),
                    chunk.get("line_end"),
                    max(0, int(chunk.get("token_count", 0))),
                    chunk["chunk_text"],
                    as_uuid(qdrant_point_id) if qdrant_point_id is not None else None,
                    ts,
                )
                if chunk_row is not None:
                    inserted_chunks.append(dict(chunk_row))

            refreshed_item = await db.fetchrow(
                "SELECT * FROM items WHERE id = $1;",
                item_id,
            )
            assert refreshed_item is not None
            return {
                "item": _row_to_item(refreshed_item),
                "version": _row_to_version(version_row),
                "chunks": inserted_chunks,
                "previous_version_id": prev_version_id,
            }

    async def activate_staged_item_version(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_kind: str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> None:
        """Publish a staged version only after its derived index has passed parity."""
        iid = as_uuid(item_id)
        vid = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            item = await db.fetchrow(
                "SELECT current_version_id FROM items WHERE id = $1 AND workspace_id = $2 AND user_id = $3 FOR UPDATE;",
                iid, ws_id, uid,
            )
            version = await db.fetchrow(
                "SELECT * FROM item_versions WHERE id = $1 AND item_id = $2 AND workspace_id = $3 AND user_id = $4 AND status = 'INDEXING' FOR UPDATE;",
                vid, iid, ws_id, uid,
            )
            if item is None or version is None:
                raise LookupError("Staged item version was not found or is no longer indexing.")
            previous_id = version["created_from_version_id"]
            if item["current_version_id"] != previous_id:
                raise ValueError("Active item version changed while the new index was building.")
            if previous_id is not None:
                await db.execute(
                    "UPDATE item_versions SET status = 'SUPERSEDED' WHERE id = $1 AND status = 'INDEXED';",
                    previous_id,
                )
            await db.execute(
                "UPDATE item_versions SET status = 'INDEXED', indexed_at = $2 WHERE id = $1;",
                vid, ts,
            )
            await db.execute(
                """
                UPDATE items SET title = $2, summary = $3, status = 'indexed',
                    source_kind = $4, lifecycle_status = 'INDEXED',
                    current_version_id = $5, normalized_content_hash = $6,
                    deleted_at = NULL, updated_at = $7
                WHERE id = $1;
                """,
                iid, version["title"], version["summary"], source_kind,
                vid, version["normalized_content_hash"], ts,
            )

    async def fail_staged_item_version(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> None:
        """Hide a failed staged version while retaining any previous active version."""
        iid = as_uuid(item_id)
        vid = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            await db.execute(
                "UPDATE item_versions SET status = 'FAILED' WHERE id = $1 AND item_id = $2 AND workspace_id = $3 AND user_id = $4 AND status = 'INDEXING';",
                vid, iid, ws_id, uid,
            )
            await db.execute(
                """
                UPDATE items SET status = 'failed', lifecycle_status = 'FAILED', updated_at = $4
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3 AND current_version_id IS NULL;
                """,
                iid, ws_id, uid, ts,
            )

    async def verify_indexed_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        item_version_ids: Sequence[uuid.UUID | str] = (),
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Authoritatively verify Qdrant-returned chunks/versions against active PG state."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        parsed_chunk_ids = [as_uuid(cid) for cid in chunk_ids]
        parsed_version_ids = [as_uuid(vid) for vid in item_version_ids]

        if not parsed_chunk_ids and not parsed_version_ids:
            return []

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT
                    mc.id,
                    mc.item_id,
                    mc.item_version_id,
                    mc.upload_source_id,
                    mc.source_filename,
                    mc.chunk_index,
                    mc.page_number,
                    mc.section_heading,
                    mc.paragraph_start,
                    mc.paragraph_end,
                    mc.char_start,
                    mc.char_end,
                    mc.line_start,
                    mc.line_end,
                    mc.token_count,
                    mc.chunk_text,
                    mc.qdrant_point_id,
                    i.title AS item_title,
                    i.summary AS item_summary,
                    i.source_kind,
                    iv.version_number
                FROM memory_chunks mc
                JOIN items i ON i.id = mc.item_id
                JOIN item_versions iv ON iv.id = mc.item_version_id
                WHERE mc.workspace_id = $1
                  AND mc.user_id = $2
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND i.current_version_id = iv.id
                  AND iv.status = 'INDEXED'
                  AND (
                      ($3::uuid[] <> '{}'::uuid[] AND mc.id = ANY($3::uuid[]))
                      OR ($4::uuid[] <> '{}'::uuid[] AND mc.item_version_id = ANY($4::uuid[]))
                  )
                ORDER BY mc.item_version_id, mc.chunk_index ASC;
                """,
                ws_id,
                uid,
                parsed_chunk_ids,
                parsed_version_ids,
            )
            return [dict(r) for r in rows]

    async def search_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 20,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Execute weighted simple+english full-text search (strict AND + relaxed OR) on active chunks."""
        cleaned = (query_text or "").strip()
        if not cleaned:
            return []

        from wikime_db.repositories.evidence import _build_relaxed_or_query_text

        relaxed_or = _build_relaxed_or_query_text(cleaned)
        if not relaxed_or:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                WITH q AS (
                    SELECT
                        (
                            websearch_to_tsquery('simple', $3::text)
                            || websearch_to_tsquery('english', $3::text)
                        ) AS strict_query,
                        (
                            websearch_to_tsquery('simple', $4::text)
                            || websearch_to_tsquery('english', $4::text)
                        ) AS relaxed_query
                )
                SELECT
                    mc.id,
                    mc.item_id,
                    mc.item_version_id,
                    mc.upload_source_id,
                    mc.source_filename,
                    mc.chunk_index,
                    mc.page_number,
                    mc.section_heading,
                    mc.paragraph_start,
                    mc.paragraph_end,
                    mc.char_start,
                    mc.char_end,
                    mc.line_start,
                    mc.line_end,
                    mc.token_count,
                    mc.chunk_text,
                    mc.qdrant_point_id,
                    i.title AS item_title,
                    i.summary AS item_summary,
                    i.source_kind,
                    iv.version_number,
                    (
                        (CASE WHEN q.strict_query <> ''::tsquery AND mc.tsv @@ q.strict_query
                              THEN ts_rank_cd(mc.tsv, q.strict_query) * 2.0 ELSE 0.0 END)
                        + (CASE WHEN q.relaxed_query <> ''::tsquery AND mc.tsv @@ q.relaxed_query
                                THEN ts_rank_cd(mc.tsv, q.relaxed_query) ELSE 0.0 END)
                    )::float8 AS fts_score
                FROM memory_chunks mc
                CROSS JOIN q
                JOIN items i ON i.id = mc.item_id
                JOIN item_versions iv ON iv.id = mc.item_version_id
                WHERE mc.workspace_id = $1
                  AND mc.user_id = $2
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND i.current_version_id = iv.id
                  AND iv.status = 'INDEXED'
                  AND (
                      (q.strict_query <> ''::tsquery AND mc.tsv @@ q.strict_query)
                      OR (q.relaxed_query <> ''::tsquery AND mc.tsv @@ q.relaxed_query)
                  )
                ORDER BY fts_score DESC, mc.chunk_index ASC
                LIMIT $5;
                """,
                ws_id,
                uid,
                cleaned,
                relaxed_or,
                max(1, int(limit)),
            )
            return [dict(r) for r in rows]

    async def fetch_adjacent_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        chunk_indices: Sequence[int],
        window: int = 1,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch surrounding chunks within +-window of matched chunk_indices."""
        if not chunk_indices:
            return []

        target_indices = sorted(
            {
                idx + delta
                for idx in chunk_indices
                for delta in range(-max(0, int(window)), max(0, int(window)) + 1)
                if idx + delta >= 0
            }
        )
        if not target_indices:
            return []

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT
                    mc.id,
                    mc.item_id,
                    mc.item_version_id,
                    mc.upload_source_id,
                    mc.source_filename,
                    mc.chunk_index,
                    mc.page_number,
                    mc.section_heading,
                    mc.paragraph_start,
                    mc.paragraph_end,
                    mc.char_start,
                    mc.char_end,
                    mc.line_start,
                    mc.line_end,
                    mc.token_count,
                    mc.chunk_text,
                    mc.qdrant_point_id
                FROM memory_chunks mc
                JOIN items i ON i.id = mc.item_id
                JOIN item_versions iv ON iv.id = mc.item_version_id
                WHERE mc.workspace_id = $1
                  AND mc.user_id = $2
                  AND mc.item_version_id = $3
                  AND mc.chunk_index = ANY($4::integer[])
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND i.current_version_id = iv.id
                ORDER BY mc.chunk_index ASC;
                """,
                as_uuid(workspace_id),
                as_uuid(user_id),
                as_uuid(item_version_id),
                target_indices,
            )
            return [dict(r) for r in rows]

    async def list_memories(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
        conn: asyncpg.Connection | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """List active INDEXED memories with optional text filtering and total count."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        cleaned = (query or "").strip()

        async with borrow_conn(self._pool, conn) as db:
            if not cleaned:
                total = await db.fetchval(
                    """
                    SELECT COUNT(*)
                    FROM items i
                    WHERE i.workspace_id = $1
                      AND i.user_id = $2
                      AND i.deleted_at IS NULL
                      AND i.lifecycle_status = 'INDEXED';
                    """,
                    ws_id,
                    uid,
                )
                rows = await db.fetch(
                    """
                    SELECT
                        i.id,
                        i.workspace_id,
                        i.user_id,
                        i.title,
                        i.summary,
                        i.source_kind,
                        i.lifecycle_status,
                        i.current_version_id,
                        i.active_knowledge_build_id,
                        i.created_at,
                        i.updated_at,
                        iv.version_number,
                        iv.topics,
                        iv.entities,
                        iv.indexed_at
                    FROM items i
                    LEFT JOIN item_versions iv ON iv.id = i.current_version_id
                    WHERE i.workspace_id = $1
                      AND i.user_id = $2
                      AND i.deleted_at IS NULL
                      AND i.lifecycle_status = 'INDEXED'
                    ORDER BY i.updated_at DESC
                    LIMIT $3 OFFSET $4;
                    """,
                    ws_id,
                    uid,
                    max(1, int(limit)),
                    max(0, int(offset)),
                )
            else:
                pattern = f"%{cleaned}%"
                total = await db.fetchval(
                    """
                    SELECT COUNT(*)
                    FROM items i
                    WHERE i.workspace_id = $1
                      AND i.user_id = $2
                      AND i.deleted_at IS NULL
                      AND i.lifecycle_status = 'INDEXED'
                      AND (
                          i.title ILIKE $3
                          OR i.summary ILIKE $3
                          OR EXISTS (
                              SELECT 1 FROM memory_chunks mc
                              WHERE mc.item_version_id = i.current_version_id
                                AND mc.tsv @@ (
                                    websearch_to_tsquery('simple', $4)
                                    || websearch_to_tsquery('english', $4)
                                )
                          )
                      );
                    """,
                    ws_id,
                    uid,
                    pattern,
                    cleaned,
                )
                rows = await db.fetch(
                    """
                    SELECT
                        i.id,
                        i.workspace_id,
                        i.user_id,
                        i.title,
                        i.summary,
                        i.source_kind,
                        i.lifecycle_status,
                        i.current_version_id,
                        i.active_knowledge_build_id,
                        i.created_at,
                        i.updated_at,
                        iv.version_number,
                        iv.topics,
                        iv.entities,
                        iv.indexed_at
                    FROM items i
                    LEFT JOIN item_versions iv ON iv.id = i.current_version_id
                    WHERE i.workspace_id = $1
                      AND i.user_id = $2
                      AND i.deleted_at IS NULL
                      AND i.lifecycle_status = 'INDEXED'
                      AND (
                          i.title ILIKE $3
                          OR i.summary ILIKE $3
                          OR EXISTS (
                              SELECT 1 FROM memory_chunks mc
                              WHERE mc.item_version_id = i.current_version_id
                                AND mc.tsv @@ (
                                    websearch_to_tsquery('simple', $4)
                                    || websearch_to_tsquery('english', $4)
                                )
                          )
                      )
                    ORDER BY i.updated_at DESC
                    LIMIT $5 OFFSET $6;
                    """,
                    ws_id,
                    uid,
                    pattern,
                    cleaned,
                    max(1, int(limit)),
                    max(0, int(offset)),
                )

            results: list[dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                item["topics"] = decode_jsonb(item.get("topics"), default=[])
                item["entities"] = decode_jsonb(item.get("entities"), default=[])
                results.append(item)
            return results, int(total or 0)

    async def get_memory_detail(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Return full memory detail including active version, sources, and chunks count."""
        iid = as_uuid(item_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            item_row = await db.fetchrow(
                """
                SELECT * FROM items
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL;
                """,
                iid,
                ws_id,
                uid,
            )
            if item_row is None:
                return None

            version_row = None
            if item_row["current_version_id"] is not None:
                version_row = await db.fetchrow(
                    "SELECT * FROM item_versions WHERE id = $1;",
                    item_row["current_version_id"],
                )

            source_rows = await db.fetch(
                """
                SELECT * FROM upload_sources
                WHERE item_id = $1 AND deleted_at IS NULL
                ORDER BY created_at ASC;
                """,
                iid,
            )
            chunks_count = 0
            if item_row["current_version_id"] is not None:
                chunks_count = int(
                    await db.fetchval(
                        "SELECT COUNT(*) FROM memory_chunks WHERE item_version_id = $1;",
                        item_row["current_version_id"],
                    )
                    or 0
                )

            detail = _row_to_item(item_row)
            detail["version"] = (
                _row_to_version(version_row) if version_row is not None else None
            )
            detail["sources"] = [
                {
                    **dict(s),
                    "extraction_metadata": decode_jsonb(
                        s["extraction_metadata"], default={}
                    ),
                }
                for s in source_rows
            ]
            detail["chunks_count"] = chunks_count
            return detail

    async def soft_delete_memory(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Soft-delete an item and mark its active version DELETED."""
        iid = as_uuid(item_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE items
                SET lifecycle_status = 'DELETED',
                    status = 'deleted',
                    deleted_at = $4,
                    updated_at = $4
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL
                RETURNING *;
                """,
                iid,
                ws_id,
                uid,
                ts,
            )
            if row is None:
                return None

            if row["current_version_id"] is not None:
                await db.execute(
                    "UPDATE item_versions SET status = 'DELETED' WHERE id = $1;",
                    row["current_version_id"],
                )
            return _row_to_item(row)

    async def mark_item_superseded(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Mark an existing item and its active version SUPERSEDED."""
        iid = as_uuid(item_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE items
                SET lifecycle_status = 'SUPERSEDED',
                    status = 'superseded',
                    updated_at = $4
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL
                RETURNING *;
                """,
                iid,
                ws_id,
                uid,
                ts,
            )
            if row is None:
                return None
            if row["current_version_id"] is not None:
                await db.execute(
                    "UPDATE item_versions SET status = 'SUPERSEDED' WHERE id = $1;",
                    row["current_version_id"],
                )
            return _row_to_item(row)

    async def find_exact_hash_matches(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        normalized_content_hash: str,
        exclude_item_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Find active INDEXED items with identical normalized_content_hash."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        excl = as_uuid(exclude_item_id) if exclude_item_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT i.id, i.title, i.summary, i.current_version_id, i.normalized_content_hash,
                       iv.version_number, iv.claims
                FROM items i
                LEFT JOIN item_versions iv ON iv.id = i.current_version_id
                WHERE i.workspace_id = $1
                  AND i.user_id = $2
                  AND i.normalized_content_hash = $3
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND ($4::uuid IS NULL OR i.id <> $4::uuid)
                ORDER BY i.updated_at DESC;
                """,
                ws_id,
                uid,
                normalized_content_hash,
                excl,
            )
            results = []
            for r in rows:
                d = dict(r)
                d["claims"] = decode_jsonb(d.get("claims"), default=[])
                results.append(d)
            return results

    async def get_items_indexed_since(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        since: datetime,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch active items indexed at or after `since` for pre-publish conflict rechecks."""
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT i.id, i.title, i.summary, i.current_version_id,
                       i.normalized_content_hash, iv.indexed_at, iv.claims
                FROM items i
                JOIN item_versions iv ON iv.id = i.current_version_id
                WHERE i.workspace_id = $1
                  AND i.user_id = $2
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND iv.indexed_at >= $3
                ORDER BY iv.indexed_at DESC;
                """,
                as_uuid(workspace_id),
                as_uuid(user_id),
                utc_now(since),
            )
            results = []
            for r in rows:
                d = dict(r)
                d["claims"] = decode_jsonb(d.get("claims"), default=[])
                results.append(d)
            return results
