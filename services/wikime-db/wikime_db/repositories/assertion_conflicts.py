"""Repository for v2 assertion conflict candidate retrieval and relationship persistence."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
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

VALID_RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    {
        "DUPLICATE",
        "COMPLEMENTARY",
        "CONTRADICTORY",
        "TEMPORAL_CHANGE",
        "UNRELATED",
        "UNCERTAIN",
        "SUPERSEDES",
    }
)

VALID_MATCH_ROUTES: frozenset[str] = frozenset(
    {
        "exact_hash",
        "identifier",
        "lexical_assertion",
        "lexical_chunk",
        "dense_item",
    }
)

DEFAULT_SIMILARITY_LABEL = "semantic_similarity_not_truth"
SIMILARITY_DISCLAIMER = (
    "Similarity score indicates semantic/lexical closeness, "
    "never percent truth or percent duplicate."
)

_RELATIONSHIP_TO_MATCH_KIND: dict[str, str] = {
    "CONTRADICTORY": "ASSERTION_CONTRADICTION",
    "DUPLICATE": "ASSERTION_DUPLICATE",
    "TEMPORAL_CHANGE": "ASSERTION_TEMPORAL_CHANGE",
    "COMPLEMENTARY": "ASSERTION_COMPLEMENTARY",
    "SUPERSEDES": "ASSERTION_SUPERSEDES",
    "UNCERTAIN": "ASSERTION_UNCERTAIN",
    "UNRELATED": "ASSERTION_UNRELATED",
}

_ENGLISH_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)

_LEXICAL_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

_CANDIDATE_SELECT_COLUMNS = """
    ka.id AS assertion_id,
    ka.source_revision_id,
    i.id AS item_id,
    i.current_version_id AS item_version_id,
    i.title AS item_title,
    ka.assertion_kind,
    ka.assertion_text,
    ka.subject,
    ka.relation,
    ka.value,
    ka.polarity,
    ka.conditions,
    ka.quantities_and_units,
    ka.attribution,
    ka.explicit_time,
    ksr.exact_sha256,
    i.updated_at AS item_updated_at,
    ka.created_at AS assertion_created_at
"""

_CANDIDATE_ACTIVE_JOINS = """
FROM items i
JOIN memory_version_assertions mva
  ON mva.item_version_id = i.current_version_id
 AND mva.workspace_id = i.workspace_id
 AND mva.user_id = i.user_id
JOIN knowledge_assertions ka
  ON ka.id = mva.assertion_id
 AND ka.workspace_id = mva.workspace_id
 AND ka.user_id = mva.user_id
JOIN knowledge_source_revisions ksr
  ON ksr.id = ka.source_revision_id
 AND ksr.workspace_id = ka.workspace_id
 AND ksr.user_id = ka.user_id
"""

_CANDIDATE_ACTIVE_WHERE = """
WHERE i.workspace_id = $1
  AND i.user_id = $2
  AND i.deleted_at IS NULL
  AND i.lifecycle_status = 'INDEXED'
  AND i.current_version_id IS NOT NULL
  AND mva.inclusion_status = 'INCLUDED'
  AND ka.verification_status = 'SUPPORTED'
  AND ka.deleted_at IS NULL
  AND ksr.deleted_at IS NULL
  AND (cardinality($3::uuid[]) = 0 OR NOT (i.id = ANY($3::uuid[])))
