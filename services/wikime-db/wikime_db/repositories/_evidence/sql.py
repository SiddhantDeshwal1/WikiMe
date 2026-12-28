"""Shared SQL fragments, query builders, and row mappers for evidence repositories."""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from typing import Any

import asyncpg

from wikime_db.repositories._base import decode_jsonb
from wikime_db.tags import normalize_tags

_LEGACY_BACKFILL_UUID_NAMESPACE = uuid.UUID("8f5c7e92-31b4-4d6e-9a21-6c8b0e4f7219")

def _row_to_source_revision(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["metadata"] = decode_jsonb(data.get("metadata"), default={})
    return data


def _row_to_block(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["heading_path"] = decode_jsonb(data.get("heading_path"), default=[])
    return data


def _row_to_assertion(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    for field_name, fallback in (
        ("conditions", []),
        ("quantities_and_units", []),
        ("verification_issues", []),
        ("manifest_json", {}),
    ):
        data[field_name] = decode_jsonb(data.get(field_name), default=fallback)
    return data


def _row_to_relationship(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["evidence_assertion_ids"] = decode_jsonb(
        data.get("evidence_assertion_ids"), default=[]
    )
    return data


def _row_to_build(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["manifest_json"] = decode_jsonb(data.get("manifest_json"), default={})
    return data


def _row_to_chunk(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    for field_name, fallback in (
        ("section_heading_path", []),
        ("source_spans", []),
    ):
        data[field_name] = decode_jsonb(data.get(field_name), default=fallback)
    return data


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


_WEBSEARCH_NOISE_RE = re.compile(r'["()\[\]{}<>]+')
_EDGE_PUNCT_STRIP = "\"'.,!?;:+-*"

_V2_SOURCE_FILENAME_SQL = """
    COALESCE(
        NULLIF(ksr.metadata->>'original_filename', ''),
        NULLIF(ksr.metadata->>'filename', ''),
        (
            SELECT us.original_filename
            FROM upload_sources us
            WHERE us.ingest_id = ksr.ingest_id
              AND us.workspace_id = ksr.workspace_id
              AND us.user_id = ksr.user_id
              AND us.deleted_at IS NULL
              AND us.original_filename IS NOT NULL
            ORDER BY us.created_at ASC
            LIMIT 1
        )
    )
"""

_V2_SOURCE_URL_SQL = """
    COALESCE(
        NULLIF(ksr.metadata->>'canonical_url', ''),
        NULLIF(ksr.metadata->>'source_url', ''),
        i.canonical_url
    )
"""

_V2_ACTIVE_CHUNK_JOINS = """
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
"""

_V2_ACTIVE_CHUNK_WHERE = """
    kc.workspace_id = $1
      AND kc.user_id = $2
      AND b.state = 'ACTIVE'
      AND i.active_knowledge_build_id = b.id
      AND b.item_version_id = i.current_version_id
      AND kc.item_version_id = i.current_version_id
      AND i.deleted_at IS NULL
      AND i.lifecycle_status = 'INDEXED'
      AND ksr.deleted_at IS NULL
      AND EXISTS (
          SELECT 1
          FROM workspace_members wm
          WHERE wm.workspace_id = kc.workspace_id
            AND wm.user_id = kc.user_id
      )
"""


def _build_v2_active_chunk_where(gen_param: int | None = None) -> str:
    """Return legacy active-chunk WHERE or generation-manifest-scoped WHERE."""
    if gen_param is None:
        return _V2_ACTIVE_CHUNK_WHERE
    return f"""
    kc.workspace_id = $1
      AND kc.user_id = $2
      AND b.state IN ('VALIDATED', 'ACTIVE')
      AND EXISTS (
          SELECT 1
          FROM knowledge_generation_builds kgb
          WHERE kgb.generation_id = ${gen_param}
            AND kgb.build_id = b.id
            AND kgb.workspace_id = $1
            AND kgb.user_id = $2
            AND kgb.is_active = TRUE
      )
      AND i.deleted_at IS NULL
      AND i.lifecycle_status = 'INDEXED'
      AND ksr.deleted_at IS NULL
      AND EXISTS (
          SELECT 1
          FROM workspace_members wm
          WHERE wm.workspace_id = kc.workspace_id
            AND wm.user_id = kc.user_id
      )
"""

# Optional canonical tag requirement (AND semantics). Tags live in PostgreSQL; any vector payload is only a hint.
_V2_REQUIRED_TAGS_SQL = """
      AND (
          cardinality(${n}::text[]) = 0
          OR EXISTS (
              SELECT 1
              FROM knowledge_item_tags kit
              WHERE kit.item_id = kc.item_id
                AND kit.workspace_id = kc.workspace_id
                AND kit.user_id = kc.user_id
                AND kit.tags @> ${n}::text[]
          )
      )
"""


def _normalize_required_tags(required_tags: Sequence[str] | None) -> list[str]:
    """Normalize a caller tag filter with the same rules used for canonical tag storage."""
    if not required_tags:
        return []
    return normalize_tags(required_tags)


def _build_relaxed_or_query_text(query_text: str) -> str:
    """Extract sanitized tokens joined with ` OR ` for relaxed websearch_to_tsquery matching."""
    if not isinstance(query_text, str):
        return ""
    normalized = _WEBSEARCH_NOISE_RE.sub(" ", query_text)
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in normalized.split():
        cleaned = raw.strip(_EDGE_PUNCT_STRIP)
        if not cleaned:
            continue
        folded = cleaned.casefold()
        if folded == "or" or folded in seen:
            continue
        seen.add(folded)
        tokens.append(cleaned)
        if len(tokens) >= 24:
            break
    return " OR ".join(tokens)


def _escape_ilike(term: str) -> str:
    """Escape LIKE/ILIKE metacharacters using backslash as the SQL ESCAPE char."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _weighted_chunk_rank_sql(
    *,
    strict_simple_col: str = "qt.strict_simple",
    strict_english_col: str = "qt.strict_english",
    or_simple_col: str = "qt.or_simple",
    or_english_col: str = "qt.or_english",
) -> str:
    return f"""
        (
            (CASE WHEN {strict_simple_col} <> ''::tsquery AND kc.tsv_simple @@ {strict_simple_col}
                  THEN ts_rank_cd(kc.tsv_simple, {strict_simple_col}) ELSE 0.0 END) * 2.0
            + (CASE WHEN {strict_english_col} <> ''::tsquery AND kc.tsv_english @@ {strict_english_col}
                    THEN ts_rank_cd(kc.tsv_english, {strict_english_col}) ELSE 0.0 END) * 1.5
            + (CASE WHEN {or_simple_col} <> ''::tsquery AND kc.tsv_simple @@ {or_simple_col}
                    THEN ts_rank_cd(kc.tsv_simple, {or_simple_col}) ELSE 0.0 END) * 1.0
            + (CASE WHEN {or_english_col} <> ''::tsquery AND kc.tsv_english @@ {or_english_col}
                    THEN ts_rank_cd(kc.tsv_english, {or_english_col}) ELSE 0.0 END) * 0.8
        )::float8
    """
