"""Active-generation FTS, exact identifier, historical, neighbor, and pack retrieval."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import asyncpg

from wikime_db.repositories._base import as_uuid, borrow_conn, decode_jsonb
from wikime_db.repositories._evidence.sql import (
    _V2_ACTIVE_CHUNK_JOINS,
    _V2_ACTIVE_CHUNK_WHERE,
    _V2_REQUIRED_TAGS_SQL,
    _V2_SOURCE_FILENAME_SQL,
    _V2_SOURCE_URL_SQL,
    _build_relaxed_or_query_text,
    _build_v2_active_chunk_where,
    _escape_ilike,
    _normalize_required_tags,
    _row_to_block,
    _row_to_chunk,
    _weighted_chunk_rank_sql,
)


class EvidenceRetrievalRepository:
    """Active-generation FTS, exact identifier, historical, neighbor, and pack retrieval."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def search_active_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 40,
        required_tags: Sequence[str] | None = None,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Execute dual simple+english FTS (strict AND + relaxed OR) on active v2 chunks."""
        cleaned = query_text.strip() if isinstance(query_text, str) else ""
        relaxed_or = _build_relaxed_or_query_text(cleaned)
        if not cleaned or not relaxed_or:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, int(limit))
        rank_sql = _weighted_chunk_rank_sql()
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_where = _build_v2_active_chunk_where(7 if gen_id is not None else None)
        params: list[Any] = [
            ws_id,
            uid,
            cleaned,
            relaxed_or,
            clamped_limit,
            _normalize_required_tags(required_tags),
        ]
        if gen_id is not None:
            params.append(gen_id)

        sql = f"""
            WITH qt AS (
                SELECT
                    websearch_to_tsquery('simple', $3::text) AS strict_simple,
                    websearch_to_tsquery('english', $3::text) AS strict_english,
                    websearch_to_tsquery('simple', $4::text) AS or_simple,
                    websearch_to_tsquery('english', $4::text) AS or_english
            )
            SELECT
                kc.*,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                i.source_kind,
                {_V2_SOURCE_URL_SQL} AS source_url,
                {rank_sql} AS fts_score
            {_V2_ACTIVE_CHUNK_JOINS}
            CROSS JOIN qt
            WHERE {active_where}{_V2_REQUIRED_TAGS_SQL.replace("{n}", "6")}
              AND (
                  (qt.strict_simple <> ''::tsquery AND kc.tsv_simple @@ qt.strict_simple)
                  OR (qt.strict_english <> ''::tsquery AND kc.tsv_english @@ qt.strict_english)
                  OR (qt.or_simple <> ''::tsquery AND kc.tsv_simple @@ qt.or_simple)
                  OR (qt.or_english <> ''::tsquery AND kc.tsv_english @@ qt.or_english)
              )
            ORDER BY fts_score DESC, kc.chunk_index ASC, kc.id ASC
            LIMIT $5;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, *params)
            results: list[dict[str, Any]] = []
            for row in rows:
                item = _row_to_chunk(row)
                item["fts_score"] = float(item.get("fts_score") or 0.0)
                results.append(item)
            return results

    async def list_active_section_headings(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 500,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return distinct active section heading paths and source revisions for a tenant."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, min(int(limit), 2000))
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_where = _build_v2_active_chunk_where(4 if gen_id is not None else None)
        params: list[Any] = [ws_id, uid, clamped_limit]
        if gen_id is not None:
            params.append(gen_id)

        sql = f"""
            SELECT DISTINCT ON (kc.build_id, kc.source_revision_id, kc.section_heading_path)
                kc.build_id,
                kc.item_id,
                kc.item_version_id,
                kc.source_revision_id,
                kc.section_heading_path,
                kc.contextual_prefix,
                kc.chunk_index AS first_chunk_index,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                {_V2_SOURCE_URL_SQL} AS source_url
            {_V2_ACTIVE_CHUNK_JOINS}
            WHERE {active_where}
            ORDER BY kc.build_id, kc.source_revision_id, kc.section_heading_path, kc.chunk_index ASC
            LIMIT $3;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, *params)
            results: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["section_heading_path"] = decode_jsonb(
                    item.get("section_heading_path"), default=[]
                )
                results.append(item)
            return results

    async def search_active_sections_by_heading(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_terms: Sequence[str],
        limit: int = 30,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Search active v2 chunks whose heading path or contextual prefix matches query terms."""
        cleaned_terms = list(
            dict.fromkeys(
                t.strip() for t in query_terms if isinstance(t, str) and len(t.strip()) >= 2
            )
        )[:16]
        if not cleaned_terms:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, min(int(limit), 200))
        patterns = [f"%{_escape_ilike(t)}%" for t in cleaned_terms]

        sql = f"""
            SELECT
                kc.*,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                i.source_kind,
                {_V2_SOURCE_URL_SQL} AS source_url,
                (
                    SELECT COUNT(*)::int
                    FROM unnest($3::text[]) AS pat
                    WHERE kc.section_heading_path::text ILIKE pat ESCAPE '\\'
                       OR kc.contextual_prefix ILIKE pat ESCAPE '\\'
                ) AS heading_match_count
            {_V2_ACTIVE_CHUNK_JOINS}
            WHERE {_V2_ACTIVE_CHUNK_WHERE}
              AND (
                  kc.section_heading_path::text ILIKE ANY($3::text[]) ESCAPE '\\'
                  OR kc.contextual_prefix ILIKE ANY($3::text[]) ESCAPE '\\'
              )
            ORDER BY heading_match_count DESC, kc.chunk_index ASC, kc.id ASC
            LIMIT $4;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, ws_id, uid, patterns, clamped_limit)
            results: list[dict[str, Any]] = []
            for row in rows:
                item = _row_to_chunk(row)
                item["heading_match_count"] = int(item.get("heading_match_count") or 0)
                results.append(item)
            return results

    async def fetch_section_blocks_and_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        heading_path_prefix: Sequence[str] = (),
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Fetch ALL ordered blocks and chunks under a verified active section prefix."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        bid = as_uuid(build_id)
        srid = as_uuid(source_revision_id)
        prefix = [str(p).strip() for p in heading_path_prefix if isinstance(p, str) and p.strip()]
        prefix_len = len(prefix)

        chunks_sql = f"""
            SELECT
                kc.*,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                i.source_kind,
                {_V2_SOURCE_URL_SQL} AS source_url
            {_V2_ACTIVE_CHUNK_JOINS}
            WHERE {_V2_ACTIVE_CHUNK_WHERE}
              AND kc.build_id = $3
              AND kc.source_revision_id = $4
            ORDER BY kc.chunk_index ASC, kc.id ASC;
        """

        blocks_sql = """
            SELECT kb.*
            FROM knowledge_blocks kb
            JOIN knowledge_source_revisions ksr
              ON ksr.id = kb.source_revision_id
             AND ksr.workspace_id = kb.workspace_id
             AND ksr.user_id = kb.user_id
            WHERE kb.workspace_id = $1
              AND kb.user_id = $2
              AND kb.source_revision_id = $3
              AND ksr.deleted_at IS NULL
              AND EXISTS (
                  SELECT 1
                  FROM workspace_members wm
                  WHERE wm.workspace_id = kb.workspace_id
                    AND wm.user_id = kb.user_id
              )
            ORDER BY kb.block_order ASC;
        """

        async with borrow_conn(self._pool, conn) as db:
            chunk_rows = await db.fetch(chunks_sql, ws_id, uid, bid, srid)
            if not chunk_rows:
                return {"blocks": [], "chunks": []}
            block_rows = await db.fetch(blocks_sql, ws_id, uid, srid)

        all_chunks = [_row_to_chunk(r) for r in chunk_rows]
        all_blocks = [_row_to_block(r) for r in block_rows]

        if prefix_len == 0:
            return {"blocks": all_blocks, "chunks": all_chunks}

        prefix_lower = [p.casefold() for p in prefix]

        def _matches_prefix(hp: Sequence[str]) -> bool:
            if len(hp) < prefix_len:
                return False
            return [str(seg).strip().casefold() for seg in hp[:prefix_len]] == prefix_lower

        matched_blocks = [b for b in all_blocks if _matches_prefix(b.get("heading_path") or [])]
        matched_chunks = [c for c in all_chunks if _matches_prefix(c.get("section_heading_path") or [])]
        if not matched_chunks and matched_blocks:
            min_start = min(int(b["char_start"]) for b in matched_blocks)
            max_end = max(int(b["char_end"]) for b in matched_blocks)
            for c in all_chunks:
                spans = c.get("source_spans") or []
                if any(
                    isinstance(sp, Mapping)
                    and int(sp.get("end", sp.get("char_end", 0))) > min_start
                    and int(sp.get("start", sp.get("char_start", 0))) < max_end
                    for sp in spans
                ):
                    matched_chunks.append(c)

        return {"blocks": matched_blocks, "chunks": matched_chunks}

    async def fetch_active_source_revision_text(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch immutable exact_text and active build metadata for a tenant-owned source revision."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        srid = as_uuid(source_revision_id)
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        if gen_id is None:
            build_join = """
            JOIN knowledge_index_builds b
              ON b.id = i.active_knowledge_build_id
             AND b.workspace_id = i.workspace_id
             AND b.user_id = i.user_id
            """
            build_filter = "AND b.state = 'ACTIVE'"
            params: list[Any] = [ws_id, uid, srid]
        else:
            build_join = """
            JOIN knowledge_generation_builds kgb
              ON kgb.generation_id = $4
             AND kgb.item_id = i.id
             AND kgb.source_revision_id = ksr.id
             AND kgb.workspace_id = i.workspace_id
             AND kgb.user_id = i.user_id
             AND kgb.is_active = TRUE
            JOIN knowledge_index_builds b
              ON b.id = kgb.build_id
             AND b.workspace_id = i.workspace_id
             AND b.user_id = i.user_id
            """
            build_filter = "AND b.state IN ('VALIDATED', 'ACTIVE')"
            params = [ws_id, uid, srid, gen_id]

        sql = f"""
            SELECT DISTINCT
                ksr.id AS source_revision_id,
                ksr.exact_text,
                ksr.exact_sha256,
                ksr.metadata,
                i.id AS item_id,
                i.current_version_id AS item_version_id,
                b.id AS build_id,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                {_V2_SOURCE_URL_SQL} AS source_url
            FROM knowledge_source_revisions ksr
            JOIN memory_version_sources mvs
              ON mvs.source_revision_id = ksr.id
             AND mvs.workspace_id = ksr.workspace_id
             AND mvs.user_id = ksr.user_id
            JOIN items i
              ON i.current_version_id = mvs.item_version_id
             AND i.workspace_id = ksr.workspace_id
             AND i.user_id = ksr.user_id
            {build_join}
            WHERE ksr.workspace_id = $1
              AND ksr.user_id = $2
              AND ksr.id = $3
              AND ksr.deleted_at IS NULL
              AND i.deleted_at IS NULL
              AND i.lifecycle_status = 'INDEXED'
              {build_filter}
              AND EXISTS (
                  SELECT 1
                  FROM workspace_members wm
                  WHERE wm.workspace_id = ksr.workspace_id
                    AND wm.user_id = ksr.user_id
              )
            LIMIT 1;
        """

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(sql, *params)
            if row is None:
                return None
            out = dict(row)
            out["metadata"] = decode_jsonb(out.get("metadata"), default={})
            return out

    async def search_exact_identifiers(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        terms: Sequence[str],
        limit: int = 20,
        required_tags: Sequence[str] | None = None,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Search exact and case-folded identifiers on active v2 chunks, preferring exact matches."""
        exact_terms = list(
            dict.fromkeys(
                t.strip() for t in terms if isinstance(t, str) and t.strip()
            )
        )
        if not exact_terms:
            return []
        folded_terms = list(dict.fromkeys(t.casefold() for t in exact_terms))

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, int(limit))
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_where = _build_v2_active_chunk_where(7 if gen_id is not None else None)
        params: list[Any] = [
            ws_id,
            uid,
            exact_terms,
            folded_terms,
            clamped_limit,
            _normalize_required_tags(required_tags),
        ]
        if gen_id is not None:
            params.append(gen_id)

        sql = f"""
            SELECT
                kc.*,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                i.source_kind,
                {_V2_SOURCE_URL_SQL} AS source_url,
                COUNT(*) FILTER (WHERE kci.exact_identifier = ANY($3::text[]))::int AS exact_match_count,
                COUNT(*) FILTER (WHERE kci.folded_identifier = ANY($4::text[]))::int AS folded_match_count,
                ARRAY_AGG(DISTINCT kci.exact_identifier ORDER BY kci.exact_identifier) AS matched_identifiers
            FROM knowledge_chunk_identifiers kci
            JOIN knowledge_chunks kc
              ON kc.id = kci.chunk_id
             AND kc.build_id = kci.build_id
             AND kc.source_revision_id = kci.source_revision_id
             AND kc.workspace_id = kci.workspace_id
             AND kc.user_id = kci.user_id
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
            WHERE {active_where}{_V2_REQUIRED_TAGS_SQL.replace("{n}", "6")}
              AND (
                  kci.exact_identifier = ANY($3::text[])
                  OR kci.folded_identifier = ANY($4::text[])
              )
            GROUP BY
                kc.id,
                i.title,
                i.source_kind,
                ksr.metadata,
                ksr.ingest_id,
                ksr.workspace_id,
                ksr.user_id,
                i.canonical_url
            ORDER BY exact_match_count DESC, folded_match_count DESC, kc.chunk_index ASC, kc.id ASC
            LIMIT $5;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, *params)
            results: list[dict[str, Any]] = []
            for row in rows:
                item = _row_to_chunk(row)
                item["exact_match_count"] = int(item.get("exact_match_count") or 0)
                item["folded_match_count"] = int(item.get("folded_match_count") or 0)
                item["matched_identifiers"] = list(
                    item.get("matched_identifiers") or []
                )
                results.append(item)
            return results

    async def fetch_chunks_by_ids(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str],
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Batch-fetch tenant-scoped active chunks by ID (optionally scoped to a generation manifest)."""
        parsed_chunk_ids = list(dict.fromkeys(as_uuid(cid) for cid in chunk_ids))
        if not parsed_chunk_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_where = _build_v2_active_chunk_where(4 if gen_id is not None else None)
        params: list[Any] = [ws_id, uid, parsed_chunk_ids]
        if gen_id is not None:
            params.append(gen_id)

        sql = f"""
            SELECT
                kc.id,
                kc.item_id,
                kc.item_version_id,
                kc.source_revision_id,
                kc.section_id,
                kc.chunk_index,
                kc.section_heading_path,
                kc.exact_text,
                kc.retrieval_text,
                kc.source_spans,
                kc.qdrant_point_id,
                i.title AS item_title,
                i.source_kind
            {_V2_ACTIVE_CHUNK_JOINS}
            WHERE {active_where}
              AND kc.id = ANY($3::uuid[])
            ORDER BY kc.item_id ASC, kc.chunk_index ASC, kc.id ASC;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, *params)
            return [_row_to_chunk(r) for r in rows]

    async def search_child_chunks_for_versions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        query_text: str = "",
        per_document_limit: int = 8,
        build_ids: Sequence[uuid.UUID | str] = (),
        required_tags: Sequence[str] | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch up to per_document_limit child chunks per nominated active document ranked by lexical signal."""
        parsed_version_ids = list(
            dict.fromkeys(as_uuid(vid) for vid in item_version_ids)
        )
        parsed_build_ids = list(dict.fromkeys(as_uuid(bid) for bid in build_ids))
        if not parsed_version_ids and not parsed_build_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        cleaned = query_text.strip() if isinstance(query_text, str) else ""
        relaxed_or = _build_relaxed_or_query_text(cleaned)
        clamped_per_doc = max(1, int(per_document_limit))
        rank_sql = _weighted_chunk_rank_sql()

        sql = f"""
            WITH qt AS (
                SELECT
                    CASE
                        WHEN $5::text <> '' THEN websearch_to_tsquery('simple', $5::text)
                        ELSE ''::tsquery
                    END AS strict_simple,
                    CASE
                        WHEN $5::text <> '' THEN websearch_to_tsquery('english', $5::text)
                        ELSE ''::tsquery
                    END AS strict_english,
                    CASE
                        WHEN $6::text <> '' THEN websearch_to_tsquery('simple', $6::text)
                        ELSE ''::tsquery
                    END AS or_simple,
                    CASE
                        WHEN $6::text <> '' THEN websearch_to_tsquery('english', $6::text)
                        ELSE ''::tsquery
                    END AS or_english
            ),
            scored AS (
                SELECT
                    kc.*,
                    i.title AS item_title,
                    {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                    i.source_kind,
                    {_V2_SOURCE_URL_SQL} AS source_url,
                    {rank_sql} AS child_lexical_score
                {_V2_ACTIVE_CHUNK_JOINS}
                CROSS JOIN qt
                WHERE {_V2_ACTIVE_CHUNK_WHERE}
                  AND (cardinality($3::uuid[]) = 0 OR kc.item_version_id = ANY($3::uuid[]))
                  AND (cardinality($4::uuid[]) = 0 OR kc.build_id = ANY($4::uuid[])){_V2_REQUIRED_TAGS_SQL.replace("{n}", "8")}
            ),
            ranked AS (
                SELECT
                    scored.*,
                    ROW_NUMBER() OVER (
                        PARTITION BY scored.item_id
                        ORDER BY scored.child_lexical_score DESC, scored.chunk_index ASC, scored.id ASC
                    ) AS rn
                FROM scored
            )
            SELECT *
            FROM ranked
            WHERE rn <= $7
            ORDER BY child_lexical_score DESC, item_id ASC, chunk_index ASC, id ASC;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                parsed_version_ids,
                parsed_build_ids,
                cleaned,
                relaxed_or,
                clamped_per_doc,
                _normalize_required_tags(required_tags),
            )
            results: list[dict[str, Any]] = []
            for row in rows:
                item = _row_to_chunk(row)
                item.pop("rn", None)
                item["child_lexical_score"] = float(
                    item.get("child_lexical_score") or 0.0
                )
                results.append(item)
            return results

    async def verify_v2_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        chunk_keys: Sequence[tuple[uuid.UUID | str, uuid.UUID | str, int]] = (),
        required_tags: Sequence[str] | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Authoritatively verify candidate chunks against active builds, current versions, and tenant scope."""
        parsed_chunk_ids = list(dict.fromkeys(as_uuid(cid) for cid in chunk_ids))
        parsed_keys = list(
            dict.fromkeys(
                (as_uuid(bid), as_uuid(srid), int(cidx))
                for bid, srid, cidx in chunk_keys
            )
        )
        if not parsed_chunk_ids and not parsed_keys:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        key_build_ids = [k[0] for k in parsed_keys]
        key_source_rev_ids = [k[1] for k in parsed_keys]
        key_chunk_indices = [k[2] for k in parsed_keys]

        sql = f"""
            SELECT DISTINCT
                kc.*,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                i.source_kind,
                {_V2_SOURCE_URL_SQL} AS source_url,
                iv.version_number
            {_V2_ACTIVE_CHUNK_JOINS}
            JOIN item_versions iv
              ON iv.id = kc.item_version_id
             AND iv.workspace_id = kc.workspace_id
             AND iv.user_id = kc.user_id
            WHERE {_V2_ACTIVE_CHUNK_WHERE}{_V2_REQUIRED_TAGS_SQL.replace("{n}", "7")}
              AND (
                  (cardinality($3::uuid[]) > 0 AND kc.id = ANY($3::uuid[]))
                  OR (
                      cardinality($4::uuid[]) > 0
                      AND EXISTS (
                          SELECT 1
                          FROM unnest($4::uuid[], $5::uuid[], $6::int[]) AS k(build_id, source_revision_id, chunk_index)
                          WHERE kc.build_id = k.build_id
                            AND kc.source_revision_id = k.source_revision_id
                            AND kc.chunk_index = k.chunk_index
                      )
                  )
              )
            ORDER BY kc.item_id ASC, kc.chunk_index ASC, kc.id ASC;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                parsed_chunk_ids,
                key_build_ids,
                key_source_rev_ids,
                key_chunk_indices,
                _normalize_required_tags(required_tags),
            )
            return [_row_to_chunk(row) for row in rows]

    async def search_historical_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        terms: Sequence[str] = (),
        limit: int = 20,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Explicitly query active, superseded, and historical assertions while excluding deleted sources/items."""
        cleaned_query = query_text.strip() if isinstance(query_text, str) else ""
        cleaned_terms = list(
            dict.fromkeys(
                t.strip() for t in terms if isinstance(t, str) and t.strip()
            )
        )
        if not cleaned_query and not cleaned_terms:
            return []

        relaxed_or = _build_relaxed_or_query_text(cleaned_query)
        ilike_sources = list(cleaned_terms)
        if cleaned_query and cleaned_query not in ilike_sources and len(cleaned_query) <= 120:
            ilike_sources.append(cleaned_query)
        ilike_patterns = [f"%{_escape_ilike(t)}%" for t in ilike_sources]

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, int(limit))

        assertion_doc_expr = (
            "concat_ws(' ', ka.assertion_text, COALESCE(ka.subject, ''), "
            "COALESCE(ka.relation, ''), COALESCE(ka.value, ''))"
        )

        sql = rf"""
            WITH qt AS (
                SELECT
                    CASE
                        WHEN $3::text <> '' THEN websearch_to_tsquery('simple', $3::text)
                        ELSE ''::tsquery
                    END AS strict_simple,
                    CASE
                        WHEN $3::text <> '' THEN websearch_to_tsquery('english', $3::text)
                        ELSE ''::tsquery
                    END AS strict_english,
                    CASE
                        WHEN $4::text <> '' THEN websearch_to_tsquery('simple', $4::text)
                        ELSE ''::tsquery
                    END AS or_simple,
                    CASE
                        WHEN $4::text <> '' THEN websearch_to_tsquery('english', $4::text)
                        ELSE ''::tsquery
                    END AS or_english
            ),
            matched_base AS (
                SELECT DISTINCT ON (ka.id)
                    ka.id AS assertion_id,
                    ka.source_revision_id,
                    ka.assertion_text,
                    CASE
                        WHEN mva.inclusion_status = 'SUPERSEDED' THEN 'SUPERSEDED'
                        WHEN EXISTS (
                            SELECT 1
                            FROM assertion_relationships ar
                            WHERE ar.existing_assertion_id = ka.id
                              AND ar.workspace_id = ka.workspace_id
                              AND ar.user_id = ka.user_id
                              AND ar.resolution_status = 'RESOLVED'
                              AND ar.relationship_type IN ('SUPERSEDES', 'TEMPORAL_CHANGE')
                        ) THEN 'SUPERSEDED'
                        WHEN iv.status = 'SUPERSEDED' OR i.lifecycle_status = 'SUPERSEDED' THEN 'HISTORICAL'
                        ELSE 'ACTIVE'
                    END AS assertion_status,
                    ka.assertion_kind AS assertion_type,
                    ka.subject,
                    ka.relation AS predicate,
                    ka.value AS object_text,
                    COALESCE(iv.indexed_at, iv.approved_at, ksr.ingested_at, ka.created_at) AS effective_from,
                    CASE
                        WHEN mva.inclusion_status = 'SUPERSEDED' THEN mva.decision_at
                        WHEN iv.status = 'SUPERSEDED' OR i.lifecycle_status = 'SUPERSEDED'
                            THEN COALESCE(mva.decision_at, i.updated_at)
                        ELSE NULL
                    END AS effective_to,
                    ka.created_at,
                    COALESCE(mva.decision_at, mva.created_at, ka.created_at) AS updated_at,
                    COALESCE(
                        mva.superseded_by_assertion_id,
                        (
                            SELECT ar.incoming_assertion_id
                            FROM assertion_relationships ar
                            WHERE ar.existing_assertion_id = ka.id
                              AND ar.workspace_id = ka.workspace_id
                              AND ar.user_id = ka.user_id
                              AND ar.resolution_status = 'RESOLVED'
                              AND ar.relationship_type IN ('SUPERSEDES', 'TEMPORAL_CHANGE')
                            ORDER BY ar.decision_at DESC NULLS LAST, ar.created_at DESC
                            LIMIT 1
                        )
                    ) AS superseded_by_assertion_id,
                    i.id AS item_id,
                    i.title AS item_title,
                    iv.version_number,
                    {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                    {_V2_SOURCE_URL_SQL} AS source_url,
                    (
                        (CASE
                            WHEN qt.strict_simple <> ''::tsquery
                             AND to_tsvector('simple', {assertion_doc_expr}) @@ qt.strict_simple
                            THEN ts_rank_cd(to_tsvector('simple', {assertion_doc_expr}), qt.strict_simple)
                            ELSE 0.0
                        END) * 2.0
                        + (CASE
                            WHEN qt.strict_english <> ''::tsquery
                             AND to_tsvector('english', {assertion_doc_expr}) @@ qt.strict_english
                            THEN ts_rank_cd(to_tsvector('english', {assertion_doc_expr}), qt.strict_english)
                            ELSE 0.0
                        END) * 1.5
                        + (CASE
                            WHEN qt.or_simple <> ''::tsquery
                             AND to_tsvector('simple', {assertion_doc_expr}) @@ qt.or_simple
                            THEN ts_rank_cd(to_tsvector('simple', {assertion_doc_expr}), qt.or_simple)
                            ELSE 0.0
                        END) * 1.0
                        + (CASE
                            WHEN qt.or_english <> ''::tsquery
                             AND to_tsvector('english', {assertion_doc_expr}) @@ qt.or_english
                            THEN ts_rank_cd(to_tsvector('english', {assertion_doc_expr}), qt.or_english)
                            ELSE 0.0
                        END) * 0.8
                        + (
                            SELECT COUNT(*)::float8 * 0.5
                            FROM unnest($5::text[]) AS p(pattern)
                            WHERE ka.assertion_text ILIKE p.pattern ESCAPE '\'
                               OR COALESCE(ka.subject, '') ILIKE p.pattern ESCAPE '\'
                               OR COALESCE(ka.value, '') ILIKE p.pattern ESCAPE '\'
                        )
                    )::float8 AS historical_score
                FROM knowledge_assertions ka
                CROSS JOIN qt
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ka.source_revision_id
                 AND ksr.workspace_id = ka.workspace_id
                 AND ksr.user_id = ka.user_id
                LEFT JOIN memory_version_assertions mva
                  ON mva.assertion_id = ka.id
                 AND mva.workspace_id = ka.workspace_id
                 AND mva.user_id = ka.user_id
                LEFT JOIN item_versions iv
                  ON iv.id = mva.item_version_id
                 AND iv.workspace_id = mva.workspace_id
                 AND iv.user_id = mva.user_id
                LEFT JOIN items i
                  ON i.id = iv.item_id
                 AND i.workspace_id = iv.workspace_id
                 AND i.user_id = iv.user_id
                WHERE ksr.workspace_id = $1
                  AND ksr.user_id = $2
                  AND ksr.deleted_at IS NULL
                  AND ka.deleted_at IS NULL
                  AND (mva.id IS NULL OR mva.inclusion_status IN ('INCLUDED', 'SUPERSEDED'))
                  AND (iv.id IS NULL OR iv.status NOT IN ('DELETED', 'DISCARDED'))
                  AND (i.id IS NULL OR (i.deleted_at IS NULL AND i.lifecycle_status <> 'DELETED'))
                  AND (
                      (qt.strict_simple <> ''::tsquery AND to_tsvector('simple', {assertion_doc_expr}) @@ qt.strict_simple)
                      OR (qt.strict_english <> ''::tsquery AND to_tsvector('english', {assertion_doc_expr}) @@ qt.strict_english)
                      OR (qt.or_simple <> ''::tsquery AND to_tsvector('simple', {assertion_doc_expr}) @@ qt.or_simple)
                      OR (qt.or_english <> ''::tsquery AND to_tsvector('english', {assertion_doc_expr}) @@ qt.or_english)
                      OR EXISTS (
                          SELECT 1
                          FROM unnest($5::text[]) AS p(pattern)
                          WHERE ka.assertion_text ILIKE p.pattern ESCAPE '\'
                             OR COALESCE(ka.subject, '') ILIKE p.pattern ESCAPE '\'
                             OR COALESCE(ka.value, '') ILIKE p.pattern ESCAPE '\'
                      )
                  )
                ORDER BY
                    ka.id,
                    (mva.inclusion_status = 'SUPERSEDED') DESC NULLS LAST,
                    iv.version_number DESC NULLS LAST,
                    mva.decision_at DESC NULLS LAST,
                    mva.created_at DESC NULLS LAST
            )
            SELECT *
            FROM matched_base
            WHERE assertion_status IN ('ACTIVE', 'SUPERSEDED', 'HISTORICAL')
            ORDER BY
                historical_score DESC,
                (assertion_status = 'SUPERSEDED') DESC,
                created_at DESC,
                assertion_id ASC
            LIMIT $6;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                cleaned_query,
                relaxed_or,
                ilike_patterns,
                clamped_limit,
            )
            results: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["is_historical"] = True
                item["historical_score"] = float(item.get("historical_score") or 0.0)
                results.append(item)
            return results

    async def fetch_neighbor_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        target_indices: Sequence[int],
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch same-build, same-revision neighbor chunks for active indexed items."""
        parsed_indices = list(
            dict.fromkeys(int(idx) for idx in target_indices if int(idx) >= 0)
        )
        if not parsed_indices:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        bid = as_uuid(build_id)
        srid = as_uuid(source_revision_id)

        sql = f"""
            SELECT
                kc.*,
                i.title AS item_title,
                {_V2_SOURCE_FILENAME_SQL} AS source_filename,
                i.source_kind,
                {_V2_SOURCE_URL_SQL} AS source_url
            {_V2_ACTIVE_CHUNK_JOINS}
            WHERE {_V2_ACTIVE_CHUNK_WHERE}
              AND kc.build_id = $3
              AND kc.source_revision_id = $4
              AND kc.chunk_index = ANY($5::int[])
            ORDER BY kc.chunk_index ASC, kc.id ASC;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, ws_id, uid, bid, srid, parsed_indices)
            return [_row_to_chunk(row) for row in rows]

    async def fetch_parent_blocks_for_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        block_ids: Sequence[uuid.UUID | str],
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch same-revision parent blocks and their ancestor header blocks for non-deleted sources."""
        parsed_block_ids = list(dict.fromkeys(as_uuid(bid) for bid in block_ids))
        if not parsed_block_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        srid = as_uuid(source_revision_id)

        sql = """
            SELECT kb.*
            FROM knowledge_blocks kb
            JOIN knowledge_source_revisions ksr
              ON ksr.id = kb.source_revision_id
             AND ksr.workspace_id = kb.workspace_id
             AND ksr.user_id = kb.user_id
            WHERE kb.workspace_id = $1
              AND kb.user_id = $2
              AND kb.source_revision_id = $3
              AND ksr.deleted_at IS NULL
              AND (
                  kb.id = ANY($4::uuid[])
                  OR kb.id IN (
                      SELECT child.parent_block_id
                      FROM knowledge_blocks child
                      WHERE child.id = ANY($4::uuid[])
                        AND child.workspace_id = $1
                        AND child.user_id = $2
                        AND child.source_revision_id = $3
                        AND child.parent_block_id IS NOT NULL
                  )
              )
            ORDER BY kb.block_order ASC, kb.id ASC;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, ws_id, uid, srid, parsed_block_ids)
            return [_row_to_block(row) for row in rows]

    async def fetch_chunk_assertions_and_conflicts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        source_revision_ids: Sequence[uuid.UUID | str],
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch non-deleted assertions, span evidence, and KEEP_BOTH/contrary conflict metadata."""
        parsed_ver_ids = list(dict.fromkeys(as_uuid(vid) for vid in item_version_ids))
        parsed_rev_ids = list(dict.fromkeys(as_uuid(rid) for rid in source_revision_ids))
        if not parsed_ver_ids and not parsed_rev_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        sql = """
            SELECT
                ka.workspace_id,
                ka.user_id,
                ka.id AS assertion_id,
                ka.assertion_text,
                COALESCE(ae.source_revision_id, ka.source_revision_id) AS source_revision_id,
                mva.item_version_id,
                ae.char_start,
                ae.char_end,
                mva.inclusion_status,
                COALESCE(mva.inclusion_status, 'ACTIVE') AS status,
                mva.superseded_by_assertion_id,
                mva.decision_at,
                ka.created_at,
                ka.explicit_time,
                rel.relationship_id,
                rel.relationship_type,
                rel.resolution_action,
                rel.explanation,
                rel.counterpart_item_id,
                rel.counterpart_assertion_text,
                rel.counterpart_date
            FROM knowledge_assertions ka
            JOIN knowledge_source_revisions ksr
              ON ksr.id = ka.source_revision_id
             AND ksr.workspace_id = ka.workspace_id
             AND ksr.user_id = ka.user_id
            LEFT JOIN memory_version_assertions mva
              ON mva.assertion_id = ka.id
             AND mva.workspace_id = ka.workspace_id
             AND mva.user_id = ka.user_id
             AND (cardinality($3::uuid[]) = 0 OR mva.item_version_id = ANY($3::uuid[]))
            LEFT JOIN assertion_evidence ae
              ON ae.assertion_id = ka.id
             AND ae.workspace_id = ka.workspace_id
             AND ae.user_id = ka.user_id
            LEFT JOIN LATERAL (
                SELECT
                    ar.id AS relationship_id,
                    ar.relationship_type,
                    ar.resolution_action,
                    ar.explanation,
                    ar.decision_at AS rel_decision_at,
                    ar.created_at AS rel_created_at,
                    (
                        SELECT i_other.id
                        FROM memory_version_assertions mva_o
                        JOIN item_versions iv_o
                          ON iv_o.id = mva_o.item_version_id
                         AND iv_o.workspace_id = mva_o.workspace_id
                         AND iv_o.user_id = mva_o.user_id
                        JOIN items i_other
                          ON i_other.id = iv_o.item_id
                         AND i_other.workspace_id = iv_o.workspace_id
                         AND i_other.user_id = iv_o.user_id
                        WHERE mva_o.assertion_id = ka_other.id
                          AND mva_o.workspace_id = $1
                          AND mva_o.user_id = $2
                          AND i_other.deleted_at IS NULL
                          AND i_other.lifecycle_status <> 'DELETED'
                        ORDER BY
                            (i_other.current_version_id = iv_o.id) DESC,
                            iv_o.version_number DESC,
                            mva_o.created_at DESC
                        LIMIT 1
                    ) AS counterpart_item_id,
                    ka_other.assertion_text AS counterpart_assertion_text,
                    COALESCE(
                        NULLIF(ka_other.explicit_time, ''),
                        to_char(
                            COALESCE(ar.decision_at, ksr_other.ingested_at, ka_other.created_at)
                            AT TIME ZONE 'UTC',
                            'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                        )
                    ) AS counterpart_date
                FROM assertion_relationships ar
                JOIN knowledge_assertions ka_other
                  ON ka_other.id = CASE
                      WHEN ar.incoming_assertion_id = ka.id THEN ar.existing_assertion_id
                      ELSE ar.incoming_assertion_id
                  END
                 AND ka_other.workspace_id = $1
                 AND ka_other.user_id = $2
                 AND ka_other.deleted_at IS NULL
                JOIN knowledge_source_revisions ksr_other
                  ON ksr_other.id = ka_other.source_revision_id
                 AND ksr_other.workspace_id = $1
                 AND ksr_other.user_id = $2
                 AND ksr_other.deleted_at IS NULL
                WHERE (ar.incoming_assertion_id = ka.id OR ar.existing_assertion_id = ka.id)
                  AND ar.workspace_id = $1
                  AND ar.user_id = $2
                  AND ar.resolution_status IN ('PENDING', 'RESOLVED')
                  AND (
                      ar.resolution_action = 'KEEP_BOTH'
                      OR ar.relationship_type IN ('CONTRADICTORY', 'TEMPORAL_CHANGE')
                  )
            ) rel ON TRUE
            WHERE ka.workspace_id = $1
              AND ka.user_id = $2
              AND ka.deleted_at IS NULL
              AND ksr.deleted_at IS NULL
              AND (
                  (cardinality($3::uuid[]) > 0 AND mva.item_version_id = ANY($3::uuid[]))
                  OR (cardinality($4::uuid[]) > 0 AND ka.source_revision_id = ANY($4::uuid[]))
              )
            ORDER BY
                ka.created_at ASC,
                ka.id ASC,
                ae.char_start ASC NULLS LAST,
                ae.id ASC NULLS LAST,
                rel.rel_created_at ASC NULLS LAST,
                rel.relationship_id ASC NULLS LAST;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, ws_id, uid, parsed_ver_ids, parsed_rev_ids)
            grouped: dict[
                tuple[uuid.UUID, uuid.UUID | None, uuid.UUID, int | None, int | None],
                dict[str, Any],
            ] = {}
            seen_rels: dict[
                tuple[uuid.UUID, uuid.UUID | None, uuid.UUID, int | None, int | None],
                set[uuid.UUID],
            ] = {}
            for row in rows:
                key = (
                    row["assertion_id"],
                    row["item_version_id"],
                    row["source_revision_id"],
                    row["char_start"],
                    row["char_end"],
                )
                entry = grouped.get(key)
                if entry is None:
                    entry = {
                        "workspace_id": row["workspace_id"],
                        "user_id": row["user_id"],
                        "assertion_id": row["assertion_id"],
                        "assertion_text": row["assertion_text"],
                        "source_revision_id": row["source_revision_id"],
                        "item_version_id": row["item_version_id"],
                        "char_start": row["char_start"],
                        "char_end": row["char_end"],
                        "inclusion_status": row["inclusion_status"],
                        "status": row["status"],
                        "superseded_by_assertion_id": row["superseded_by_assertion_id"],
                        "decision_at": row["decision_at"],
                        "created_at": row["created_at"],
                        "explicit_time": row["explicit_time"],
                        "relationships": [],
                    }
                    grouped[key] = entry
                    seen_rels[key] = set()

                rel_id = row["relationship_id"]
                if rel_id is not None and rel_id not in seen_rels[key]:
                    seen_rels[key].add(rel_id)
                    entry["relationships"].append(
                        {
                            "relationship_id": rel_id,
                            "relationship_type": row["relationship_type"],
                            "resolution_action": row["resolution_action"],
                            "explanation": row["explanation"] or "",
                            "counterpart_item_id": row["counterpart_item_id"],
                            "counterpart_assertion_text": row[
                                "counterpart_assertion_text"
                            ],
                            "counterpart_date": row["counterpart_date"],
                        }
                    )
            return list(grouped.values())

    async def list_scoped_items_or_assertions_page(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        cursor: str | None = None,
        limit: int = 50,
        conn: asyncpg.Connection | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Keyset-paginated enumeration over active indexed saved-knowledge assertions."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, int(limit))

        cursor_item_id: uuid.UUID | None = None
        cursor_assertion_id: uuid.UUID | None = None
        if cursor is not None and str(cursor).strip():
            raw_cursor = str(cursor).strip()
            parts = raw_cursor.split(":")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise ValueError(
                    f"Invalid pagination cursor {cursor!r}; expected '<item_uuid>:<assertion_uuid>'."
                )
            cursor_item_id = as_uuid(parts[0])
            cursor_assertion_id = as_uuid(parts[1])

        sql = """
            SELECT
                i.workspace_id,
                i.user_id,
                i.id AS item_id,
                iv.id AS item_version_id,
                i.active_knowledge_build_id AS build_id,
                ka.source_revision_id,
                ka.id AS assertion_id,
                i.title,
                ka.assertion_text AS text,
                ka.assertion_text,
                COALESCE(iv.summary, i.summary, '') AS summary,
                ka.assertion_kind,
                ka.subject,
                ka.relation,
                ka.value,
                ka.explicit_time,
                mva.inclusion_status,
                iv.version_number,
                ka.created_at
            FROM memory_version_assertions mva
            JOIN item_versions iv
              ON iv.id = mva.item_version_id
             AND iv.workspace_id = mva.workspace_id
             AND iv.user_id = mva.user_id
            JOIN items i
              ON i.id = iv.item_id
             AND i.current_version_id = iv.id
             AND i.workspace_id = iv.workspace_id
             AND i.user_id = iv.user_id
            JOIN knowledge_assertions ka
              ON ka.id = mva.assertion_id
             AND ka.workspace_id = mva.workspace_id
             AND ka.user_id = mva.user_id
            JOIN knowledge_source_revisions ksr
              ON ksr.id = ka.source_revision_id
             AND ksr.workspace_id = ka.workspace_id
             AND ksr.user_id = ka.user_id
            WHERE i.workspace_id = $1
              AND i.user_id = $2
              AND i.deleted_at IS NULL
              AND i.lifecycle_status = 'INDEXED'
              AND iv.status = 'INDEXED'
              AND mva.inclusion_status = 'INCLUDED'
              AND ka.deleted_at IS NULL
              AND ksr.deleted_at IS NULL
              AND ($3::uuid IS NULL OR (i.id, ka.id) > ($3::uuid, $4::uuid))
            ORDER BY i.id ASC, ka.id ASC
            LIMIT $5;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                cursor_item_id,
                cursor_assertion_id,
                clamped_limit + 1,
            )
            has_more = len(rows) > clamped_limit
            page_rows = [dict(row) for row in rows[:clamped_limit]]
            next_cursor: str | None = None
            if has_more and page_rows:
                last = page_rows[-1]
                next_cursor = f"{last['item_id']}:{last['assertion_id']}"
            return page_rows, next_cursor
