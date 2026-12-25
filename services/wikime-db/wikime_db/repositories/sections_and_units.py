"""Repositories for canonical knowledge_sections, section summaries, and knowledge_units."""

from __future__ import annotations

import contextlib
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import asyncpg

from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)

ACTIVE_UNIT_PUBLICATION_STATES: tuple[str, ...] = (
    "AUTO_PUBLISHED",
    "USER_CONFIRMED",
)

VALID_UNIT_REVIEW_DECISIONS: frozenset[str] = frozenset(
    {"confirm", "reject", "mark_not_personal", "edit_correction"}
)

VALID_UNIT_BULK_STATES: frozenset[str] = frozenset({"DISPUTED", "HISTORICAL"})

VALID_SUBJECT_SCOPES: frozenset[str] = frozenset(
    {"self_personal", "third_party", "general_reference", "unknown"}
)

VALID_EPISTEMIC_STATUSES: frozenset[str] = frozenset(
    {
        "planned",
        "completed",
        "suggested",
        "quoted",
        "active",
        "struck_through",
        "disputed",
        "historical",
        "unknown",
    }
)

_FTS_TERM_RE = re.compile(r"[^\w]+", re.UNICODE)


def _build_or_fts_query(query_text: str) -> str:
    """Build a safe OR-joined websearch query string from tokenized user input."""
    tokens = [tok for tok in _FTS_TERM_RE.split(query_text) if tok]
    if not tokens:
        return query_text.strip()
    deduped = list(dict.fromkeys(tokens))[:16]
    return " OR ".join(deduped)


def _build_active_gate_sql(alias: str | None, gen_param: int | None) -> str:
    """Build either legacy active-build SQL predicates or generation-manifest EXISTS predicates."""
    if gen_param is None:
        lines = [
            "b.state = 'ACTIVE'",
            "AND i.active_knowledge_build_id = b.id",
            "AND b.item_version_id = i.current_version_id",
        ]
        if alias is not None:
            lines.append(f"AND {alias}.item_version_id = i.current_version_id")
        return "\n                  ".join(lines)
    return (
        "b.state IN ('VALIDATED', 'ACTIVE')\n"
        "                  AND EXISTS (\n"
        "                      SELECT 1\n"
        "                      FROM knowledge_generation_builds kgb\n"
        f"                      WHERE kgb.generation_id = ${gen_param}\n"
        "                        AND kgb.build_id = b.id\n"
        "                        AND kgb.workspace_id = $1\n"
        "                        AND kgb.user_id = $2\n"
        "                        AND kgb.is_active = TRUE\n"
        "                  )"
    )