"""


@asynccontextmanager
async def _in_tx(db: asyncpg.Connection) -> AsyncIterator[asyncpg.Connection]:
    if db.is_in_transaction():
        yield db
        return
    async with db.transaction():
        yield db


def _normalize_uuids(values: Sequence[uuid.UUID | str]) -> list[uuid.UUID]:
    return list(dict.fromkeys(as_uuid(v) for v in values))


def _normalize_strings(values: Sequence[str]) -> list[str]:
    seen: dict[str, None] = {}
    for val in values:
        if isinstance(val, str):
            stripped = val.strip()
            if stripped:
                seen.setdefault(stripped, None)
    return list(seen)


def _build_relaxed_english_or_query(query_text: str) -> str | None:
    """Build a safe `OR` websearch query for multi-term claims when exact AND misses."""
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in _LEXICAL_TOKEN_RE.findall(query_text):
        folded = raw.casefold()
        if folded in _ENGLISH_STOPWORDS or folded in seen:
            continue
        seen.add(folded)
        tokens.append(raw)
        if len(tokens) >= 16:
            break
    if len(tokens) < 3:
        return None
    return " OR ".join(tokens)


def _row_to_candidate(
    row: asyncpg.Record, *, matched_route_override: str | None = None
) -> dict[str, Any]:
    data = dict(row)
    data.pop("item_updated_at", None)
    data.pop("assertion_created_at", None)
    data["conditions"] = decode_jsonb(data.get("conditions"), default=[])
    data["quantities_and_units"] = decode_jsonb(
        data.get("quantities_and_units"), default=[]
    )
    if matched_route_override is not None:
        data["matched_route"] = matched_route_override
    data["evidence_excerpts"] = []
    return data


def _row_to_relationship(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["evidence_assertion_ids"] = decode_jsonb(
        data.get("evidence_assertion_ids"), default=[]
    )
    return data


def _row_to_conflict(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["claim_comparison"] = decode_jsonb(data.get("claim_comparison"), default={})
    return data


class AssertionConflictRepository:
    """Tenant-scoped retrieval of active candidate assertions and relationship persistence."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def _attach_evidence_excerpts(
        self,
        db: asyncpg.Connection,
        candidates: list[dict[str, Any]],
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> list[dict[str, Any]]:
        """Batch-load assertion_evidence + knowledge_blocks.heading_path for candidates."""
        if not candidates:
            return candidates

        assertion_ids = _normalize_uuids(
            [c["assertion_id"] for c in candidates]
        )
        rows = await db.fetch(
            """
            SELECT
                ae.id,
                ae.assertion_id,
                ae.source_revision_id,
                ae.block_id,
                ae.char_start,
                ae.char_end,
                ae.quotation,
                ae.created_at,
                kb.block_type,
                kb.block_order,
                kb.heading_path
            FROM assertion_evidence ae
            JOIN knowledge_blocks kb
              ON kb.id = ae.block_id
             AND kb.workspace_id = ae.workspace_id
             AND kb.user_id = ae.user_id
            WHERE ae.assertion_id = ANY($1::uuid[])
              AND ae.workspace_id = $2
              AND ae.user_id = $3
            ORDER BY ae.assertion_id ASC, ae.char_start ASC, ae.created_at ASC;
            """,
            assertion_ids,
            workspace_id,
            user_id,
        )
        grouped: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for row in rows:
            excerpt = dict(row)
            excerpt["heading_path"] = decode_jsonb(
                excerpt.get("heading_path"), default=[]
            )
            grouped.setdefault(excerpt["assertion_id"], []).append(excerpt)

        for candidate in candidates:
            candidate["evidence_excerpts"] = list(
                grouped.get(candidate["assertion_id"], ())
            )
        return candidates

    async def find_active_exact_hash_candidates(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        exact_sha256s: Sequence[str] = (),
        normalized_content_hash: str | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] = (),
        limit: int = 40,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve active SUPPORTED assertions matching exact source or normalized content hashes."""
        hashes = _normalize_strings(exact_sha256s)
        norm_hash = (
            normalized_content_hash.strip()
            if isinstance(normalized_content_hash, str)
            and normalized_content_hash.strip()
            else None
        )
        if not hashes and norm_hash is None:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        excluded = _normalize_uuids(exclude_item_ids)
        clamped_limit = max(1, int(limit))

        sql = f"""
            SELECT {_CANDIDATE_SELECT_COLUMNS}
            {_CANDIDATE_ACTIVE_JOINS}
            {_CANDIDATE_ACTIVE_WHERE}
              AND (
                  (cardinality($5::text[]) > 0 AND ksr.exact_sha256 = ANY($5::text[]))
                  OR ($6::text IS NOT NULL AND i.normalized_content_hash = $6::text)
              )
            ORDER BY i.updated_at DESC, ka.created_at ASC, ka.id ASC
            LIMIT $4;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                excluded,
                clamped_limit,
                hashes,
                norm_hash,
            )
            candidates = [
                _row_to_candidate(r, matched_route_override="exact_hash") for r in rows
            ]
            return await self._attach_evidence_excerpts(
                db, candidates, workspace_id=ws_id, user_id=uid
            )

    async def find_active_identifier_candidates(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        identifiers: Sequence[str],
        exclude_item_ids: Sequence[uuid.UUID | str] = (),
        limit: int = 40,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve active SUPPORTED assertions matching case-sensitive exact identifiers."""
        norm_identifiers = _normalize_strings(identifiers)
        if not norm_identifiers:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        excluded = _normalize_uuids(exclude_item_ids)
        clamped_limit = max(1, int(limit))

        sql = f"""
            SELECT
                {_CANDIDATE_SELECT_COLUMNS},
                CASE
                    WHEN EXISTS (
                        SELECT 1
                        FROM unnest($5::text[]) AS ident(val)
                        WHERE strpos(ka.assertion_text, ident.val) > 0
                    ) OR EXISTS (
                        SELECT 1
                        FROM assertion_evidence ae
                        JOIN unnest($5::text[]) AS ident(val)
                          ON strpos(ae.quotation, ident.val) > 0
                        WHERE ae.assertion_id = ka.id
                          AND ae.workspace_id = ka.workspace_id
                          AND ae.user_id = ka.user_id
                    ) THEN 0
                    WHEN EXISTS (
                        SELECT 1
                        FROM knowledge_chunk_identifiers kci
                        JOIN knowledge_chunks kc
                          ON kc.id = kci.chunk_id
                         AND kc.workspace_id = kci.workspace_id
                         AND kc.user_id = kci.user_id
                        JOIN knowledge_index_builds kib
                          ON kib.id = kc.build_id
                         AND kib.workspace_id = kc.workspace_id
                         AND kib.user_id = kc.user_id
                        JOIN assertion_evidence ae
                          ON ae.assertion_id = ka.id
                         AND ae.workspace_id = ka.workspace_id
                         AND ae.user_id = ka.user_id
                         AND ae.source_revision_id = kci.source_revision_id
                        WHERE kci.workspace_id = i.workspace_id
                          AND kci.user_id = i.user_id
                          AND kci.exact_identifier = ANY($5::text[])
                          AND kc.build_id = i.active_knowledge_build_id
                          AND kc.item_id = i.id
                          AND kc.item_version_id = i.current_version_id
                          AND kc.source_revision_id = ka.source_revision_id
                          AND kib.state = 'ACTIVE'
                          AND ae.char_start < kci.char_end
                          AND kci.char_start < ae.char_end
                    ) THEN 1
                    ELSE 2
                END AS match_priority
            {_CANDIDATE_ACTIVE_JOINS}
            {_CANDIDATE_ACTIVE_WHERE}
              AND (
                  EXISTS (
                      SELECT 1
                      FROM knowledge_chunk_identifiers kci
                      JOIN knowledge_chunks kc
                        ON kc.id = kci.chunk_id
                       AND kc.workspace_id = kci.workspace_id
                       AND kc.user_id = kci.user_id
                      JOIN knowledge_index_builds kib
                        ON kib.id = kc.build_id
                       AND kib.workspace_id = kc.workspace_id
                       AND kib.user_id = kc.user_id
                      WHERE kci.workspace_id = i.workspace_id
                        AND kci.user_id = i.user_id
                        AND kci.exact_identifier = ANY($5::text[])
                        AND kc.build_id = i.active_knowledge_build_id
                        AND kc.item_id = i.id
                        AND kc.item_version_id = i.current_version_id
                        AND kc.source_revision_id = ka.source_revision_id
                        AND kib.state = 'ACTIVE'
                  )
                  OR EXISTS (
                      SELECT 1
                      FROM unnest($5::text[]) AS ident(val)
                      WHERE strpos(ka.assertion_text, ident.val) > 0
                  )
                  OR EXISTS (
                      SELECT 1
                      FROM assertion_evidence ae
                      JOIN unnest($5::text[]) AS ident(val)
                        ON strpos(ae.quotation, ident.val) > 0
                      WHERE ae.assertion_id = ka.id
                        AND ae.workspace_id = ka.workspace_id
                        AND ae.user_id = ka.user_id
                  )
              )
            ORDER BY match_priority ASC, i.updated_at DESC, ka.created_at ASC, ka.id ASC
            LIMIT $4;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                excluded,
                clamped_limit,
                norm_identifiers,
            )
            candidates = []
            for row in rows:
                c = _row_to_candidate(row, matched_route_override="identifier")
                c.pop("match_priority", None)
                candidates.append(c)
            return await self._attach_evidence_excerpts(
                db, candidates, workspace_id=ws_id, user_id=uid
            )

    async def find_active_lexical_candidates(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        exclude_item_ids: Sequence[uuid.UUID | str] = (),
        limit: int = 40,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve active SUPPORTED assertions via dual simple/english FTS on assertions and active chunks."""
        cleaned = query_text.strip() if isinstance(query_text, str) else ""
        if not cleaned:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        excluded = _normalize_uuids(exclude_item_ids)
        clamped_limit = max(1, int(limit))
        relaxed_or = _build_relaxed_english_or_query(cleaned)

        sql = f"""
            WITH query_terms AS (
                SELECT
                    plainto_tsquery('simple', $5::text) AS q_simple,
                    websearch_to_tsquery('english', $5::text) AS q_english,
                    CASE
                        WHEN $6::text IS NOT NULL THEN websearch_to_tsquery('english', $6::text)
                        ELSE ''::tsquery
                    END AS q_relaxed,
                    CASE
                        WHEN $6::text IS NOT NULL THEN tsvector_to_array(to_tsvector('english', $6::text))
                        ELSE ARRAY[]::text[]
                    END AS relaxed_lexemes
            ),
            scored AS (
                SELECT
                    {_CANDIDATE_SELECT_COLUMNS},
                    (
                        (qt.q_simple <> ''::tsquery AND to_tsvector('simple', ka.assertion_text) @@ qt.q_simple)
                        OR (qt.q_english <> ''::tsquery AND to_tsvector('english', ka.assertion_text) @@ qt.q_english)
                    ) AS assertion_exact_hit,
                    (
                        qt.q_relaxed <> ''::tsquery
                        AND to_tsvector('english', ka.assertion_text) @@ qt.q_relaxed
                        AND (
                            SELECT COUNT(*)
                            FROM unnest(tsvector_to_array(to_tsvector('english', ka.assertion_text))) AS l(lex)
                            WHERE l.lex = ANY(qt.relaxed_lexemes)
                        ) >= 2
                    ) AS assertion_relaxed_hit,
                    COALESCE(
                        (
                            SELECT MAX(
                                CASE
                                    WHEN (
                                        (qt.q_simple <> ''::tsquery AND kc.tsv_simple @@ qt.q_simple)
                                        OR (qt.q_english <> ''::tsquery AND kc.tsv_english @@ qt.q_english)
                                    ) THEN 2
                                    WHEN (
                                        qt.q_relaxed <> ''::tsquery
                                        AND kc.tsv_english @@ qt.q_relaxed
                                        AND (
                                            SELECT COUNT(*)
                                            FROM unnest(tsvector_to_array(kc.tsv_english)) AS l(lex)
                                            WHERE l.lex = ANY(qt.relaxed_lexemes)
                                        ) >= 2
                                    ) THEN 1
                                    ELSE 0
                                END
                            )
                            FROM knowledge_chunks kc
                            JOIN knowledge_index_builds kib
                              ON kib.id = kc.build_id
                             AND kib.workspace_id = kc.workspace_id
                             AND kib.user_id = kc.user_id
                            WHERE kc.workspace_id = i.workspace_id
                              AND kc.user_id = i.user_id
                              AND kc.build_id = i.active_knowledge_build_id
                              AND kc.item_id = i.id
                              AND kc.item_version_id = i.current_version_id
                              AND kc.source_revision_id = ka.source_revision_id
                              AND kib.state = 'ACTIVE'
                              AND (
                                  (qt.q_simple <> ''::tsquery AND kc.tsv_simple @@ qt.q_simple)
                                  OR (qt.q_english <> ''::tsquery AND kc.tsv_english @@ qt.q_english)
                                  OR (
                                      qt.q_relaxed <> ''::tsquery
                                      AND kc.tsv_english @@ qt.q_relaxed
                                      AND (
                                          SELECT COUNT(*)
                                          FROM unnest(tsvector_to_array(kc.tsv_english)) AS l(lex)
                                          WHERE l.lex = ANY(qt.relaxed_lexemes)
                                      ) >= 2
                                  )
                              )
                        ),
                        0
                    ) AS chunk_hit_level,
                    EXISTS (
                        SELECT 1
                        FROM knowledge_chunks kc
                        JOIN knowledge_index_builds kib
                          ON kib.id = kc.build_id
                         AND kib.workspace_id = kc.workspace_id
                         AND kib.user_id = kc.user_id
                        JOIN assertion_evidence ae
                          ON ae.assertion_id = ka.id
                         AND ae.workspace_id = ka.workspace_id
                         AND ae.user_id = ka.user_id
                        WHERE kc.workspace_id = i.workspace_id
                          AND kc.user_id = i.user_id
                          AND kc.build_id = i.active_knowledge_build_id
                          AND kc.item_id = i.id
                          AND kc.item_version_id = i.current_version_id
                          AND kc.source_revision_id = ka.source_revision_id
                          AND kib.state = 'ACTIVE'
                          AND (
                              (qt.q_simple <> ''::tsquery AND kc.tsv_simple @@ qt.q_simple)
                              OR (qt.q_english <> ''::tsquery AND kc.tsv_english @@ qt.q_english)
                              OR (
                                  qt.q_relaxed <> ''::tsquery
                                  AND kc.tsv_english @@ qt.q_relaxed
                                  AND (
                                      SELECT COUNT(*)
                                      FROM unnest(tsvector_to_array(kc.tsv_english)) AS l(lex)
                                      WHERE l.lex = ANY(qt.relaxed_lexemes)
                                  ) >= 2
                              )
                          )
                          AND (
                              strpos(kc.exact_text, ae.quotation) > 0
                              OR ae.block_id = kc.parent_block_id
                          )
                    ) AS chunk_evidence_overlap,
                    GREATEST(
                        CASE
                            WHEN qt.q_english <> ''::tsquery
                            THEN ts_rank_cd(to_tsvector('english', ka.assertion_text), qt.q_english)
                            ELSE 0.0
                        END,
                        CASE
                            WHEN qt.q_simple <> ''::tsquery
                            THEN ts_rank_cd(to_tsvector('simple', ka.assertion_text), qt.q_simple)
                            ELSE 0.0
                        END,
                        CASE
                            WHEN qt.q_relaxed <> ''::tsquery
                            THEN ts_rank_cd(to_tsvector('english', ka.assertion_text), qt.q_relaxed) * 0.5
                            ELSE 0.0
                        END
                    ) AS assertion_rank
                {_CANDIDATE_ACTIVE_JOINS}
                CROSS JOIN query_terms qt
                {_CANDIDATE_ACTIVE_WHERE}
            )
            SELECT
                assertion_id,
                source_revision_id,
                item_id,
                item_version_id,
                item_title,
                assertion_kind,
                assertion_text,
                subject,
                relation,
                value,
                polarity,
                conditions,
                quantities_and_units,
                attribution,
                explicit_time,
                exact_sha256,
                item_updated_at,
                assertion_created_at,
                CASE
                    WHEN assertion_exact_hit OR assertion_relaxed_hit THEN 'lexical_assertion'
                    ELSE 'lexical_chunk'
                END AS matched_route,
                CASE
                    WHEN assertion_exact_hit THEN 0
                    WHEN assertion_relaxed_hit THEN 1
                    WHEN chunk_hit_level = 2 AND chunk_evidence_overlap THEN 2
                    WHEN chunk_hit_level = 1 AND chunk_evidence_overlap THEN 3
                    WHEN chunk_hit_level = 2 THEN 4
                    ELSE 5
                END AS route_tier
            FROM scored
            WHERE assertion_exact_hit OR assertion_relaxed_hit OR chunk_hit_level > 0
            ORDER BY route_tier ASC, assertion_rank DESC, item_updated_at DESC, assertion_created_at ASC, assertion_id ASC
            LIMIT $4;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                excluded,
                clamped_limit,
                cleaned,
                relaxed_or,
            )
            candidates = []
            for row in rows:
                c = _row_to_candidate(row)
                c.pop("route_tier", None)
                candidates.append(c)
            return await self._attach_evidence_excerpts(
                db, candidates, workspace_id=ws_id, user_id=uid
            )

    async def get_active_assertions_for_items(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_ids: Sequence[uuid.UUID | str],
        exclude_item_ids: Sequence[uuid.UUID | str] = (),
        limit: int = 80,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch active INCLUDED + SUPPORTED assertions for specified items."""
        target_ids = _normalize_uuids(item_ids)
        if not target_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        excluded = _normalize_uuids(exclude_item_ids)
        clamped_limit = max(1, int(limit))

        sql = f"""
            SELECT {_CANDIDATE_SELECT_COLUMNS}
            {_CANDIDATE_ACTIVE_JOINS}
            {_CANDIDATE_ACTIVE_WHERE}
              AND i.id = ANY($5::uuid[])
            ORDER BY array_position($5::uuid[], i.id) ASC, ka.created_at ASC, ka.id ASC
            LIMIT $4;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                sql,
                ws_id,
                uid,
                excluded,
                clamped_limit,
                target_ids,
            )
            candidates = [
                _row_to_candidate(r, matched_route_override="dense_item") for r in rows
            ]
            return await self._attach_evidence_excerpts(
                db, candidates, workspace_id=ws_id, user_id=uid
            )

    async def find_all_candidate_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        exact_sha256s: Sequence[str] = (),
        normalized_content_hash: str | None = None,
        identifiers: Sequence[str] = (),
        query_text: str | None = None,
        extra_item_ids: Sequence[uuid.UUID | str] = (),
        exclude_item_ids: Sequence[uuid.UUID | str] = (),
        per_route_limit: int = 40,
        limit: int = 80,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Union candidate assertions across exact hash, identifier, lexical, and dense item routes."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, int(limit))
        clamped_route_limit = max(1, int(per_route_limit))

        async with borrow_conn(self._pool, conn) as db:
            route_batches: list[list[dict[str, Any]]] = []
            if exact_sha256s or (
                isinstance(normalized_content_hash, str)
                and normalized_content_hash.strip()
            ):
                route_batches.append(
                    await self.find_active_exact_hash_candidates(
                        workspace_id=ws_id,
                        user_id=uid,
                        exact_sha256s=exact_sha256s,
                        normalized_content_hash=normalized_content_hash,
                        exclude_item_ids=exclude_item_ids,
                        limit=clamped_route_limit,
                        conn=db,
                    )
                )
            if identifiers:
                route_batches.append(
                    await self.find_active_identifier_candidates(
                        workspace_id=ws_id,
                        user_id=uid,
                        identifiers=identifiers,
                        exclude_item_ids=exclude_item_ids,
                        limit=clamped_route_limit,
                        conn=db,
                    )
                )
            if isinstance(query_text, str) and query_text.strip():
                route_batches.append(
                    await self.find_active_lexical_candidates(
                        workspace_id=ws_id,
                        user_id=uid,
                        query_text=query_text,
                        exclude_item_ids=exclude_item_ids,
                        limit=clamped_route_limit,
                        conn=db,
                    )
                )
            if extra_item_ids:
                route_batches.append(
                    await self.get_active_assertions_for_items(
                        workspace_id=ws_id,
                        user_id=uid,
                        item_ids=extra_item_ids,
                        exclude_item_ids=exclude_item_ids,
                        limit=clamped_route_limit,
                        conn=db,
                    )
                )

        merged: dict[uuid.UUID, dict[str, Any]] = {}
        for batch in route_batches:
            for candidate in batch:
                aid = candidate["assertion_id"]
                route = candidate["matched_route"]
                existing = merged.get(aid)
                if existing is None:
                    entry = dict(candidate)
                    entry["matched_routes"] = [route]
                    merged[aid] = entry
                elif route not in existing["matched_routes"]:
                    existing["matched_routes"].append(route)

        return list(merged.values())[:clamped_limit]

    async def persist_relationship_outcome(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        incoming_assertion_id: uuid.UUID | str,
        existing_assertion_id: uuid.UUID | str,
        relationship_type: str,
        evidence_assertion_ids: Sequence[uuid.UUID | str] = (),
        explanation: str = "",
        requires_resolution: bool = False,
        similarity_score: float | None = None,
        similarity_label: str = DEFAULT_SIMILARITY_LABEL,
        ingest_id: uuid.UUID | str | None = None,
        existing_item_id: uuid.UUID | str | None = None,
        existing_version_id: uuid.UUID | str | None = None,
        review_revision: int = 1,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Idempotently persist an assertion relationship and optional mandatory conflict row."""
        if relationship_type not in VALID_RELATIONSHIP_TYPES:
            raise ValueError(
                f"Unsupported relationship_type {relationship_type!r}; "
                f"expected one of {sorted(VALID_RELATIONSHIP_TYPES)}."
            )

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        inc_id = as_uuid(incoming_assertion_id)
        ext_id = as_uuid(existing_assertion_id)
        if inc_id == ext_id:
            raise ValueError(
                "incoming_assertion_id and existing_assertion_id must differ."
            )

        ev_ids = [str(eid) for eid in _normalize_uuids(evidence_assertion_ids)]
        ts = utc_now(now)
        ing_uuid = as_uuid(ingest_id) if ingest_id is not None else None
        ext_item_uuid = (
            as_uuid(existing_item_id) if existing_item_id is not None else None
        )
        ext_ver_uuid = (
            as_uuid(existing_version_id) if existing_version_id is not None else None
        )
        rev_num = int(review_revision)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            # Lock the incoming assertion row to serialize concurrent retries for the same pair.
            inc_exists = await db.fetchval(
                """
                SELECT id FROM knowledge_assertions
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3 AND deleted_at IS NULL
                FOR UPDATE;
                """,
                inc_id,
                ws_id,
                uid,
            )
            if inc_exists is None:
                raise LookupError(
                    f"Incoming assertion {inc_id} not found for tenant."
                )

            ext_exists = await db.fetchval(
                """
                SELECT id FROM knowledge_assertions
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3 AND deleted_at IS NULL;
                """,
                ext_id,
                ws_id,
                uid,
            )
            if ext_exists is None:
                raise LookupError(
                    f"Existing assertion {ext_id} not found for tenant."
                )

            existing_rel = await db.fetchrow(
                """
                SELECT *
                FROM assertion_relationships
                WHERE workspace_id = $1
                  AND user_id = $2
                  AND incoming_assertion_id = $3
                  AND existing_assertion_id = $4
                  AND relationship_type = $5
                  AND resolution_status IN ('PENDING', 'RESOLVED')
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                FOR UPDATE;
                """,
                ws_id,
                uid,
                inc_id,
                ext_id,
                relationship_type,
            )

            if existing_rel is None:
                rel_row = await db.fetchrow(
                    """
                    INSERT INTO assertion_relationships (
                        workspace_id, user_id,
                        incoming_assertion_id, existing_assertion_id,
                        relationship_type, evidence_assertion_ids, explanation,
                        requires_resolution, resolution_status,
                        created_at, updated_at
                    )
                    VALUES (
                        $1, $2,
                        $3, $4,
                        $5, $6::jsonb, $7,
                        $8, 'PENDING',
                        $9, $9
                    )
                    RETURNING *;
                    """,
                    ws_id,
                    uid,
                    inc_id,
                    ext_id,
                    relationship_type,
                    encode_jsonb(ev_ids, default=[]),
                    explanation,
                    bool(requires_resolution),
                    ts,
                )
            elif existing_rel["resolution_status"] == "PENDING":
                rel_row = await db.fetchrow(
                    """
                    UPDATE assertion_relationships
                    SET evidence_assertion_ids = $2::jsonb,
                        explanation = $3,
                        requires_resolution = $4,
                        updated_at = $5
                    WHERE id = $1
                    RETURNING *;
                    """,
                    existing_rel["id"],
                    encode_jsonb(ev_ids, default=[]),
                    explanation,
                    bool(requires_resolution),
                    ts,
                )
            else:
                rel_row = existing_rel

            assert rel_row is not None
            rel_dict = _row_to_relationship(rel_row)

            conflict_dict: dict[str, Any] | None = None
            if (
                bool(requires_resolution)
                and ing_uuid is not None
                and ext_item_uuid is not None
            ):
                rel_id_str = str(rel_dict["id"])
                score_val = (
                    float(similarity_score) if similarity_score is not None else 0.0
                )
                claim_comparison = {
                    "relationship_id": rel_id_str,
                    "relationship_type": relationship_type,
                    "similarity_score": (
                        float(similarity_score)
                        if similarity_score is not None
                        else None
                    ),
                    "similarity_label": similarity_label,
                    "similarity_disclaimer": SIMILARITY_DISCLAIMER,
                    "incoming_assertion_id": str(inc_id),
                    "existing_assertion_id": str(ext_id),
                    "evidence_assertion_ids": ev_ids,
                    "explanation": explanation,
                }
                existing_conflict = await db.fetchrow(
                    """
                    SELECT *
                    FROM conflicts
                    WHERE workspace_id = $1
                      AND user_id = $2
                      AND ingest_id = $3
                      AND existing_item_id = $4
                      AND review_revision = $5
                      AND resolution_status = 'PENDING'
                      AND claim_comparison->>'relationship_id' = $6
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                    FOR UPDATE;
                    """,
                    ws_id,
                    uid,
                    ing_uuid,
                    ext_item_uuid,
                    rev_num,
                    rel_id_str,
                )
                if existing_conflict is None:
                    conflict_row = await db.fetchrow(
                        """
                        INSERT INTO conflicts (
                            ingest_id, workspace_id, user_id, existing_item_id,
                            existing_version_id, review_revision, conflict_scope,
                            match_kind, similarity_score, requires_resolution,
                            claim_comparison, resolution_status, created_at, updated_at
                        )
                        VALUES (
                            $1, $2, $3, $4,
                            $5, $6, 'upload_review',
                            $7, $8, TRUE,
                            $9::jsonb, 'PENDING', $10, $10
                        )
                        RETURNING *;
                        """,
                        ing_uuid,
                        ws_id,
                        uid,
                        ext_item_uuid,
                        ext_ver_uuid,
                        rev_num,
                        _RELATIONSHIP_TO_MATCH_KIND[relationship_type],
                        score_val,
                        encode_jsonb(claim_comparison, default={}),
                        ts,
                    )
                else:
                    conflict_row = await db.fetchrow(
                        """
                        UPDATE conflicts
                        SET existing_version_id = COALESCE($2, existing_version_id),
                            match_kind = $3,
                            similarity_score = $4,
                            requires_resolution = TRUE,
                            claim_comparison = $5::jsonb,
                            updated_at = $6
                        WHERE id = $1
                        RETURNING *;
                        """,
                        existing_conflict["id"],
                        ext_ver_uuid,
                        _RELATIONSHIP_TO_MATCH_KIND[relationship_type],
                        score_val,
                        encode_jsonb(claim_comparison, default={}),
                        ts,
                    )
                assert conflict_row is not None
                conflict_dict = _row_to_conflict(conflict_row)

            rel_dict["conflict_id"] = (
                conflict_dict["id"] if conflict_dict is not None else None
            )
            rel_dict["conflict"] = conflict_dict
            return rel_dict

    async def list_relationships_for_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        incoming_assertion_ids: Sequence[uuid.UUID | str],
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List assertion relationships for incoming assertion IDs scoped to tenant."""
        target_ids = _normalize_uuids(incoming_assertion_ids)
        if not target_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT ar.*
                FROM assertion_relationships ar
                WHERE ar.workspace_id = $1
                  AND ar.user_id = $2
                  AND ar.incoming_assertion_id = ANY($3::uuid[])
                ORDER BY array_position($3::uuid[], ar.incoming_assertion_id) ASC,
                         ar.created_at ASC,
                         ar.id ASC;
                """,
                ws_id,
                uid,
                target_ids,
            )
            return [_row_to_relationship(r) for r in rows]