def _row_to_section(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    for field_name in (
        "heading_path",
        "sibling_headings",
        "links_json",
        "strikethrough_json",
        "empty_slots_json",
        "list_items_json",
    ):
        data[field_name] = decode_jsonb(data.get(field_name), default=[])
    return data


def _row_to_section_summary(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["source_spans"] = decode_jsonb(data.get("source_spans"), default=[])
    return data


def _row_to_unit(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    for field_name in ("related_entities", "source_spans"):
        data[field_name] = decode_jsonb(data.get(field_name), default=[])
    if isinstance(data.get("confidence"), Decimal):
        data["confidence"] = float(data["confidence"])
    return data


def _validate_span_list(spans: Any) -> list[str]:
    """Return error descriptions for any invalid span dict inside a JSONB span list."""
    decoded = decode_jsonb(spans, default=[])
    if not isinstance(decoded, list):
        return ["span list is not an array"]
    errors: list[str] = []
    for idx, span in enumerate(decoded):
        if not isinstance(span, Mapping):
            continue
        char_start = span.get("char_start")
        char_end = span.get("char_end")
        if (
            isinstance(char_start, int)
            and not isinstance(char_start, bool)
            and isinstance(char_end, int)
            and not isinstance(char_end, bool)
            and (char_start < 0 or char_start >= char_end)
        ):
            errors.append(
                f"span[{idx}] invalid char range ({char_start}, {char_end})"
            )
        line_start = span.get("line_start")
        line_end = span.get("line_end")
        if (
            isinstance(line_start, int)
            and not isinstance(line_start, bool)
            and isinstance(line_end, int)
            and not isinstance(line_end, bool)
            and (line_start < 1 or line_start > line_end)
        ):
            errors.append(
                f"span[{idx}] invalid line range ({line_start}, {line_end})"
            )
    return errors


class KnowledgeSectionsRepository:
    """Authoritative tenant-scoped repository for knowledge_sections and retrieval-only summaries."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def insert_build_sections(
        self,
        build_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        sections: Sequence[Mapping[str, Any]],
        *,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Insert build-scoped sections preserving parent_section_id order, line ranges, and JSONB metadata."""
        if not sections:
            return []

        bid = as_uuid(build_id)
        iid = as_uuid(item_id)
        ivid = as_uuid(item_version_id)
        srid = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        ordered = sorted(sections, key=lambda s: int(s["section_order"]))

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                inserted: list[dict[str, Any]] = []
                id_by_order: dict[int, uuid.UUID] = {}
                for sec in ordered:
                    sec_order = int(sec["section_order"])
                    explicit_id = as_uuid(sec["id"]) if sec.get("id") is not None else uuid.uuid4()
                    parent_id = (
                        as_uuid(sec["parent_section_id"])
                        if sec.get("parent_section_id") is not None
                        else None
                    )
                    if parent_id is None and sec.get("parent_section_order") is not None:
                        parent_order = int(sec["parent_section_order"])
                        if parent_order not in id_by_order:
                            raise ValueError(
                                f"parent_section_order {parent_order} must precede section_order {sec_order}."
                            )
                        parent_id = id_by_order[parent_order]

                    heading_path = sec.get("heading_path", [])
                    sibling_headings = sec.get("sibling_headings", [])
                    links = sec.get("links_json", sec.get("links", []))
                    strikethrough = sec.get(
                        "strikethrough_json", sec.get("strikethrough", [])
                    )
                    empty_slots = sec.get(
                        "empty_slots_json", sec.get("empty_slots", [])
                    )
                    list_items = sec.get("list_items_json", sec.get("list_items", []))

                    row = await db.fetchrow(
                        """
                        INSERT INTO knowledge_sections (
                            id, build_id, item_id, item_version_id, source_revision_id,
                            workspace_id, user_id, parent_section_id, section_order,
                            heading_path, sibling_headings, heading_display,
                            char_start, char_end, line_start, line_end,
                            exact_text, block_count, is_link_only,
                            links_json, strikethrough_json, empty_slots_json, list_items_json
                        )
                        VALUES (
                            $1, $2, $3, $4, $5,
                            $6, $7, $8, $9,
                            $10::jsonb, $11::jsonb, $12,
                            $13, $14, $15, $16,
                            $17, $18, $19,
                            $20::jsonb, $21::jsonb, $22::jsonb, $23::jsonb
                        )
                        RETURNING *;
                        """,
                        explicit_id,
                        bid,
                        iid,
                        ivid,
                        srid,
                        ws_id,
                        uid,
                        parent_id,
                        sec_order,
                        encode_jsonb(list(heading_path), default=[]),
                        encode_jsonb(list(sibling_headings), default=[]),
                        str(sec.get("heading_display", "")),
                        int(sec["char_start"]),
                        int(sec["char_end"]),
                        int(sec["line_start"]) if sec.get("line_start") is not None else None,
                        int(sec["line_end"]) if sec.get("line_end") is not None else None,
                        str(sec["exact_text"]),
                        int(sec.get("block_count", 0)),
                        bool(sec.get("is_link_only", False)),
                        encode_jsonb(list(links), default=[]),
                        encode_jsonb(list(strikethrough), default=[]),
                        encode_jsonb(list(empty_slots), default=[]),
                        encode_jsonb(list(list_items), default=[]),
                    )
                    assert row is not None
                    id_by_order[sec_order] = row["id"]
                    inserted.append(_row_to_section(row))
                return inserted

    async def search_active_sections_by_heading_fts(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        *,
        limit: int = 20,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Dual simple/english heading FTS restricted strictly to active, non-deleted, tenant-owned builds."""
        cleaned = (query_text or "").strip()
        if not cleaned:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        or_query = _build_or_fts_query(cleaned)
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_gate = _build_active_gate_sql("ks", 6 if gen_id is not None else None)
        params: list[Any] = [ws_id, uid, cleaned, or_query, max(1, int(limit))]
        if gen_id is not None:
            params.append(gen_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                f"""
                WITH qt AS (
                    SELECT
                        websearch_to_tsquery('simple', $3::text) AS strict_simple,
                        websearch_to_tsquery('english', $3::text) AS strict_english,
                        websearch_to_tsquery('simple', $4::text) AS or_simple,
                        websearch_to_tsquery('english', $4::text) AS or_english
                )
                SELECT
                    ks.*,
                    i.title AS item_title,
                    i.source_kind,
                    (
                        (CASE WHEN qt.strict_simple <> ''::tsquery AND ks.tsv_heading_simple @@ qt.strict_simple
                              THEN ts_rank_cd(ks.tsv_heading_simple, qt.strict_simple) ELSE 0.0 END) * 2.0
                        + (CASE WHEN qt.strict_english <> ''::tsquery AND ks.tsv_heading_english @@ qt.strict_english
                                THEN ts_rank_cd(ks.tsv_heading_english, qt.strict_english) ELSE 0.0 END) * 1.5
                        + (CASE WHEN qt.or_simple <> ''::tsquery AND ks.tsv_heading_simple @@ qt.or_simple
                                THEN ts_rank_cd(ks.tsv_heading_simple, qt.or_simple) ELSE 0.0 END) * 1.0
                        + (CASE WHEN qt.or_english <> ''::tsquery AND ks.tsv_heading_english @@ qt.or_english
                                THEN ts_rank_cd(ks.tsv_heading_english, qt.or_english) ELSE 0.0 END) * 0.8
                    )::float8 AS fts_score
                FROM knowledge_sections ks
                JOIN knowledge_index_builds b
                  ON b.id = ks.build_id
                 AND b.workspace_id = ks.workspace_id
                 AND b.user_id = ks.user_id
                JOIN items i
                  ON i.id = ks.item_id
                 AND i.workspace_id = ks.workspace_id
                 AND i.user_id = ks.user_id
                JOIN item_versions iv
                  ON iv.id = ks.item_version_id
                 AND iv.workspace_id = ks.workspace_id
                 AND iv.user_id = ks.user_id
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ks.source_revision_id
                 AND ksr.workspace_id = ks.workspace_id
                 AND ksr.user_id = ks.user_id
                CROSS JOIN qt
                WHERE ks.workspace_id = $1
                  AND ks.user_id = $2
                  AND {active_gate}
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND ksr.deleted_at IS NULL
                  AND EXISTS (
                      SELECT 1
                      FROM workspace_members wm
                      WHERE wm.workspace_id = ks.workspace_id
                        AND wm.user_id = ks.user_id
                  )
                  AND (
                      (qt.strict_simple <> ''::tsquery AND ks.tsv_heading_simple @@ qt.strict_simple)
                      OR (qt.strict_english <> ''::tsquery AND ks.tsv_heading_english @@ qt.strict_english)
                      OR (qt.or_simple <> ''::tsquery AND ks.tsv_heading_simple @@ qt.or_simple)
                      OR (qt.or_english <> ''::tsquery AND ks.tsv_heading_english @@ qt.or_english)
                  )
                ORDER BY fts_score DESC, ks.section_order ASC, ks.id ASC
                LIMIT $5;
                """,
                *params,
            )
            return [_row_to_section(r) for r in rows]

    async def fetch_active_sections_by_ids(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        section_ids: Sequence[uuid.UUID | str],
        *,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Authoritatively batch-fetch active, non-deleted, tenant-scoped sections by ID."""
        if not section_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ids = [as_uuid(sid) for sid in section_ids]
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_gate = _build_active_gate_sql("ks", 4 if gen_id is not None else None)
        params: list[Any] = [ws_id, uid, ids]
        if gen_id is not None:
            params.append(gen_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                f"""
                SELECT
                    ks.*,
                    i.title AS item_title,
                    i.source_kind
                FROM knowledge_sections ks
                JOIN knowledge_index_builds b
                  ON b.id = ks.build_id
                 AND b.workspace_id = ks.workspace_id
                 AND b.user_id = ks.user_id
                JOIN items i
                  ON i.id = ks.item_id
                 AND i.workspace_id = ks.workspace_id
                 AND i.user_id = ks.user_id
                JOIN item_versions iv
                  ON iv.id = ks.item_version_id
                 AND iv.workspace_id = ks.workspace_id
                 AND iv.user_id = ks.user_id
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ks.source_revision_id
                 AND ksr.workspace_id = ks.workspace_id
                 AND ksr.user_id = ks.user_id
                WHERE ks.workspace_id = $1
                  AND ks.user_id = $2
                  AND ks.id = ANY($3::uuid[])
                  AND {active_gate}
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND ksr.deleted_at IS NULL
                  AND EXISTS (
                      SELECT 1
                      FROM workspace_members wm
                      WHERE wm.workspace_id = ks.workspace_id
                        AND wm.user_id = ks.user_id
                  )
                ORDER BY ks.section_order ASC, ks.id ASC;
                """,
                *params,
            )
            return [_row_to_section(r) for r in rows]

    async def search_section_summaries_fts(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        *,
        limit: int = 20,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Dual simple/english FTS over retrieval-only section summaries (is_retrieval_aid=TRUE)."""
        cleaned = (query_text or "").strip()
        if not cleaned:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        or_query = _build_or_fts_query(cleaned)
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_gate = _build_active_gate_sql(None, 6 if gen_id is not None else None)
        params: list[Any] = [ws_id, uid, cleaned, or_query, max(1, int(limit))]
        if gen_id is not None:
            params.append(gen_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                f"""
                WITH qt AS (
                    SELECT
                        websearch_to_tsquery('simple', $3::text) AS strict_simple,
                        websearch_to_tsquery('english', $3::text) AS strict_english,
                        websearch_to_tsquery('simple', $4::text) AS or_simple,
                        websearch_to_tsquery('english', $4::text) AS or_english
                ),
                docs AS (
                    SELECT
                        kss.id,
                        kss.section_id,
                        kss.item_id,
                        kss.summary_text,
                        kss.source_spans,
                        kss.created_at,
                        to_tsvector('simple', COALESCE(kss.summary_text, '')) AS tsv_simple,
                        to_tsvector('english', COALESCE(kss.summary_text, '')) AS tsv_english
                    FROM knowledge_section_summaries kss
                    JOIN knowledge_index_builds b
                      ON b.id = kss.build_id
                     AND b.workspace_id = kss.workspace_id
                     AND b.user_id = kss.user_id
                    JOIN items i
                      ON i.id = kss.item_id
                     AND i.workspace_id = kss.workspace_id
                     AND i.user_id = kss.user_id
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = kss.source_revision_id
                     AND ksr.workspace_id = kss.workspace_id
                     AND ksr.user_id = kss.user_id
                    WHERE kss.workspace_id = $1
                      AND kss.user_id = $2
                      AND kss.is_retrieval_aid = TRUE
                      AND {active_gate}
                      AND i.deleted_at IS NULL
                      AND i.lifecycle_status = 'INDEXED'
                      AND ksr.deleted_at IS NULL
                      AND EXISTS (
                          SELECT 1
                          FROM workspace_members wm
                          WHERE wm.workspace_id = kss.workspace_id
                            AND wm.user_id = kss.user_id
                      )
                )
                SELECT
                    docs.section_id,
                    docs.item_id,
                    docs.summary_text,
                    docs.source_spans,
                    (
                        (CASE WHEN qt.strict_simple <> ''::tsquery AND docs.tsv_simple @@ qt.strict_simple
                              THEN ts_rank_cd(docs.tsv_simple, qt.strict_simple) ELSE 0.0 END) * 2.0
                        + (CASE WHEN qt.strict_english <> ''::tsquery AND docs.tsv_english @@ qt.strict_english
                                THEN ts_rank_cd(docs.tsv_english, qt.strict_english) ELSE 0.0 END) * 1.5
                        + (CASE WHEN qt.or_simple <> ''::tsquery AND docs.tsv_simple @@ qt.or_simple
                                THEN ts_rank_cd(docs.tsv_simple, qt.or_simple) ELSE 0.0 END) * 1.0
                        + (CASE WHEN qt.or_english <> ''::tsquery AND docs.tsv_english @@ qt.or_english
                                THEN ts_rank_cd(docs.tsv_english, qt.or_english) ELSE 0.0 END) * 0.8
                    )::float8 AS fts_score
                FROM docs
                CROSS JOIN qt
                WHERE (
                    (qt.strict_simple <> ''::tsquery AND docs.tsv_simple @@ qt.strict_simple)
                    OR (qt.strict_english <> ''::tsquery AND docs.tsv_english @@ qt.strict_english)
                    OR (qt.or_simple <> ''::tsquery AND docs.tsv_simple @@ qt.or_simple)
                    OR (qt.or_english <> ''::tsquery AND docs.tsv_english @@ qt.or_english)
                )
                ORDER BY fts_score DESC, docs.created_at DESC, docs.id ASC
                LIMIT $5;
                """,
                *params,
            )
            results: list[dict[str, Any]] = []
            for r in rows:
                results.append(
                    {
                        "section_id": r["section_id"],
                        "item_id": r["item_id"],
                        "summary_text": r["summary_text"],
                        "source_spans": decode_jsonb(r["source_spans"], default=[]),
                        "fts_score": float(r["fts_score"] or 0.0),
                    }
                )
            return results

    async def verify_build_parity_pg(
        self,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        *,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Verify all 4 PG parity counts, section-chunk linkage, and span/line invariants."""
        bid = as_uuid(build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            build = await db.fetchrow(
                """
                SELECT
                    expected_section_count,
                    expected_chunk_count,
                    expected_unit_count,
                    expected_identifier_count
                FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                bid,
                ws_id,
                uid,
            )
            if build is None:
                return {
                    "ok": False,
                    "counts": {},
                    "expected": {},
                    "errors": [f"Build {bid} not found for tenant."],
                }

            expected = {
                "sections": int(build["expected_section_count"]),
                "chunks": int(build["expected_chunk_count"]),
                "units": int(build["expected_unit_count"]),
                "identifiers": int(build["expected_identifier_count"]),
            }

            counts_row = await db.fetchrow(
                """
                SELECT
                    (SELECT COUNT(*) FROM knowledge_sections
                     WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3)::int AS sections,
                    (SELECT COUNT(*) FROM knowledge_chunks
                     WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3)::int AS chunks,
                    (SELECT COUNT(*) FROM knowledge_units
                     WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3)::int AS units,
                    (SELECT COUNT(*) FROM knowledge_chunk_identifiers
                     WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3)::int AS identifiers;
                """,
                bid,
                ws_id,
                uid,
            )
            assert counts_row is not None
            counts = {
                "sections": int(counts_row["sections"]),
                "chunks": int(counts_row["chunks"]),
                "units": int(counts_row["units"]),
                "identifiers": int(counts_row["identifiers"]),
            }

            errors: list[str] = []
            for key in ("sections", "chunks", "units", "identifiers"):
                if counts[key] != expected[key]:
                    errors.append(
                        f"{key} count mismatch: expected {expected[key]}, got {counts[key]}"
                    )

            if counts["sections"] > 0 and counts["chunks"] > 0:
                chunkless_count = await db.fetchval(
                    """
                    SELECT COUNT(*)::int
                    FROM knowledge_sections s
                    WHERE s.build_id = $1
                      AND s.workspace_id = $2
                      AND s.user_id = $3
                      AND NOT EXISTS (
                          SELECT 1
                          FROM knowledge_chunks c
                          WHERE c.build_id = $1
                            AND c.workspace_id = $2
                            AND c.user_id = $3
                            AND c.section_id = s.id
                      );
                    """,
                    bid,
                    ws_id,
                    uid,
                )
                if int(chunkless_count or 0) > 0:
                    errors.append(
                        f"Found {int(chunkless_count)} chunkless section(s) in build {bid}."
                    )

            invalid_sec_spans = await db.fetchval(
                """
                SELECT COUNT(*)::int
                FROM knowledge_sections
                WHERE build_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND (
                      char_start < 0
                      OR char_start >= char_end
                      OR (
                          line_start IS NOT NULL
                          AND line_end IS NOT NULL
                          AND (line_start < 1 OR line_start > line_end)
                      )
                  );
                """,
                bid,
                ws_id,
                uid,
            )
            if int(invalid_sec_spans or 0) > 0:
                errors.append(
                    f"Found {int(invalid_sec_spans)} section(s) with invalid char/line spans."
                )

            invalid_chunk_lines = await db.fetchval(
                """
                SELECT COUNT(*)::int
                FROM knowledge_chunks
                WHERE build_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND line_start IS NOT NULL
                  AND line_end IS NOT NULL
                  AND (line_start < 1 OR line_start > line_end);
                """,
                bid,
                ws_id,
                uid,
            )
            if int(invalid_chunk_lines or 0) > 0:
                errors.append(
                    f"Found {int(invalid_chunk_lines)} chunk(s) with invalid line spans."
                )

            invalid_id_spans = await db.fetchval(
                """
                SELECT COUNT(*)::int
                FROM knowledge_chunk_identifiers
                WHERE build_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND (char_start < 0 OR char_start >= char_end);
                """,
                bid,
                ws_id,
                uid,
            )
            if int(invalid_id_spans or 0) > 0:
                errors.append(
                    f"Found {int(invalid_id_spans)} identifier(s) with invalid char spans."
                )

            chunk_span_rows = await db.fetch(
                """
                SELECT id, source_spans
                FROM knowledge_chunks
                WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                bid,
                ws_id,
                uid,
            )
            for row in chunk_span_rows:
                for msg in _validate_span_list(row["source_spans"]):
                    errors.append(f"chunk {row['id']}: {msg}")

            unit_span_rows = await db.fetch(
                """
                SELECT id, source_spans
                FROM knowledge_units
                WHERE build_id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                bid,
                ws_id,
                uid,
            )
            for row in unit_span_rows:
                for msg in _validate_span_list(row["source_spans"]):
                    errors.append(f"unit {row['id']}: {msg}")

            return {
                "ok": len(errors) == 0,
                "counts": counts,
                "expected": expected,
                "errors": errors,
            }

    async def insert_section_summaries(
        self,
        build_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        summaries: Sequence[Mapping[str, Any]],
        *,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Insert retrieval-only section summaries enforcing is_retrieval_aid=True."""
        if not summaries:
            return []

        bid = as_uuid(build_id)
        iid = as_uuid(item_id)
        srid = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                inserted: list[dict[str, Any]] = []
                for item in summaries:
                    if "is_retrieval_aid" in item and item["is_retrieval_aid"] is not True:
                        raise ValueError(
                            "knowledge_section_summaries must have is_retrieval_aid=True."
                        )
                    sec_id = (
                        as_uuid(item["section_id"])
                        if item.get("section_id") is not None
                        else None
                    )
                    q_pid = (
                        as_uuid(item["qdrant_point_id"])
                        if item.get("qdrant_point_id") is not None
                        else None
                    )
                    row = await db.fetchrow(
                        """
                        INSERT INTO knowledge_section_summaries (
                            build_id, item_id, source_revision_id, section_id,
                            workspace_id, user_id, summary_text, source_spans,
                            is_retrieval_aid, qdrant_point_id
                        )
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, TRUE, $9)
                        RETURNING *;
                        """,
                        bid,
                        iid,
                        srid,
                        sec_id,
                        ws_id,
                        uid,
                        str(item["summary_text"]),
                        encode_jsonb(list(item.get("source_spans") or ()), default=[]),
                        q_pid,
                    )
                    assert row is not None
                    inserted.append(_row_to_section_summary(row))
                return inserted


class KnowledgeUnitsRepository:
    """Authoritative tenant-scoped repository for Layer 2 knowledge_units."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def insert_build_units(
        self,
        build_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        units: Sequence[Mapping[str, Any]],
        *,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Insert build-scoped knowledge units preserving strict 4-way temporal NULLs."""
        if not units:
            return []

        bid = as_uuid(build_id)
        iid = as_uuid(item_id)
        ivid = as_uuid(item_version_id)
        srid = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                inserted: list[dict[str, Any]] = []
                for unit in units:
                    exact_text = str(unit["exact_text"])
                    prefix = str(unit.get("contextual_prefix", ""))
                    retrieval_text = unit.get("retrieval_text")
                    if retrieval_text is None:
                        retrieval_text = (
                            f"{prefix}\n{exact_text}".strip() if prefix else exact_text
                        )
                    sec_id = (
                        as_uuid(unit["section_id"])
                        if unit.get("section_id") is not None
                        else None
                    )
                    superseded_by = (
                        as_uuid(unit["superseded_by_unit_id"])
                        if unit.get("superseded_by_unit_id") is not None
                        else None
                    )
                    q_pid = (
                        as_uuid(unit["qdrant_point_id"])
                        if unit.get("qdrant_point_id") is not None
                        else None
                    )
                    explicit_id = (
                        as_uuid(unit["id"]) if unit.get("id") is not None else uuid.uuid4()
                    )

                    # Preserve NULL strictly when temporal fields are unknown.
                    stated_source_date = unit.get("stated_source_date")
                    event_at = unit.get("event_at")
                    due_at = unit.get("due_at")
                    valid_from = unit.get("valid_from")
                    valid_to = unit.get("valid_to")

                    row = await db.fetchrow(
                        """
                        INSERT INTO knowledge_units (
                            id, build_id, item_id, item_version_id, source_revision_id,
                            section_id, workspace_id, user_id,
                            extraction_origin, unit_type, subject, subject_scope,
                            attributed_speaker, epistemic_status,
                            stated_source_date, event_at, due_at, valid_from, valid_to,
                            date_precision, raw_time_expression,
                            exact_text, related_entities, source_spans,
                            confidence, publication_state, review_reason,
                            superseded_by_unit_id, qdrant_point_id,
                            contextual_prefix, retrieval_text
                        )
                        VALUES (
                            $1, $2, $3, $4, $5,
                            $6, $7, $8,
                            $9, $10, $11, $12,
                            $13, $14,
                            $15, $16, $17, $18, $19,
                            $20, $21,
                            $22, $23::jsonb, $24::jsonb,
                            $25, $26, $27,
                            $28, $29,
                            $30, $31
                        )
                        RETURNING *;
                        """,
                        explicit_id,
                        bid,
                        iid,
                        ivid,
                        srid,
                        sec_id,
                        ws_id,
                        uid,
                        str(unit["extraction_origin"]),
                        str(unit["unit_type"]),
                        str(unit.get("subject", "")),
                        str(unit.get("subject_scope", "unknown")),
                        unit.get("attributed_speaker"),
                        str(unit.get("epistemic_status", "unknown")),
                        stated_source_date,
                        event_at,
                        due_at,
                        valid_from,
                        valid_to,
                        str(unit.get("date_precision", "none")),
                        unit.get("raw_time_expression"),
                        exact_text,
                        encode_jsonb(list(unit.get("related_entities") or ()), default=[]),
                        encode_jsonb(list(unit.get("source_spans") or ()), default=[]),
                        unit.get("confidence"),
                        str(unit.get("publication_state", "AUTO_PUBLISHED")),
                        unit.get("review_reason"),
                        superseded_by,
                        q_pid,
                        prefix,
                        str(retrieval_text),
                    )
                    assert row is not None
                    inserted.append(_row_to_unit(row))
                return inserted

    async def list_active_units_for_item(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        *,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List published (AUTO_PUBLISHED/USER_CONFIRMED) units for an item's active build."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT ku.*
                FROM knowledge_units ku
                JOIN knowledge_index_builds b
                  ON b.id = ku.build_id
                 AND b.workspace_id = ku.workspace_id
                 AND b.user_id = ku.user_id
                JOIN items i
                  ON i.id = ku.item_id
                 AND i.workspace_id = ku.workspace_id
                 AND i.user_id = ku.user_id
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ku.source_revision_id
                 AND ksr.workspace_id = ku.workspace_id
                 AND ksr.user_id = ku.user_id
                WHERE ku.workspace_id = $1
                  AND ku.user_id = $2
                  AND ku.item_id = $3
                  AND ku.publication_state = ANY($4::text[])
                  AND b.state = 'ACTIVE'
                  AND i.active_knowledge_build_id = b.id
                  AND b.item_version_id = i.current_version_id
                  AND ku.item_version_id = i.current_version_id
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND ksr.deleted_at IS NULL
                  AND EXISTS (
                      SELECT 1
                      FROM workspace_members wm
                      WHERE wm.workspace_id = ku.workspace_id
                        AND wm.user_id = ku.user_id
                  )
                ORDER BY ku.created_at ASC, ku.id ASC;
                """,
                ws_id,
                uid,
                iid,
                list(ACTIVE_UNIT_PUBLICATION_STATES),
            )
            return [_row_to_unit(r) for r in rows]

    async def list_units_for_draft(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        ingest_id: uuid.UUID | str,
        *,
        publication_state: str | None = None,
        limit: int = 100,
        offset: int = 0,
        conn: asyncpg.Connection | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """List paginated units for an ingest draft across all or one publication state."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ing_id = as_uuid(ingest_id)
        normalized_state = publication_state.strip().upper() if publication_state else None
        if normalized_state == "":
            normalized_state = None
        safe_limit = max(1, int(limit))
        safe_offset = max(0, int(offset))

        async with borrow_conn(self._pool, conn) as db:
            draft = await db.fetchrow(
                """
                SELECT id, source_revision_id, item_id
                FROM ingest_drafts
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3;
                """,
                ing_id,
                ws_id,
                uid,
            )
            if draft is None:
                return [], 0

            source_revision_id = draft["source_revision_id"]
            item_id = draft["item_id"]

            if source_revision_id is not None:
                scope_sql = "ku.source_revision_id = $3"
                scope_param: Any = source_revision_id
            elif item_id is not None:
                scope_sql = "ku.item_id = $3"
                scope_param = item_id
            else:
                scope_sql = (
                    "EXISTS ("
                    "SELECT 1 FROM knowledge_source_revisions ksr "
                    "WHERE ksr.id = ku.source_revision_id "
                    "AND ksr.workspace_id = ku.workspace_id "
                    "AND ksr.user_id = ku.user_id "
                    "AND ksr.ingest_id = $3"
                    ")"
                )
                scope_param = ing_id

            total = int(
                await db.fetchval(
                    f"""
                    SELECT COUNT(*)
                    FROM knowledge_units ku
                    WHERE ku.workspace_id = $1
                      AND ku.user_id = $2
                      AND {scope_sql}
                      AND ($4::text IS NULL OR ku.publication_state = $4);
                    """,
                    ws_id,
                    uid,
                    scope_param,
                    normalized_state,
                )
                or 0
            )
            if total == 0:
                return [], 0

            rows = await db.fetch(
                f"""
                SELECT ku.*
                FROM knowledge_units ku
                WHERE ku.workspace_id = $1
                  AND ku.user_id = $2
                  AND {scope_sql}
                  AND ($4::text IS NULL OR ku.publication_state = $4)
                ORDER BY ku.created_at ASC, ku.id ASC
                LIMIT $5 OFFSET $6;
                """,
                ws_id,
                uid,
                scope_param,
                normalized_state,
                safe_limit,
                safe_offset,
            )
            return [_row_to_unit(r) for r in rows], total

    async def list_review_pending_units(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        *,
        item_id: uuid.UUID | str | None = None,
        ingest_id: uuid.UUID | str | None = None,
        limit: int = 100,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List NEEDS_REVIEW units for a tenant, optionally scoped by item_id or ingest_id."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id) if item_id is not None else None
        ing_id = as_uuid(ingest_id) if ingest_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT ku.*
                FROM knowledge_units ku
                LEFT JOIN knowledge_source_revisions ksr
                  ON ksr.id = ku.source_revision_id
                 AND ksr.workspace_id = ku.workspace_id
                 AND ksr.user_id = ku.user_id
                WHERE ku.workspace_id = $1
                  AND ku.user_id = $2
                  AND ku.publication_state = 'NEEDS_REVIEW'
                  AND ($3::uuid IS NULL OR ku.item_id = $3)
                  AND ($4::uuid IS NULL OR ksr.ingest_id = $4)
                ORDER BY ku.created_at DESC, ku.id ASC
                LIMIT $5;
                """,
                ws_id,
                uid,
                iid,
                ing_id,
                max(1, int(limit)),
            )
            return [_row_to_unit(r) for r in rows]

    async def decide_unit_review(
        self,
        unit_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        decision: str,
        *,
        correction_text: str | None = None,
        subject_scope: str | None = None,
        epistemic_status: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Apply a non-destructive human review decision to a knowledge unit."""
        if decision not in VALID_UNIT_REVIEW_DECISIONS:
            raise ValueError(f"Unsupported unit review decision: {decision}")
        if subject_scope is not None and subject_scope not in VALID_SUBJECT_SCOPES:
            raise ValueError(f"Invalid subject_scope: {subject_scope}")
        if epistemic_status is not None and epistemic_status not in VALID_EPISTEMIC_STATUSES:
            raise ValueError(f"Invalid epistemic_status: {epistemic_status}")

        cleaned_correction: str | None = None
        if decision == "edit_correction":
            cleaned_correction = (correction_text or "").strip()
            if not cleaned_correction:
                raise ValueError(
                    "correction_text is required for edit_correction decision."
                )

        uid_pk = as_uuid(unit_id)
        ws_id = as_uuid(workspace_id)
        user_uuid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                existing = await db.fetchrow(
                    """
                    SELECT * FROM knowledge_units
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                    FOR UPDATE;
                    """,
                    uid_pk,
                    ws_id,
                    user_uuid,
                )
                if existing is None:
                    return None

                if decision == "confirm":
                    row = await db.fetchrow(
                        """
                        UPDATE knowledge_units
                        SET publication_state = 'USER_CONFIRMED',
                            subject_scope = COALESCE($4, subject_scope),
                            epistemic_status = COALESCE($5, epistemic_status),
                            updated_at = $6
                        WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                        RETURNING *;
                        """,
                        uid_pk,
                        ws_id,
                        user_uuid,
                        subject_scope,
                        epistemic_status,
                        ts,
                    )
                    assert row is not None
                    return _row_to_unit(row)

                if decision == "reject":
                    row = await db.fetchrow(
                        """
                        UPDATE knowledge_units
                        SET publication_state = 'REJECTED',
                            subject_scope = COALESCE($4, subject_scope),
                            epistemic_status = COALESCE($5, epistemic_status),
                            updated_at = $6
                        WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                        RETURNING *;
                        """,
                        uid_pk,
                        ws_id,
                        user_uuid,
                        subject_scope,
                        epistemic_status,
                        ts,
                    )
                    assert row is not None
                    return _row_to_unit(row)

                if decision == "mark_not_personal":
                    row = await db.fetchrow(
                        """
                        UPDATE knowledge_units
                        SET subject_scope = COALESCE($4, 'third_party'),
                            publication_state = 'USER_CONFIRMED',
                            epistemic_status = COALESCE($5, epistemic_status),
                            updated_at = $6
                        WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                        RETURNING *;
                        """,
                        uid_pk,
                        ws_id,
                        user_uuid,
                        subject_scope,
                        epistemic_status,
                        ts,
                    )
                    assert row is not None
                    return _row_to_unit(row)

                # edit_correction: non-destructive supersession
                assert cleaned_correction is not None
                prefix = str(existing["contextual_prefix"] or "")
                new_retrieval_text = (
                    f"{prefix}\n{cleaned_correction}".strip()
                    if prefix
                    else cleaned_correction
                )
                new_row = await db.fetchrow(
                    """
                    INSERT INTO knowledge_units (
                        build_id, item_id, item_version_id, source_revision_id,
                        section_id, workspace_id, user_id,
                        extraction_origin, unit_type, subject, subject_scope,
                        attributed_speaker, epistemic_status,
                        stated_source_date, event_at, due_at, valid_from, valid_to,
                        date_precision, raw_time_expression,
                        exact_text, related_entities, source_spans,
                        confidence, publication_state, review_reason,
                        contextual_prefix, retrieval_text,
                        created_at, updated_at
                    )
                    VALUES (
                        $1, $2, $3, $4,
                        $5, $6, $7,
                        'user_correction', $8, $9, $10,
                        $11, $12,
                        $13, $14, $15, $16, NULL,
                        $17, $18,
                        $19, $20::jsonb, $21::jsonb,
                        1.0, 'USER_CONFIRMED', NULL,
                        $22, $23,
                        $24, $24
                    )
                    RETURNING *;
                    """,
                    existing["build_id"],
                    existing["item_id"],
                    existing["item_version_id"],
                    existing["source_revision_id"],
                    existing["section_id"],
                    ws_id,
                    user_uuid,
                    existing["unit_type"],
                    existing["subject"],
                    subject_scope or existing["subject_scope"],
                    existing["attributed_speaker"],
                    epistemic_status or existing["epistemic_status"],
                    existing["stated_source_date"],
                    existing["event_at"],
                    existing["due_at"],
                    existing["valid_from"],
                    existing["date_precision"],
                    existing["raw_time_expression"],
                    cleaned_correction,
                    encode_jsonb(
                        decode_jsonb(existing["related_entities"], default=[]),
                        default=[],
                    ),
                    encode_jsonb(
                        decode_jsonb(existing["source_spans"], default=[]),
                        default=[],
                    ),
                    prefix,
                    new_retrieval_text,
                    ts,
                )
                assert new_row is not None

                await db.execute(
                    """
                    UPDATE knowledge_units
                    SET publication_state = 'HISTORICAL',
                        valid_to = $4,
                        superseded_by_unit_id = $5,
                        updated_at = $4
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                    """,
                    uid_pk,
                    ws_id,
                    user_uuid,
                    ts,
                    new_row["id"],
                )
                result = _row_to_unit(new_row)
                result["superseded_unit_id"] = uid_pk
                return result

    async def mark_units_disputed_or_historical(
        self,
        unit_ids: Sequence[uuid.UUID | str],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        *,
        new_state: str,
        valid_to: datetime | None = None,
        superseded_by_unit_id: uuid.UUID | str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> int:
        """Non-destructively transition tenant-scoped units to DISPUTED or HISTORICAL."""
        if new_state not in VALID_UNIT_BULK_STATES:
            raise ValueError(
                f"new_state must be one of {sorted(VALID_UNIT_BULK_STATES)}, got {new_state}"
            )
        if not unit_ids:
            return 0

        ids = [as_uuid(u) for u in unit_ids]
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        sup_id = (
            as_uuid(superseded_by_unit_id)
            if superseded_by_unit_id is not None
            else None
        )
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                UPDATE knowledge_units
                SET publication_state = $4,
                    valid_to = COALESCE($5, valid_to),
                    superseded_by_unit_id = COALESCE($6, superseded_by_unit_id),
                    updated_at = $7
                WHERE id = ANY($1::uuid[])
                  AND workspace_id = $2
                  AND user_id = $3
                RETURNING id;
                """,
                ids,
                ws_id,
                uid,
                new_state,
                valid_to,
                sup_id,
                ts,
            )
            return len(rows)

    async def search_active_units_fts(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        *,
        limit: int = 20,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Dual simple/english FTS over AUTO_PUBLISHED/USER_CONFIRMED units on active builds."""
        cleaned = (query_text or "").strip()
        if not cleaned:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        or_query = _build_or_fts_query(cleaned)
        gen_id = as_uuid(generation_id) if generation_id is not None else None
        active_gate = _build_active_gate_sql("ku", 7 if gen_id is not None else None)
        params: list[Any] = [
            ws_id,
            uid,
            cleaned,
            or_query,
            list(ACTIVE_UNIT_PUBLICATION_STATES),
            max(1, int(limit)),
        ]
        if gen_id is not None:
            params.append(gen_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                f"""
                WITH qt AS (
                    SELECT
                        websearch_to_tsquery('simple', $3::text) AS strict_simple,
                        websearch_to_tsquery('english', $3::text) AS strict_english,
                        websearch_to_tsquery('simple', $4::text) AS or_simple,
                        websearch_to_tsquery('english', $4::text) AS or_english
                )
                SELECT
                    ku.*,
                    i.title AS item_title,
                    i.source_kind,
                    (
                        (CASE WHEN qt.strict_simple <> ''::tsquery AND ku.tsv_simple @@ qt.strict_simple
                              THEN ts_rank_cd(ku.tsv_simple, qt.strict_simple) ELSE 0.0 END) * 2.0
                        + (CASE WHEN qt.strict_english <> ''::tsquery AND ku.tsv_english @@ qt.strict_english
                                THEN ts_rank_cd(ku.tsv_english, qt.strict_english) ELSE 0.0 END) * 1.5
                        + (CASE WHEN qt.or_simple <> ''::tsquery AND ku.tsv_simple @@ qt.or_simple
                                THEN ts_rank_cd(ku.tsv_simple, qt.or_simple) ELSE 0.0 END) * 1.0
                        + (CASE WHEN qt.or_english <> ''::tsquery AND ku.tsv_english @@ qt.or_english
                                THEN ts_rank_cd(ku.tsv_english, qt.or_english) ELSE 0.0 END) * 0.8
                    )::float8 AS fts_score
                FROM knowledge_units ku
                JOIN knowledge_index_builds b
                  ON b.id = ku.build_id
                 AND b.workspace_id = ku.workspace_id
                 AND b.user_id = ku.user_id
                JOIN items i
                  ON i.id = ku.item_id
                 AND i.workspace_id = ku.workspace_id
                 AND i.user_id = ku.user_id
                JOIN item_versions iv
                  ON iv.id = ku.item_version_id
                 AND iv.workspace_id = ku.workspace_id
                 AND iv.user_id = ku.user_id
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ku.source_revision_id
                 AND ksr.workspace_id = ku.workspace_id
                 AND ksr.user_id = ku.user_id
                CROSS JOIN qt
                WHERE ku.workspace_id = $1
                  AND ku.user_id = $2
                  AND ku.publication_state = ANY($5::text[])
                  AND {active_gate}
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND ksr.deleted_at IS NULL
                  AND EXISTS (
                      SELECT 1
                      FROM workspace_members wm
                      WHERE wm.workspace_id = ku.workspace_id
                        AND wm.user_id = ku.user_id
                  )
                  AND (
                      (qt.strict_simple <> ''::tsquery AND ku.tsv_simple @@ qt.strict_simple)
                      OR (qt.strict_english <> ''::tsquery AND ku.tsv_english @@ qt.strict_english)
                      OR (qt.or_simple <> ''::tsquery AND ku.tsv_simple @@ qt.or_simple)
                      OR (qt.or_english <> ''::tsquery AND ku.tsv_english @@ qt.or_english)
                  )
                ORDER BY fts_score DESC, ku.created_at DESC, ku.id ASC
                LIMIT $6;
                """,
                *params,
            )
            return [_row_to_unit(r) for r in rows]
