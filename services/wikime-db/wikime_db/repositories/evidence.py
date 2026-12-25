"""Repository for v2 source revisions, blocks, assertions, evidence, and index builds."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, NoReturn

import asyncpg

from wikime_db.hashing import (
    compute_approx_fingerprint,
    compute_exact_source_sha256,
)
from wikime_db.pool import acquire_workspace_lock
from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)
from wikime_db.tags import normalize_tags

_LEGACY_BACKFILL_UUID_NAMESPACE = uuid.UUID("8f5c7e92-31b4-4d6e-9a21-6c8b0e4f7219")

BUILD_STATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "PENDING": frozenset({"BUILDING", "FAILED"}),
    "BUILDING": frozenset({"VALIDATED", "FAILED"}),
    "VALIDATED": frozenset({"ACTIVE", "FAILED"}),
    "ACTIVE": frozenset({"VALIDATED", "FAILED"}),
    "FAILED": frozenset(),
}


class ImmutableSourceRevisionError(RuntimeError):
    """Raised when attempting to mutate an immutable knowledge_source_revisions payload."""


class InvalidBuildTransitionError(ValueError):
    """Raised when a knowledge_index_builds state transition violates the build lifecycle."""


class UnsafeBuildRollbackError(RuntimeError):
    """Raised when rolling back to a build would resurrect deleted or superseded state."""


class KnowledgeRevisionConflictError(RuntimeError):
    """Raised when optimistic concurrency or precondition checks fail during atomic activation."""

    def __init__(
        self,
        message: str,
        field_name: str,
        expected: Any = None,
        actual: Any = None,
        latest_state: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.field_name = field_name
        self.expected = expected
        self.actual = actual
        self.latest_state = latest_state


@asynccontextmanager
async def _in_tx(db: asyncpg.Connection) -> AsyncIterator[asyncpg.Connection]:
    if db.is_in_transaction():
        yield db
        return
    async with db.transaction():
        yield db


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


class KnowledgeEvidenceRepository:
    """Authoritative tenant-scoped repository for v2 source evidence and index builds."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    # ------------------------------------------------------------------
    # Source Revisions & Immutability (P02.S1.T1 / P02.S2.T1)
    # ------------------------------------------------------------------

    async def create_source_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_kind: str,
        exact_text: str,
        exact_sha256: str,
        approx_fingerprint: str | None = None,
        ingest_id: uuid.UUID | str | None = None,
        predecessor_revision_id: uuid.UUID | str | None = None,
        provenance_quality: str = "exact_original",
        metadata: Mapping[str, Any] | None = None,
        ingested_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Insert a new immutable knowledge_source_revisions row."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ing_id = as_uuid(ingest_id) if ingest_id is not None else None
        pred_id = (
            as_uuid(predecessor_revision_id)
            if predecessor_revision_id is not None
            else None
        )
        ingested_ts = utc_now(ingested_at)
        created_ts = utc_now(None)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            if pred_id is not None:
                pred_exists = await db.fetchval(
                    """
                    SELECT id FROM knowledge_source_revisions
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                    """,
                    pred_id,
                    ws_id,
                    uid,
                )
                if pred_exists is None:
                    raise LookupError(
                        f"Predecessor source revision {pred_id} not found for tenant."
                    )

            row = await db.fetchrow(
                """
                INSERT INTO knowledge_source_revisions (
                    workspace_id, user_id, ingest_id, source_kind,
                    exact_text, exact_sha256, approx_fingerprint,
                    predecessor_revision_id, provenance_quality,
                    ingested_at, metadata, created_at
                )
                VALUES (
                    $1, $2, $3, $4,
                    $5, $6, $7,
                    $8, $9,
                    $10, $11::jsonb, $12
                )
                RETURNING *;
                """,
                ws_id,
                uid,
                ing_id,
                source_kind,
                exact_text,
                exact_sha256,
                approx_fingerprint,
                pred_id,
                provenance_quality,
                ingested_ts,
                encode_jsonb(dict(metadata) if metadata is not None else {}, default={}),
                created_ts,
            )
            assert row is not None
            return _row_to_source_revision(row)

    async def create_user_correction_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        ingest_id: uuid.UUID | str | None = None,
        correction_text: str,
        predecessor_revision_id: uuid.UUID | str | None = None,
        supersedes_assertion_ids: Sequence[uuid.UUID | str] = (),
        metadata: Mapping[str, Any] | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Insert an immutable user-correction revision and an initial plain knowledge block."""
        if (
            not isinstance(correction_text, str)
            or not correction_text
            or not correction_text.strip()
        ):
            raise ValueError("correction_text must be a non-empty string.")

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ing_id = as_uuid(ingest_id) if ingest_id is not None else None
        pred_id = (
            as_uuid(predecessor_revision_id)
            if predecessor_revision_id is not None
            else None
        )
        normalized_supersedes = list(
            dict.fromkeys(str(as_uuid(aid)) for aid in supersedes_assertion_ids)
        )
        exact_sha256 = compute_exact_source_sha256(correction_text)
        approx_fingerprint = compute_approx_fingerprint(correction_text)
        ts = utc_now(now)

        revision_metadata: dict[str, Any] = (
            dict(metadata) if metadata is not None else {}
        )
        revision_metadata["author_user_id"] = str(uid)
        revision_metadata["supersedes_assertion_ids"] = normalized_supersedes

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            if pred_id is not None:
                pred_exists = await db.fetchval(
                    """
                    SELECT id FROM knowledge_source_revisions
                    WHERE id = $1
                      AND workspace_id = $2
                      AND user_id = $3
                      AND deleted_at IS NULL;
                    """,
                    pred_id,
                    ws_id,
                    uid,
                )
                if pred_exists is None:
                    raise LookupError(
                        f"Predecessor source revision {pred_id} not found for tenant."
                    )

            if ing_id is not None:
                ingest_exists = await db.fetchval(
                    """
                    SELECT id FROM ingest_drafts
                    WHERE id = $1
                      AND workspace_id = $2
                      AND user_id = $3;
                    """,
                    ing_id,
                    ws_id,
                    uid,
                )
                if ingest_exists is None:
                    raise LookupError(
                        f"Ingest draft {ing_id} not found for tenant."
                    )

            rev_row = await db.fetchrow(
                """
                INSERT INTO knowledge_source_revisions (
                    workspace_id, user_id, ingest_id, source_kind,
                    exact_text, exact_sha256, approx_fingerprint,
                    predecessor_revision_id, provenance_quality,
                    ingested_at, metadata, created_at
                )
                VALUES (
                    $1, $2, $3, 'correction',
                    $4, $5, $6,
                    $7, 'user_correction',
                    $8, $9::jsonb, $10
                )
                RETURNING *;
                """,
                ws_id,
                uid,
                ing_id,
                correction_text,
                exact_sha256,
                approx_fingerprint,
                pred_id,
                ts,
                encode_jsonb(revision_metadata, default={}),
                ts,
            )
            assert rev_row is not None

            block_row = await db.fetchrow(
                """
                INSERT INTO knowledge_blocks (
                    source_revision_id, workspace_id, user_id,
                    block_order, block_type, heading_path, parent_block_id,
                    char_start, char_end, block_text, created_at
                )
                VALUES (
                    $1, $2, $3,
                    0, 'plain', '[]'::jsonb, NULL,
                    0, $4, $5, $6
                )
                RETURNING id;
                """,
                rev_row["id"],
                ws_id,
                uid,
                len(correction_text),
                correction_text,
                ts,
            )
            assert block_row is not None

            result = _row_to_source_revision(rev_row)
            result["initial_block_id"] = block_row["id"]
            return result

    async def update_source_revision_payload(
        self, *args: Any, **kwargs: Any
    ) -> NoReturn:
        """Strictly reject any attempt to mutate an existing source revision payload."""
        raise ImmutableSourceRevisionError(
            "knowledge_source_revisions payloads are immutable; create a new revision instead."
        )

    async def mark_source_revision_deleted(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        deleted_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Soft-delete a source revision scoped to (workspace_id, user_id) and bump knowledge_revision."""
        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(deleted_at)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            row = await db.fetchrow(
                """
                UPDATE knowledge_source_revisions
                SET deleted_at = $4
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL
                RETURNING *;
                """,
                rev_id,
                ws_id,
                uid,
                ts,
            )
            if row is None:
                return None

            await db.execute(
                """
                UPDATE workspaces
                SET knowledge_revision = knowledge_revision + 1
                WHERE id = $1;
                """,
                ws_id,
            )
            return _row_to_source_revision(row)

    async def get_source_revision(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        include_deleted: bool = False,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch a source revision strictly scoped to (workspace_id, user_id)."""
        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT * FROM knowledge_source_revisions
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND ($4::boolean OR deleted_at IS NULL);
                """,
                rev_id,
                ws_id,
                uid,
                bool(include_deleted),
            )
            return _row_to_source_revision(row) if row is not None else None

    async def get_source_snippet(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        char_start: int,
        char_end: int,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Return an exact snippet slice and metadata after ownership and deletion checks."""
        start = int(char_start)
        end = int(char_end)
        if start < 0 or start >= end:
            raise ValueError(
                f"Invalid snippet range [{start}, {end}): expected 0 <= char_start < char_end."
            )

        rev = await self.get_source_revision(
            source_revision_id=source_revision_id,
            workspace_id=workspace_id,
            user_id=user_id,
            include_deleted=False,
            conn=conn,
        )
        if rev is None:
            return None

        exact_text: str = rev["exact_text"]
        if end > len(exact_text):
            raise ValueError(
                f"Snippet end {end} exceeds exact_text length {len(exact_text)}."
            )

        return {
            "source_revision_id": rev["id"],
            "workspace_id": rev["workspace_id"],
            "user_id": rev["user_id"],
            "source_kind": rev["source_kind"],
            "provenance_quality": rev["provenance_quality"],
            "exact_sha256": rev["exact_sha256"],
            "approx_fingerprint": rev["approx_fingerprint"],
            "ingested_at": rev["ingested_at"],
            "char_start": start,
            "char_end": end,
            "snippet": exact_text[start:end],
            "metadata": rev["metadata"],
        }

    # ------------------------------------------------------------------
    # Blocks, Assertions, Evidence & Relationships (P02.S1.T2-T3)
    # ------------------------------------------------------------------

    async def insert_blocks(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        blocks: Sequence[Mapping[str, Any]],
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Insert structural knowledge_blocks for an active tenant-owned source revision."""
        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            rev_row = await db.fetchrow(
                """
                SELECT id, exact_text
                FROM knowledge_source_revisions
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL;
                """,
                rev_id,
                ws_id,
                uid,
            )
            if rev_row is None:
                raise LookupError(
                    f"Active source revision {rev_id} not found for tenant."
                )

            text_len = len(rev_row["exact_text"])
            inserted: list[dict[str, Any]] = []
            for idx, block in enumerate(blocks):
                char_start = int(block["char_start"])
                char_end = int(block["char_end"])
                if char_start < 0 or char_start >= char_end or char_end > text_len:
                    raise ValueError(
                        f"Block span [{char_start}, {char_end}) out of bounds for length {text_len}."
                    )

                block_order = int(block.get("block_order", idx))
                parent_id = block.get("parent_block_id")
                block_id = block.get("id")
                block_text = block.get("block_text")
                if block_text is None:
                    block_text = rev_row["exact_text"][char_start:char_end]

                if block_id is not None:
                    row = await db.fetchrow(
                        """
                        INSERT INTO knowledge_blocks (
                            id, source_revision_id, workspace_id, user_id,
                            block_order, block_type, heading_path, parent_block_id,
                            char_start, char_end, block_text, created_at
                        )
                        VALUES (
                            $1, $2, $3, $4,
                            $5, $6, $7::jsonb, $8,
                            $9, $10, $11, $12
                        )
                        RETURNING *;
                        """,
                        as_uuid(block_id),
                        rev_id,
                        ws_id,
                        uid,
                        block_order,
                        block["block_type"],
                        encode_jsonb(
                            list(block.get("heading_path", [])), default=[]
                        ),
                        as_uuid(parent_id) if parent_id is not None else None,
                        char_start,
                        char_end,
                        block_text,
                        ts,
                    )
                else:
                    row = await db.fetchrow(
                        """
                        INSERT INTO knowledge_blocks (
                            source_revision_id, workspace_id, user_id,
                            block_order, block_type, heading_path, parent_block_id,
                            char_start, char_end, block_text, created_at
                        )
                        VALUES (
                            $1, $2, $3,
                            $4, $5, $6::jsonb, $7,
                            $8, $9, $10, $11
                        )
                        RETURNING *;
                        """,
                        rev_id,
                        ws_id,
                        uid,
                        block_order,
                        block["block_type"],
                        encode_jsonb(
                            list(block.get("heading_path", [])), default=[]
                        ),
                        as_uuid(parent_id) if parent_id is not None else None,
                        char_start,
                        char_end,
                        block_text,
                        ts,
                    )
                assert row is not None
                inserted.append(_row_to_block(row))

            return inserted

    async def list_blocks(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List blocks for a non-deleted source revision strictly scoped to tenant."""
        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT kb.*
                FROM knowledge_blocks kb
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = kb.source_revision_id
                 AND ksr.workspace_id = kb.workspace_id
                 AND ksr.user_id = kb.user_id
                WHERE kb.source_revision_id = $1
                  AND kb.workspace_id = $2
                  AND kb.user_id = $3
                  AND ksr.deleted_at IS NULL
                ORDER BY kb.block_order ASC;
                """,
                rev_id,
                ws_id,
                uid,
            )
            return [_row_to_block(r) for r in rows]

    async def create_assertion(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        assertion_kind: str,
        assertion_text: str,
        manifest_fingerprint: str,
        subject: str | None = None,
        relation: str | None = None,
        value: str | None = None,
        polarity: str = "affirmative",
        conditions: Sequence[Any] = (),
        quantities_and_units: Sequence[Any] = (),
        attribution: str | None = None,
        explicit_time: str | None = None,
        verification_status: str = "PENDING",
        verification_issues: Sequence[Any] = (),
        manifest_json: Mapping[str, Any] | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Create a structured assertion backed by an active source revision."""
        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            rev_exists = await db.fetchval(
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
            if rev_exists is None:
                raise LookupError(
                    f"Active source revision {rev_id} not found for tenant."
                )

            row = await db.fetchrow(
                """
                INSERT INTO knowledge_assertions (
                    source_revision_id, workspace_id, user_id,
                    assertion_kind, assertion_text, subject, relation, value,
                    polarity, conditions, quantities_and_units,
                    attribution, explicit_time, verification_status,
                    verification_issues, manifest_fingerprint, manifest_json,
                    created_at
                )
                VALUES (
                    $1, $2, $3,
                    $4, $5, $6, $7, $8,
                    $9, $10::jsonb, $11::jsonb,
                    $12, $13, $14,
                    $15::jsonb, $16, $17::jsonb,
                    $18
                )
                RETURNING *;
                """,
                rev_id,
                ws_id,
                uid,
                assertion_kind,
                assertion_text,
                subject,
                relation,
                value,
                polarity,
                encode_jsonb(list(conditions), default=[]),
                encode_jsonb(list(quantities_and_units), default=[]),
                attribution,
                explicit_time,
                verification_status,
                encode_jsonb(list(verification_issues), default=[]),
                manifest_fingerprint,
                encode_jsonb(
                    dict(manifest_json) if manifest_json is not None else {},
                    default={},
                ),
                ts,
            )
            assert row is not None
            return _row_to_assertion(row)

    async def add_assertion_evidence(
        self,
        *,
        assertion_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        block_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        char_start: int,
        char_end: int,
        quotation: str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Attach an exact character span in a block & source revision to an assertion."""
        aid = as_uuid(assertion_id)
        rev_id = as_uuid(source_revision_id)
        bid = as_uuid(block_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        start = int(char_start)
        end = int(char_end)
        if start < 0 or start >= end:
            raise ValueError(
                f"Invalid evidence span [{start}, {end}): expected 0 <= char_start < char_end."
            )
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            rev_row = await db.fetchrow(
                """
                SELECT ksr.exact_text
                FROM knowledge_source_revisions ksr
                JOIN knowledge_assertions ka
                  ON ka.source_revision_id = ksr.id
                 AND ka.workspace_id = ksr.workspace_id
                 AND ka.user_id = ksr.user_id
                WHERE ksr.id = $1
                  AND ka.id = $2
                  AND ksr.workspace_id = $3
                  AND ksr.user_id = $4
                  AND ksr.deleted_at IS NULL
                  AND ka.deleted_at IS NULL;
                """,
                rev_id,
                aid,
                ws_id,
                uid,
            )
            if rev_row is None:
                raise LookupError(
                    "Active assertion/source revision not found for tenant."
                )
            text_len = len(rev_row["exact_text"])
            if end > text_len:
                raise ValueError(
                    f"Evidence end {end} exceeds exact_text length {text_len}."
                )

            row = await db.fetchrow(
                """
                INSERT INTO assertion_evidence (
                    assertion_id, source_revision_id, block_id,
                    workspace_id, user_id, char_start, char_end,
                    quotation, created_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                RETURNING *;
                """,
                aid,
                rev_id,
                bid,
                ws_id,
                uid,
                start,
                end,
                quotation,
                ts,
            )
            assert row is not None
            return dict(row)

    async def get_assertion(
        self,
        *,
        assertion_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        include_deleted: bool = False,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch an assertion strictly scoped to (workspace_id, user_id)."""
        aid = as_uuid(assertion_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT ka.*
                FROM knowledge_assertions ka
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ka.source_revision_id
                 AND ksr.workspace_id = ka.workspace_id
                 AND ksr.user_id = ka.user_id
                WHERE ka.id = $1
                  AND ka.workspace_id = $2
                  AND ka.user_id = $3
                  AND ($4::boolean OR (ka.deleted_at IS NULL AND ksr.deleted_at IS NULL));
                """,
                aid,
                ws_id,
                uid,
                bool(include_deleted),
            )
            return _row_to_assertion(row) if row is not None else None

    async def get_assertions_by_ids(
        self,
        *,
        assertion_ids: Sequence[uuid.UUID | str],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        include_deleted: bool = False,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch assertions by IDs strictly scoped to (workspace_id, user_id), preserving order."""
        deduped_ids = list(dict.fromkeys(as_uuid(aid) for aid in assertion_ids))
        if not deduped_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT ka.*
                FROM knowledge_assertions ka
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ka.source_revision_id
                 AND ksr.workspace_id = ka.workspace_id
                 AND ksr.user_id = ka.user_id
                WHERE ka.id = ANY($1::uuid[])
                  AND ka.workspace_id = $2
                  AND ka.user_id = $3
                  AND ($4::boolean OR (ka.deleted_at IS NULL AND ksr.deleted_at IS NULL));
                """,
                deduped_ids,
                ws_id,
                uid,
                bool(include_deleted),
            )
            by_id = {row["id"]: _row_to_assertion(row) for row in rows}
            return [by_id[aid] for aid in deduped_ids if aid in by_id]

    async def list_assertions_for_source_revision(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        offset: int = 0,
        verification_statuses: Sequence[str] | None = None,
        include_deleted: bool = False,
        conn: asyncpg.Connection | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """List paginated assertions for a source revision with attached evidence excerpts."""
        if isinstance(limit, bool) or limit < 1 or limit > 100:
            raise ValueError(f"limit must be between 1 and 100, got {limit}.")
        if isinstance(offset, bool) or offset < 0:
            raise ValueError(f"offset must be >= 0, got {offset}.")

        rev_id = as_uuid(source_revision_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        status_filter = (
            [str(status) for status in verification_statuses]
            if verification_statuses is not None
            else None
        )
        inc_deleted = bool(include_deleted)

        async with borrow_conn(self._pool, conn) as db:
            total = await db.fetchval(
                """
                SELECT COUNT(*)
                FROM knowledge_assertions ka
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ka.source_revision_id
                 AND ksr.workspace_id = ka.workspace_id
                 AND ksr.user_id = ka.user_id
                WHERE ka.source_revision_id = $1
                  AND ka.workspace_id = $2
                  AND ka.user_id = $3
                  AND ($4::boolean OR (ka.deleted_at IS NULL AND ksr.deleted_at IS NULL))
                  AND ($5::text[] IS NULL OR ka.verification_status = ANY($5::text[]));
                """,
                rev_id,
                ws_id,
                uid,
                inc_deleted,
                status_filter,
            )
            total_count = int(total or 0)
            if total_count == 0:
                return [], 0

            rows = await db.fetch(
                """
                SELECT ka.*
                FROM knowledge_assertions ka
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ka.source_revision_id
                 AND ksr.workspace_id = ka.workspace_id
                 AND ksr.user_id = ka.user_id
                WHERE ka.source_revision_id = $1
                  AND ka.workspace_id = $2
                  AND ka.user_id = $3
                  AND ($4::boolean OR (ka.deleted_at IS NULL AND ksr.deleted_at IS NULL))
                  AND ($5::text[] IS NULL OR ka.verification_status = ANY($5::text[]))
                ORDER BY ka.created_at ASC, ka.id ASC
                LIMIT $6 OFFSET $7;
                """,
                rev_id,
                ws_id,
                uid,
                inc_deleted,
                status_filter,
                int(limit),
                int(offset),
            )
            if not rows:
                return [], total_count

            assertions = [_row_to_assertion(r) for r in rows]
            assertion_ids = [a["id"] for a in assertions]
            excerpts_by_assertion: dict[uuid.UUID, list[dict[str, Any]]] = {
                aid: [] for aid in assertion_ids
            }

            ev_rows = await db.fetch(
                """
                SELECT
                    ae.id AS span_id,
                    ae.assertion_id,
                    ae.block_id,
                    kb.block_type,
                    ae.char_start,
                    ae.char_end,
                    ae.quotation,
                    kb.heading_path
                FROM assertion_evidence ae
                JOIN knowledge_blocks kb
                  ON kb.id = ae.block_id
                 AND kb.workspace_id = ae.workspace_id
                 AND kb.user_id = ae.user_id
                WHERE ae.assertion_id = ANY($1::uuid[])
                  AND ae.workspace_id = $2
                  AND ae.user_id = $3
                ORDER BY ae.char_start ASC, ae.created_at ASC, ae.id ASC;
                """,
                assertion_ids,
                ws_id,
                uid,
            )
            for ev in ev_rows:
                excerpts_by_assertion[ev["assertion_id"]].append(
                    {
                        "span_id": ev["span_id"],
                        "block_id": ev["block_id"],
                        "block_type": ev["block_type"],
                        "char_start": ev["char_start"],
                        "char_end": ev["char_end"],
                        "quotation": ev["quotation"],
                        "heading_path": decode_jsonb(
                            ev["heading_path"], default=[]
                        ),
                    }
                )

            for assertion in assertions:
                assertion["evidence_excerpts"] = excerpts_by_assertion.get(
                    assertion["id"], []
                )

            return assertions, total_count

    async def verify_supersedes_targets(
        self,
        *,
        assertion_ids: Sequence[uuid.UUID | str],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        allowed_source_revision_ids: Sequence[uuid.UUID | str] | None = None,
        allowed_item_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Verify target assertions exist, are non-deleted, and belong to tenant and resource scope."""
        deduped_ids = list(dict.fromkeys(as_uuid(aid) for aid in assertion_ids))
        if not deduped_ids:
            return []

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        allowed_rev_set = (
            {as_uuid(rid) for rid in allowed_source_revision_ids}
            if allowed_source_revision_ids is not None
            else None
        )
        item_uuid = (
            as_uuid(allowed_item_id) if allowed_item_id is not None else None
        )

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT ka.*
                FROM knowledge_assertions ka
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ka.source_revision_id
                 AND ksr.workspace_id = ka.workspace_id
                 AND ksr.user_id = ka.user_id
                WHERE ka.id = ANY($1::uuid[])
                  AND ka.workspace_id = $2
                  AND ka.user_id = $3
                  AND ka.deleted_at IS NULL
                  AND ksr.deleted_at IS NULL;
                """,
                deduped_ids,
                ws_id,
                uid,
            )
            by_id = {row["id"]: _row_to_assertion(row) for row in rows}
            if len(by_id) != len(deduped_ids):
                raise LookupError("Target assertion not found.")

            ordered = [by_id[aid] for aid in deduped_ids]

            if allowed_rev_set is not None and any(
                a["source_revision_id"] not in allowed_rev_set
                for a in ordered
            ):
                raise LookupError(
                    "Target assertion does not belong to this resource."
                )

            if item_uuid is not None:
                scoped_rows = await db.fetch(
                    """
                    SELECT ka.id
                    FROM knowledge_assertions ka
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = ka.source_revision_id
                     AND ksr.workspace_id = ka.workspace_id
                     AND ksr.user_id = ka.user_id
                    WHERE ka.id = ANY($1::uuid[])
                      AND ka.workspace_id = $2
                      AND ka.user_id = $3
                      AND ka.deleted_at IS NULL
                      AND ksr.deleted_at IS NULL
                      AND (
                          EXISTS (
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
                              WHERE mvs.source_revision_id = ka.source_revision_id
                                AND mvs.workspace_id = $2
                                AND mvs.user_id = $3
                                AND i.id = $4
                                AND i.deleted_at IS NULL
                          )
                          OR EXISTS (
                              SELECT 1
                              FROM memory_version_assertions mva
                              JOIN item_versions iv
                                ON iv.id = mva.item_version_id
                               AND iv.workspace_id = mva.workspace_id
                               AND iv.user_id = mva.user_id
                              JOIN items i
                                ON i.id = iv.item_id
                               AND i.workspace_id = iv.workspace_id
                               AND i.user_id = iv.user_id
                              WHERE mva.assertion_id = ka.id
                                AND mva.workspace_id = $2
                                AND mva.user_id = $3
                                AND i.id = $4
                                AND i.deleted_at IS NULL
                          )
                          OR EXISTS (
                              SELECT 1
                              FROM ingest_drafts idr
                              JOIN items i
                                ON i.id = idr.item_id
                               AND i.workspace_id = idr.workspace_id
                               AND i.user_id = idr.user_id
                              WHERE idr.id = ksr.ingest_id
                                AND idr.workspace_id = $2
                                AND idr.user_id = $3
                                AND i.id = $4
                                AND i.deleted_at IS NULL
                          )
                      );
                    """,
                    deduped_ids,
                    ws_id,
                    uid,
                    item_uuid,
                )
                scoped_id_set = {r["id"] for r in scoped_rows}
                if len(scoped_id_set) != len(deduped_ids):
                    raise LookupError(
                        "Target assertion does not belong to this resource."
                    )

            return ordered

    async def list_evidence_for_assertion(
        self,
        *,
        assertion_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        include_deleted: bool = False,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List evidence spans for an assertion strictly scoped to (workspace_id, user_id)."""
        aid = as_uuid(assertion_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT ae.*, kb.block_type, kb.block_order, kb.heading_path
                FROM assertion_evidence ae
                JOIN knowledge_assertions ka
                  ON ka.id = ae.assertion_id
                 AND ka.workspace_id = ae.workspace_id
                 AND ka.user_id = ae.user_id
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = ae.source_revision_id
                 AND ksr.workspace_id = ae.workspace_id
                 AND ksr.user_id = ae.user_id
                JOIN knowledge_blocks kb
                  ON kb.id = ae.block_id
                 AND kb.workspace_id = ae.workspace_id
                 AND kb.user_id = ae.user_id
                WHERE ae.assertion_id = $1
                  AND ae.workspace_id = $2
                  AND ae.user_id = $3
                  AND ($4::boolean OR (ka.deleted_at IS NULL AND ksr.deleted_at IS NULL))
                ORDER BY ae.char_start ASC, ae.created_at ASC;
                """,
                aid,
                ws_id,
                uid,
                bool(include_deleted),
            )
            results: list[dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                item["heading_path"] = decode_jsonb(
                    item.get("heading_path"), default=[]
                )
                results.append(item)
            return results

    async def create_assertion_relationship(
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
        resolution_status: str = "PENDING",
        resolution_action: str | None = None,
        decision_actor_id: uuid.UUID | str | None = None,
        decision_at: datetime | None = None,
        decision_revision: int | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Record an assertion-level conflict, overlap, or supersession relationship."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        inc_id = as_uuid(incoming_assertion_id)
        ext_id = as_uuid(existing_assertion_id)
        actor_id = as_uuid(decision_actor_id) if decision_actor_id is not None else None
        ts = utc_now(now)
        decided_ts = utc_now(decision_at) if decision_at is not None else None
        ev_ids = [str(as_uuid(eid)) for eid in evidence_assertion_ids]

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                INSERT INTO assertion_relationships (
                    workspace_id, user_id,
                    incoming_assertion_id, existing_assertion_id,
                    relationship_type, evidence_assertion_ids, explanation,
                    requires_resolution, resolution_status, resolution_action,
                    decision_actor_id, decision_at, decision_revision,
                    created_at, updated_at
                )
                VALUES (
                    $1, $2,
                    $3, $4,
                    $5, $6::jsonb, $7,
                    $8, $9, $10,
                    $11, $12, $13,
                    $14, $14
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
                resolution_status,
                resolution_action,
                actor_id,
                decided_ts,
                decision_revision,
                ts,
            )
            assert row is not None
            return _row_to_relationship(row)

    async def record_memory_version_sources(
        self,
        *,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        sources: Sequence[Mapping[str, Any]],
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Link an item_version to one or more tenant-scoped knowledge_source_revisions."""
        ver_id = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            ver_exists = await db.fetchval(
                """
                SELECT id FROM item_versions
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                ver_id,
                ws_id,
                uid,
            )
            if ver_exists is None:
                raise LookupError(f"Item version {ver_id} not found for tenant.")

            recorded: list[dict[str, Any]] = []
            for src in sources:
                rev_id = as_uuid(src["source_revision_id"])
                role = src.get("source_role", "primary")
                row = await db.fetchrow(
                    """
                    INSERT INTO memory_version_sources (
                        item_version_id, source_revision_id,
                        workspace_id, user_id, source_role, created_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6)
                    ON CONFLICT (item_version_id, source_revision_id) DO UPDATE
                        SET source_role = EXCLUDED.source_role
                    RETURNING *;
                    """,
                    ver_id,
                    rev_id,
                    ws_id,
                    uid,
                    role,
                    ts,
                )
                assert row is not None
                recorded.append(dict(row))
            return recorded

    async def record_memory_version_assertions(
        self,
        *,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        assertions: Sequence[Mapping[str, Any]],
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Record INCLUDED/SUPERSEDED/EXCLUDED assertion membership on an item_version."""
        ver_id = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            ver_exists = await db.fetchval(
                """
                SELECT id FROM item_versions
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                ver_id,
                ws_id,
                uid,
            )
            if ver_exists is None:
                raise LookupError(f"Item version {ver_id} not found for tenant.")

            recorded: list[dict[str, Any]] = []
            for entry in assertions:
                aid = as_uuid(entry["assertion_id"])
                superseded_by = entry.get("superseded_by_assertion_id")
                rel_id = entry.get("relationship_id")
                actor_id = entry.get("decision_actor_id")
                decided_at = entry.get("decision_at")
                row = await db.fetchrow(
                    """
                    INSERT INTO memory_version_assertions (
                        item_version_id, assertion_id, workspace_id, user_id,
                        inclusion_status, superseded_by_assertion_id,
                        relationship_id, decision_actor_id, decision_at,
                        decision_revision, created_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                    ON CONFLICT (item_version_id, assertion_id) DO UPDATE
                        SET inclusion_status = EXCLUDED.inclusion_status,
                            superseded_by_assertion_id = EXCLUDED.superseded_by_assertion_id,
                            relationship_id = EXCLUDED.relationship_id,
                            decision_actor_id = EXCLUDED.decision_actor_id,
                            decision_at = EXCLUDED.decision_at,
                            decision_revision = EXCLUDED.decision_revision
                    RETURNING *;
                    """,
                    ver_id,
                    aid,
                    ws_id,
                    uid,
                    entry.get("inclusion_status", "INCLUDED"),
                    as_uuid(superseded_by) if superseded_by is not None else None,
                    as_uuid(rel_id) if rel_id is not None else None,
                    as_uuid(actor_id) if actor_id is not None else None,
                    utc_now(decided_at) if decided_at is not None else None,
                    entry.get("decision_revision"),
                    ts,
                )
                assert row is not None
                recorded.append(dict(row))
            return recorded

    async def list_memory_version_assertions(
        self,
        *,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List assertion membership rows for an item_version scoped to tenant."""
        ver_id = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT * FROM memory_version_assertions
                WHERE item_version_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                ORDER BY created_at ASC, assertion_id ASC;
                """,
                ver_id,
                ws_id,
                uid,
            )
            return [dict(r) for r in rows]

    async def replace_single_assertion(
        self,
        *,
        previous_item_version_id: uuid.UUID | str,
        new_item_version_id: uuid.UUID | str,
        replaced_assertion_id: uuid.UUID | str,
        replacement_assertion_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        relationship_id: uuid.UUID | str | None = None,
        explanation: str = "",
        decision_actor_id: uuid.UUID | str | None = None,
        decision_at: datetime | None = None,
        decision_revision: int | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Supersede one assertion on a new version while preserving all unrelated assertions."""
        prev_ver_id = as_uuid(previous_item_version_id)
        new_ver_id = as_uuid(new_item_version_id)
        old_aid = as_uuid(replaced_assertion_id)
        new_aid = as_uuid(replacement_assertion_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)
        decided_ts = utc_now(decision_at) if decision_at is not None else ts
        actor_id = as_uuid(decision_actor_id) if decision_actor_id is not None else None

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            ver_count = await db.fetchval(
                """
                SELECT COUNT(*) FROM item_versions
                WHERE id = ANY($1::uuid[])
                  AND workspace_id = $2
                  AND user_id = $3;
                """,
                [prev_ver_id, new_ver_id],
                ws_id,
                uid,
            )
            if int(ver_count or 0) != (1 if prev_ver_id == new_ver_id else 2):
                raise LookupError(
                    "Previous and/or new item_version not found for tenant."
                )

            if relationship_id is None:
                rel = await self.create_assertion_relationship(
                    workspace_id=ws_id,
                    user_id=uid,
                    incoming_assertion_id=new_aid,
                    existing_assertion_id=old_aid,
                    relationship_type="SUPERSEDES",
                    explanation=explanation,
                    requires_resolution=False,
                    resolution_status="RESOLVED",
                    resolution_action="REPLACE_EXISTING",
                    decision_actor_id=actor_id,
                    decision_at=decided_ts,
                    decision_revision=decision_revision,
                    now=ts,
                    conn=db,
                )
            else:
                rel_row = await db.fetchrow(
                    """
                    SELECT * FROM assertion_relationships
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                    """,
                    as_uuid(relationship_id),
                    ws_id,
                    uid,
                )
                if rel_row is None:
                    raise LookupError(
                        f"Assertion relationship {relationship_id} not found for tenant."
                    )
                rel = _row_to_relationship(rel_row)

            rel_uuid = rel["id"]
            prev_rows = await self.list_memory_version_assertions(
                item_version_id=prev_ver_id,
                workspace_id=ws_id,
                user_id=uid,
                conn=db,
            )

            next_entries: list[dict[str, Any]] = []
            saw_old = False
            saw_new = False
            for row in prev_rows:
                aid = row["assertion_id"]
                if aid == old_aid:
                    saw_old = True
                    next_entries.append(
                        {
                            "assertion_id": old_aid,
                            "inclusion_status": "SUPERSEDED",
                            "superseded_by_assertion_id": new_aid,
                            "relationship_id": rel_uuid,
                            "decision_actor_id": actor_id,
                            "decision_at": decided_ts,
                            "decision_revision": decision_revision,
                        }
                    )
                elif aid == new_aid:
                    saw_new = True
                    next_entries.append(
                        {
                            "assertion_id": new_aid,
                            "inclusion_status": "INCLUDED",
                            "superseded_by_assertion_id": None,
                            "relationship_id": rel_uuid,
                            "decision_actor_id": actor_id,
                            "decision_at": decided_ts,
                            "decision_revision": decision_revision,
                        }
                    )
                else:
                    next_entries.append(
                        {
                            "assertion_id": aid,
                            "inclusion_status": row["inclusion_status"],
                            "superseded_by_assertion_id": row[
                                "superseded_by_assertion_id"
                            ],
                            "relationship_id": row["relationship_id"],
                            "decision_actor_id": row["decision_actor_id"],
                            "decision_at": row["decision_at"],
                            "decision_revision": row["decision_revision"],
                        }
                    )

            if not saw_old:
                next_entries.append(
                    {
                        "assertion_id": old_aid,
                        "inclusion_status": "SUPERSEDED",
                        "superseded_by_assertion_id": new_aid,
                        "relationship_id": rel_uuid,
                        "decision_actor_id": actor_id,
                        "decision_at": decided_ts,
                        "decision_revision": decision_revision,
                    }
                )
            if not saw_new:
                next_entries.append(
                    {
                        "assertion_id": new_aid,
                        "inclusion_status": "INCLUDED",
                        "superseded_by_assertion_id": None,
                        "relationship_id": rel_uuid,
                        "decision_actor_id": actor_id,
                        "decision_at": decided_ts,
                        "decision_revision": decision_revision,
                    }
                )

            recorded = await self.record_memory_version_assertions(
                item_version_id=new_ver_id,
                workspace_id=ws_id,
                user_id=uid,
                assertions=next_entries,
                now=ts,
                conn=db,
            )
            return {
                "relationship": rel,
                "assertions": recorded,
            }

    # ------------------------------------------------------------------
    # Builds, Chunks, Identifiers & Safe Rollback (P02.S1.T4-T5, P02.S2.T3)
    # ------------------------------------------------------------------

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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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
                await self.record_memory_version_assertions(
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

    # ------------------------------------------------------------------
    # Source-Wide Deletion, Retention & Pruning (P06.S3.T1 / P06.S3.T2)
    # ------------------------------------------------------------------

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
            rev = await self.get_source_revision(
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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

    # ------------------------------------------------------------------
    # Stage 8.1 Scoped v2 Retrieval & Historical Lookup (P08.S1.T1-T5)
    # ------------------------------------------------------------------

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
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return distinct active section heading paths and source revisions for a tenant."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        clamped_limit = max(1, min(int(limit), 2000))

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
            WHERE {_V2_ACTIVE_CHUNK_WHERE}
            ORDER BY kc.build_id, kc.source_revision_id, kc.section_heading_path, kc.chunk_index ASC
            LIMIT $3;
        """

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(sql, ws_id, uid, clamped_limit)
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
                    and int(sp.get("end", 0)) > min_start
                    and int(sp.get("start", 0)) < max_end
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
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch immutable exact_text and active build metadata for a tenant-owned source revision."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        srid = as_uuid(source_revision_id)

        sql = f"""
            SELECT DISTINCT
                ksr.id AS source_revision_id,
                ksr.exact_text,
                ksr.exact_sha256,
                ksr.metadata,
                i.id AS item_id,
                i.current_version_id AS item_version_id,
                i.active_knowledge_build_id AS build_id,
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
            JOIN knowledge_index_builds b
              ON b.id = i.active_knowledge_build_id
             AND b.workspace_id = i.workspace_id
             AND b.user_id = i.user_id
            WHERE ksr.workspace_id = $1
              AND ksr.user_id = $2
              AND ksr.id = $3
              AND ksr.deleted_at IS NULL
              AND i.deleted_at IS NULL
              AND i.lifecycle_status = 'INDEXED'
              AND b.state = 'ACTIVE'
              AND EXISTS (
                  SELECT 1
                  FROM workspace_members wm
                  WHERE wm.workspace_id = ksr.workspace_id
                    AND wm.user_id = ksr.user_id
              )
            LIMIT 1;
        """

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(sql, ws_id, uid, srid)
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

    # ------------------------------------------------------------------
    # Stage 9.1 / 9.2 Evidence Packing & Exhaustive Scan (P09.S1 / P09.S2)
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Stage 10.3 Pre-Release Lock-Free Evidence Revision Recheck (P10.S3.T1)
    # ------------------------------------------------------------------

    async def recheck_evidence_revisions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        evidence_refs: Sequence[Mapping[str, Any]],
        expected_knowledge_revision: int | None = None,
        generation_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Lock-free read-only pre-release check verifying evidence revisions against PostgreSQL."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        gen_id = as_uuid(generation_id) if generation_id is not None else None

        normalized_refs: list[dict[str, Any]] = []
        source_rev_ids: list[uuid.UUID] = []
        item_ids: list[uuid.UUID] = []
        item_version_ids: list[uuid.UUID] = []
        build_ids: list[uuid.UUID] = []
        chunk_ids: list[uuid.UUID] = []

        for ref in evidence_refs:
            src_rev_id = (
                as_uuid(ref["source_revision_id"])
                if ref.get("source_revision_id") is not None
                else None
            )
            item_uuid = (
                as_uuid(ref["item_id"]) if ref.get("item_id") is not None else None
            )
            item_ver_uuid = (
                as_uuid(ref["item_version_id"])
                if ref.get("item_version_id") is not None
                else None
            )
            build_uuid = (
                as_uuid(ref["build_id"]) if ref.get("build_id") is not None else None
            )
            chunk_uuid = (
                as_uuid(ref["chunk_id"]) if ref.get("chunk_id") is not None else None
            )
            is_historical = bool(ref.get("is_historical", False))
            normalized_refs.append(
                {
                    "source_revision_id": src_rev_id,
                    "item_id": item_uuid,
                    "item_version_id": item_ver_uuid,
                    "build_id": build_uuid,
                    "chunk_id": chunk_uuid,
                    "is_historical": is_historical,
                }
            )
            if src_rev_id is not None:
                source_rev_ids.append(src_rev_id)
            if item_uuid is not None:
                item_ids.append(item_uuid)
            if item_ver_uuid is not None:
                item_version_ids.append(item_ver_uuid)
            if build_uuid is not None:
                build_ids.append(build_uuid)
            if chunk_uuid is not None:
                chunk_ids.append(chunk_uuid)

        unique_source_rev_ids = list(dict.fromkeys(source_rev_ids))
        unique_item_ids = list(dict.fromkeys(item_ids))
        unique_item_version_ids = list(dict.fromkeys(item_version_ids))
        unique_build_ids = list(dict.fromkeys(build_ids))
        unique_chunk_ids = list(dict.fromkeys(chunk_ids))

        async with borrow_conn(self._pool, conn) as db:
            ws_rev_val = await db.fetchval(
                "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
                ws_id,
            )
            if ws_rev_val is None:
                raise LookupError(f"Workspace {ws_id} not found.")
            current_knowledge_revision = int(ws_rev_val)

            stale_reasons: list[dict[str, Any]] = []
            if (
                expected_knowledge_revision is not None
                and current_knowledge_revision != int(expected_knowledge_revision)
            ):
                stale_reasons.append(
                    {
                        "reason": "WORKSPACE_REVISION_CHANGED",
                        "expected": int(expected_knowledge_revision),
                        "actual": current_knowledge_revision,
                    }
                )

            active_source_rev_ids: set[uuid.UUID] = set()
            if unique_source_rev_ids:
                rev_rows = await db.fetch(
                    """
                    SELECT id
                    FROM knowledge_source_revisions
                    WHERE id = ANY($1::uuid[])
                      AND workspace_id = $2
                      AND user_id = $3
                      AND deleted_at IS NULL;
                    """,
                    unique_source_rev_ids,
                    ws_id,
                    uid,
                )
                active_source_rev_ids = {row["id"] for row in rev_rows}

            items_by_id: dict[uuid.UUID, dict[str, Any]] = {}
            if unique_item_ids:
                item_rows = await db.fetch(
                    """
                    SELECT
                        i.id,
                        i.deleted_at,
                        i.lifecycle_status,
                        i.current_version_id,
                        i.active_knowledge_build_id,
                        b.state AS active_build_state
                    FROM items i
                    LEFT JOIN knowledge_index_builds b
                      ON b.id = i.active_knowledge_build_id
                     AND b.workspace_id = i.workspace_id
                     AND b.user_id = i.user_id
                    WHERE i.id = ANY($1::uuid[])
                      AND i.workspace_id = $2
                      AND i.user_id = $3;
                    """,
                    unique_item_ids,
                    ws_id,
                    uid,
                )
                items_by_id = {row["id"]: dict(row) for row in item_rows}

            versions_by_id: dict[uuid.UUID, dict[str, Any]] = {}
            if unique_item_version_ids:
                ver_rows = await db.fetch(
                    """
                    SELECT
                        iv.id,
                        iv.item_id,
                        iv.status,
                        i.deleted_at AS item_deleted_at,
                        i.lifecycle_status AS item_lifecycle_status,
                        i.current_version_id AS item_current_version_id
                    FROM item_versions iv
                    JOIN items i
                      ON i.id = iv.item_id
                     AND i.workspace_id = iv.workspace_id
                     AND i.user_id = iv.user_id
                    WHERE iv.id = ANY($1::uuid[])
                      AND iv.workspace_id = $2
                      AND iv.user_id = $3;
                    """,
                    unique_item_version_ids,
                    ws_id,
                    uid,
                )
                versions_by_id = {row["id"]: dict(row) for row in ver_rows}

            builds_by_id: dict[uuid.UUID, dict[str, Any]] = {}
            if unique_build_ids:
                build_rows = await db.fetch(
                    """
                    SELECT
                        b.id,
                        b.item_id,
                        b.item_version_id,
                        b.state,
                        i.deleted_at AS item_deleted_at,
                        i.lifecycle_status AS item_lifecycle_status,
                        i.active_knowledge_build_id
                    FROM knowledge_index_builds b
                    JOIN items i
                      ON i.id = b.item_id
                     AND i.workspace_id = b.workspace_id
                     AND i.user_id = b.user_id
                    WHERE b.id = ANY($1::uuid[])
                      AND b.workspace_id = $2
                      AND b.user_id = $3;
                    """,
                    unique_build_ids,
                    ws_id,
                    uid,
                )
                builds_by_id = {row["id"]: dict(row) for row in build_rows}

            chunks_by_id: dict[uuid.UUID, dict[str, Any]] = {}
            if unique_chunk_ids:
                chunk_rows = await db.fetch(
                    """
                    SELECT
                        kc.id,
                        kc.build_id,
                        kc.item_id,
                        kc.item_version_id,
                        kc.source_revision_id,
                        b.state AS build_state,
                        i.deleted_at AS item_deleted_at,
                        i.lifecycle_status AS item_lifecycle_status,
                        i.current_version_id AS item_current_version_id,
                        i.active_knowledge_build_id AS item_active_build_id,
                        ksr.deleted_at AS source_deleted_at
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
                    WHERE kc.id = ANY($1::uuid[])
                      AND kc.workspace_id = $2
                      AND kc.user_id = $3;
                    """,
                    unique_chunk_ids,
                    ws_id,
                    uid,
                )
                chunks_by_id = {row["id"]: dict(row) for row in chunk_rows}

            gen_builds_by_id: dict[uuid.UUID, dict[str, Any]] = {}
            gen_item_versions: set[tuple[uuid.UUID, uuid.UUID]] = set()
            gen_version_ids: set[uuid.UUID] = set()
            if gen_id is not None:
                gen_rows = await db.fetch(
                    """
                    SELECT kgb.build_id, kgb.item_id, kgb.item_version_id, kgb.source_revision_id,
                           b.state AS build_state
                    FROM knowledge_generation_builds kgb
                    JOIN knowledge_index_builds b
                      ON b.id = kgb.build_id
                     AND b.workspace_id = kgb.workspace_id
                     AND b.user_id = kgb.user_id
                    WHERE kgb.generation_id = $1
                      AND kgb.workspace_id = $2
                      AND kgb.user_id = $3
                      AND kgb.is_active = TRUE;
                    """,
                    gen_id,
                    ws_id,
                    uid,
                )
                for grow in gen_rows:
                    gen_builds_by_id[grow["build_id"]] = dict(grow)
                    gen_item_versions.add((grow["item_id"], grow["item_version_id"]))
                    gen_version_ids.add(grow["item_version_id"])

        for ref in normalized_refs:
            src_rev_id = ref["source_revision_id"]
            item_uuid = ref["item_id"]
            item_ver_uuid = ref["item_version_id"]
            build_uuid = ref["build_id"]
            chunk_uuid = ref["chunk_id"]
            is_historical = ref["is_historical"]

            if src_rev_id is not None and src_rev_id not in active_source_rev_ids:
                stale_reasons.append(
                    {
                        "reason": "SOURCE_UNAVAILABLE",
                        "source_revision_id": str(src_rev_id),
                    }
                )

            if not is_historical:
                if item_uuid is not None:
                    item_row = items_by_id.get(item_uuid)
                    if (
                        item_row is None
                        or item_row["deleted_at"] is not None
                        or item_row["lifecycle_status"] != "INDEXED"
                    ):
                        stale_reasons.append(
                            {
                                "reason": "ITEM_UNAVAILABLE",
                                "item_id": str(item_uuid),
                            }
                        )
                    elif gen_id is not None:
                        if (
                            item_ver_uuid is not None
                            and (item_uuid, item_ver_uuid) not in gen_item_versions
                        ):
                            stale_reasons.append(
                                {
                                    "reason": "ITEM_VERSION_CHANGED",
                                    "item_id": str(item_uuid),
                                    "expected_item_version_id": str(item_ver_uuid),
                                    "actual_item_version_id": None,
                                }
                            )
                        if build_uuid is not None:
                            g_row = gen_builds_by_id.get(build_uuid)
                            if (
                                g_row is None
                                or g_row["item_id"] != item_uuid
                                or g_row["build_state"] not in ("VALIDATED", "ACTIVE")
                            ):
                                stale_reasons.append(
                                    {
                                        "reason": "BUILD_CHANGED",
                                        "item_id": str(item_uuid),
                                        "expected_build_id": str(build_uuid),
                                        "actual_build_id": None,
                                        "actual_build_state": (
                                            g_row["build_state"] if g_row is not None else None
                                        ),
                                    }
                                )
                    else:
                        if (
                            item_ver_uuid is not None
                            and item_row["current_version_id"] != item_ver_uuid
                        ):
                            actual_ver = item_row["current_version_id"]
                            stale_reasons.append(
                                {
                                    "reason": "ITEM_VERSION_CHANGED",
                                    "item_id": str(item_uuid),
                                    "expected_item_version_id": str(item_ver_uuid),
                                    "actual_item_version_id": (
                                        str(actual_ver)
                                        if actual_ver is not None
                                        else None
                                    ),
                                }
                            )
                        if build_uuid is not None and (
                            item_row["active_knowledge_build_id"] != build_uuid
                            or item_row["active_build_state"] != "ACTIVE"
                        ):
                            actual_bid = item_row["active_knowledge_build_id"]
                            stale_reasons.append(
                                {
                                    "reason": "BUILD_CHANGED",
                                    "item_id": str(item_uuid),
                                    "expected_build_id": str(build_uuid),
                                    "actual_build_id": (
                                        str(actual_bid)
                                        if actual_bid is not None
                                        else None
                                    ),
                                    "actual_build_state": item_row[
                                        "active_build_state"
                                    ],
                                }
                            )
                else:
                    if item_ver_uuid is not None:
                        ver_row = versions_by_id.get(item_ver_uuid)
                        ver_ok = (
                            ver_row is not None
                            and ver_row["item_deleted_at"] is None
                            and ver_row["item_lifecycle_status"] == "INDEXED"
                            and (
                                (item_ver_uuid in gen_version_ids)
                                if gen_id is not None
                                else (ver_row["item_current_version_id"] == item_ver_uuid)
                            )
                        )
                        if not ver_ok:
                            actual_ver = (
                                ver_row["item_current_version_id"]
                                if ver_row is not None
                                else None
                            )
                            stale_reasons.append(
                                {
                                    "reason": "ITEM_VERSION_CHANGED",
                                    "expected_item_version_id": str(item_ver_uuid),
                                    "actual_item_version_id": (
                                        str(actual_ver)
                                        if actual_ver is not None
                                        else None
                                    ),
                                }
                            )
                    if build_uuid is not None:
                        b_row = builds_by_id.get(build_uuid)
                        build_ok = (
                            b_row is not None
                            and b_row["item_deleted_at"] is None
                            and b_row["item_lifecycle_status"] == "INDEXED"
                            and (
                                item_ver_uuid is None
                                or b_row["item_version_id"] == item_ver_uuid
                            )
                            and (
                                (
                                    build_uuid in gen_builds_by_id
                                    and b_row["state"] in ("VALIDATED", "ACTIVE")
                                )
                                if gen_id is not None
                                else (
                                    b_row["state"] == "ACTIVE"
                                    and b_row["active_knowledge_build_id"] == build_uuid
                                )
                            )
                        )
                        if not build_ok:
                            actual_bid = (
                                b_row["active_knowledge_build_id"]
                                if b_row is not None
                                else None
                            )
                            stale_reasons.append(
                                {
                                    "reason": "BUILD_CHANGED",
                                    "expected_build_id": str(build_uuid),
                                    "actual_build_id": (
                                        str(actual_bid)
                                        if actual_bid is not None
                                        else None
                                    ),
                                    "actual_build_state": (
                                        b_row["state"] if b_row is not None else None
                                    ),
                                }
                            )

                if chunk_uuid is not None:
                    c_row = chunks_by_id.get(chunk_uuid)
                    chunk_build_ok = (
                        c_row is not None
                        and (
                            (
                                c_row["build_id"] in gen_builds_by_id
                                and c_row["build_state"] in ("VALIDATED", "ACTIVE")
                            )
                            if gen_id is not None
                            else (
                                c_row["build_state"] == "ACTIVE"
                                and c_row["item_active_build_id"] == c_row["build_id"]
                                and c_row["item_current_version_id"] == c_row["item_version_id"]
                            )
                        )
                    )
                    chunk_ok = (
                        c_row is not None
                        and c_row["source_deleted_at"] is None
                        and c_row["item_deleted_at"] is None
                        and c_row["item_lifecycle_status"] == "INDEXED"
                        and chunk_build_ok
                        and (src_rev_id is None or c_row["source_revision_id"] == src_rev_id)
                        and (item_uuid is None or c_row["item_id"] == item_uuid)
                        and (
                            item_ver_uuid is None
                            or c_row["item_version_id"] == item_ver_uuid
                        )
                        and (build_uuid is None or c_row["build_id"] == build_uuid)
                    )
                    if not chunk_ok:
                        stale_reasons.append(
                            {
                                "reason": "CHUNK_UNAVAILABLE",
                                "chunk_id": str(chunk_uuid),
                            }
                        )
            else:
                if item_uuid is not None:
                    item_row = items_by_id.get(item_uuid)
                    if (
                        item_row is None
                        or item_row["deleted_at"] is not None
                        or item_row["lifecycle_status"] == "DELETED"
                    ):
                        stale_reasons.append(
                            {
                                "reason": "ITEM_UNAVAILABLE",
                                "item_id": str(item_uuid),
                            }
                        )
                if item_ver_uuid is not None:
                    ver_row = versions_by_id.get(item_ver_uuid)
                    if (
                        ver_row is None
                        or ver_row["status"] in ("DELETED", "DISCARDED")
                        or ver_row["item_deleted_at"] is not None
                        or ver_row["item_lifecycle_status"] == "DELETED"
                        or (item_uuid is not None and ver_row["item_id"] != item_uuid)
                    ):
                        stale_reasons.append(
                            {
                                "reason": "ITEM_VERSION_UNAVAILABLE",
                                "item_version_id": str(item_ver_uuid),
                            }
                        )
                if chunk_uuid is not None:
                    c_row = chunks_by_id.get(chunk_uuid)
                    chunk_ok = (
                        c_row is not None
                        and c_row["source_deleted_at"] is None
                        and c_row["item_deleted_at"] is None
                        and c_row["item_lifecycle_status"] != "DELETED"
                        and (src_rev_id is None or c_row["source_revision_id"] == src_rev_id)
                        and (item_uuid is None or c_row["item_id"] == item_uuid)
                        and (
                            item_ver_uuid is None
                            or c_row["item_version_id"] == item_ver_uuid
                        )
                        and (build_uuid is None or c_row["build_id"] == build_uuid)
                    )
                    if not chunk_ok:
                        stale_reasons.append(
                            {
                                "reason": "CHUNK_UNAVAILABLE",
                                "chunk_id": str(chunk_uuid),
                            }
                        )

        return {
            "valid": len(stale_reasons) == 0,
            "stale_reasons": stale_reasons,
            "checked_at": utc_now().isoformat(),
            "workspace_knowledge_revision": current_knowledge_revision,
        }

    # ------------------------------------------------------------------
    # Stage 11.1 Backend Evidence Inspection (P11.S1.T3)
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_span_intervals(source_spans: Sequence[Any]) -> list[tuple[int, int]]:
        intervals: list[tuple[int, int]] = []
        for span in source_spans:
            if not isinstance(span, Mapping):
                continue
            start_val = span.get("start", span.get("char_start"))
            end_val = span.get("end", span.get("char_end"))
            if start_val is None or end_val is None:
                continue
            try:
                start_i = int(start_val)
                end_i = int(end_val)
            except (TypeError, ValueError):
                continue
            if start_i >= 0 and end_i > start_i:
                intervals.append((start_i, end_i))
        return intervals

    async def get_evidence_inspection(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        evidence_id: uuid.UUID | str,
        version_id: uuid.UUID | str | None = None,
        source_revision_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch tenant-scoped evidence details for a v2 knowledge chunk or legacy memory chunk."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)
        ev_uuid = as_uuid(evidence_id)
        ver_uuid = as_uuid(version_id) if version_id is not None else None
        src_rev_uuid = (
            as_uuid(source_revision_id) if source_revision_id is not None else None
        )

        async with borrow_conn(self._pool, conn) as db:
            item_row = await db.fetchrow(
                """
                SELECT
                    id,
                    title,
                    source_kind,
                    canonical_url,
                    lifecycle_status,
                    current_version_id,
                    active_knowledge_build_id
                FROM items
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL
                  AND lifecycle_status NOT IN ('DELETED', 'DISCARDED');
                """,
                iid,
                ws_id,
                uid,
            )
            if item_row is None:
                return None

            target_version_id = (
                ver_uuid if ver_uuid is not None else item_row["current_version_id"]
            )
            if target_version_id is None:
                return None

            version_row = await db.fetchrow(
                """
                SELECT
                    id,
                    item_id,
                    version_number,
                    title,
                    status,
                    created_at
                FROM item_versions
                WHERE id = $1
                  AND item_id = $2
                  AND workspace_id = $3
                  AND user_id = $4
                  AND status NOT IN ('DELETED', 'DISCARDED');
                """,
                target_version_id,
                iid,
                ws_id,
                uid,
            )
            if version_row is None:
                return None

            build_filter_sql = (
                "b.state = 'ACTIVE' AND i.active_knowledge_build_id = b.id"
                if ver_uuid is None
                else "b.state IN ('ACTIVE', 'VALIDATED')"
            )
            kc_sql = f"""
                SELECT
                    kc.id AS chunk_id,
                    kc.build_id,
                    kc.item_id,
                    kc.item_version_id,
                    kc.source_revision_id,
                    kc.chunk_index,
                    kc.exact_text,
                    kc.contextual_prefix,
                    kc.section_heading_path,
                    kc.source_spans,
                    b.state AS build_state,
                    ksr.source_kind AS rev_source_kind,
                    COALESCE(ksr.ingested_at, ksr.created_at) AS source_created_at,
                    {_V2_SOURCE_FILENAME_SQL} AS filename,
                    {_V2_SOURCE_URL_SQL} AS source_url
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
                  AND kc.item_id = $3
                  AND kc.item_version_id = $4
                  AND b.item_version_id = $4
                  AND (kc.id = $5 OR kc.qdrant_point_id = $5)
                  AND ($6::uuid IS NULL OR kc.source_revision_id = $6)
                  AND ksr.deleted_at IS NULL
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status NOT IN ('DELETED', 'DISCARDED')
                  AND ({build_filter_sql})
                ORDER BY
                    (b.id = i.active_knowledge_build_id) DESC NULLS LAST,
                    (b.state = 'ACTIVE') DESC,
                    b.activated_at DESC NULLS LAST,
                    b.created_at DESC,
                    kc.created_at DESC
                LIMIT 1;
            """
            kc_row = await db.fetchrow(
                kc_sql,
                ws_id,
                uid,
                iid,
                target_version_id,
                ev_uuid,
                src_rev_uuid,
            )

            if kc_row is not None:
                is_historical = (
                    target_version_id != item_row["current_version_id"]
                    or kc_row["build_state"] != "ACTIVE"
                    or item_row["active_knowledge_build_id"] != kc_row["build_id"]
                )
                rev_number_val = await db.fetchval(
                    """
                    WITH RECURSIVE rev_chain AS (
                        SELECT
                            ksr_base.id,
                            ksr_base.predecessor_revision_id,
                            1 AS depth,
                            ARRAY[ksr_base.id] AS visited
                        FROM knowledge_source_revisions ksr_base
                        WHERE ksr_base.id = $1
                          AND ksr_base.workspace_id = $2
                          AND ksr_base.user_id = $3
                        UNION ALL
                        SELECT
                            ksr_prev.id,
                            ksr_prev.predecessor_revision_id,
                            rc.depth + 1,
                            rc.visited || ksr_prev.id
                        FROM rev_chain rc
                        JOIN knowledge_source_revisions ksr_prev
                          ON ksr_prev.id = rc.predecessor_revision_id
                         AND ksr_prev.workspace_id = $2
                         AND ksr_prev.user_id = $3
                        WHERE rc.predecessor_revision_id IS NOT NULL
                          AND NOT (ksr_prev.id = ANY(rc.visited))
                          AND rc.depth < 100
                    )
                    SELECT COALESCE(MAX(depth), 1)::int
                    FROM rev_chain;
                    """,
                    kc_row["source_revision_id"],
                    ws_id,
                    uid,
                )
                revision_number = int(rev_number_val or 1)
                section_heading_path = [
                    str(h)
                    for h in decode_jsonb(
                        kc_row["section_heading_path"], default=[]
                    )
                ]
                source_spans = [
                    dict(s)
                    for s in decode_jsonb(kc_row["source_spans"], default=[])
                    if isinstance(s, Mapping)
                ]
                chunk_intervals = self._extract_span_intervals(source_spans)

                assertion_rows = await db.fetch(
                    """
                    SELECT
                        ka.id AS assertion_id,
                        ka.source_revision_id,
                        ka.assertion_text,
                        ka.assertion_kind,
                        ka.polarity,
                        ka.verification_status,
                        ka.explicit_time,
                        ka.created_at,
                        mva.inclusion_status,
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
                        ae.id AS span_id,
                        ae.block_id,
                        kb.block_type,
                        ae.char_start,
                        ae.char_end,
                        ae.quotation,
                        kb.heading_path
                    FROM knowledge_assertions ka
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = ka.source_revision_id
                     AND ksr.workspace_id = ka.workspace_id
                     AND ksr.user_id = ka.user_id
                    LEFT JOIN memory_version_assertions mva
                      ON mva.assertion_id = ka.id
                     AND mva.item_version_id = $3
                     AND mva.workspace_id = ka.workspace_id
                     AND mva.user_id = ka.user_id
                    LEFT JOIN assertion_evidence ae
                      ON ae.assertion_id = ka.id
                     AND ae.source_revision_id = $4
                     AND ae.workspace_id = ka.workspace_id
                     AND ae.user_id = ka.user_id
                    LEFT JOIN knowledge_blocks kb
                      ON kb.id = ae.block_id
                     AND kb.workspace_id = ae.workspace_id
                     AND kb.user_id = ae.user_id
                    WHERE ka.workspace_id = $1
                      AND ka.user_id = $2
                      AND ka.source_revision_id = $4
                      AND ka.deleted_at IS NULL
                      AND ksr.deleted_at IS NULL
                      AND (mva.id IS NULL OR mva.inclusion_status IN ('INCLUDED', 'SUPERSEDED'))
                    ORDER BY
                        ka.created_at ASC,
                        ka.id ASC,
                        ae.char_start ASC NULLS LAST,
                        ae.id ASC NULLS LAST;
                    """,
                    ws_id,
                    uid,
                    target_version_id,
                    kc_row["source_revision_id"],
                )

                grouped_assertions: dict[uuid.UUID, dict[str, Any]] = {}
                for a_row in assertion_rows:
                    aid = a_row["assertion_id"]
                    entry = grouped_assertions.get(aid)
                    if entry is None:
                        inc_status = a_row["inclusion_status"]
                        if inc_status == "SUPERSEDED":
                            mapped_status = "SUPERSEDED"
                        elif is_historical or inc_status is None:
                            mapped_status = "HISTORICAL"
                        else:
                            mapped_status = "INCLUDED"
                        entry = {
                            "assertion_id": aid,
                            "source_revision_id": a_row["source_revision_id"],
                            "text": str(a_row["assertion_text"]),
                            "kind": str(a_row["assertion_kind"]),
                            "polarity": str(a_row["polarity"] or "affirmative"),
                            "verification_status": str(
                                a_row["verification_status"] or "PENDING"
                            ),
                            "status": mapped_status,
                            "superseded_by_assertion_id": a_row[
                                "superseded_by_assertion_id"
                            ],
                            "explicit_time": a_row["explicit_time"],
                            "all_excerpts": [],
                            "matching_excerpts": [],
                        }
                        grouped_assertions[aid] = entry

                    if a_row["span_id"] is not None:
                        c_start = int(a_row["char_start"])
                        c_end = int(a_row["char_end"])
                        excerpt_item = {
                            "span_id": a_row["span_id"],
                            "block_id": a_row["block_id"],
                            "block_type": a_row["block_type"],
                            "start": c_start,
                            "end": c_end,
                            "quotation": str(a_row["quotation"]),
                            "heading_path": [
                                str(h)
                                for h in decode_jsonb(
                                    a_row["heading_path"], default=[]
                                )
                            ],
                        }
                        entry["all_excerpts"].append(excerpt_item)
                        if not chunk_intervals or any(
                            min(c_end, s_end) > max(c_start, s_start)
                            for s_start, s_end in chunk_intervals
                        ):
                            entry["matching_excerpts"].append(excerpt_item)

                assertions: list[dict[str, Any]] = []
                for entry in grouped_assertions.values():
                    if chunk_intervals and entry["all_excerpts"] and not entry["matching_excerpts"]:
                        continue
                    excerpts = (
                        entry["matching_excerpts"]
                        if chunk_intervals
                        else entry["all_excerpts"]
                    )
                    assertions.append(
                        {
                            "assertion_id": entry["assertion_id"],
                            "source_revision_id": entry["source_revision_id"],
                            "text": entry["text"],
                            "kind": entry["kind"],
                            "polarity": entry["polarity"],
                            "verification_status": entry["verification_status"],
                            "status": entry["status"],
                            "superseded_by_assertion_id": entry[
                                "superseded_by_assertion_id"
                            ],
                            "explicit_time": entry["explicit_time"],
                            "evidence_excerpts": excerpts,
                        }
                    )

                title_val = (
                    version_row["title"]
                    or item_row["title"]
                    or "Untitled Memory"
                )
                return {
                    "item_id": kc_row["item_id"],
                    "evidence_id": str(ev_uuid),
                    "chunk_id": kc_row["chunk_id"],
                    "item_version_id": kc_row["item_version_id"],
                    "source_revision_id": kc_row["source_revision_id"],
                    "build_id": kc_row["build_id"],
                    "chunk_index": int(kc_row["chunk_index"]),
                    "title": str(title_val),
                    "filename": kc_row["filename"],
                    "source_url": kc_row["source_url"],
                    "source_kind": str(
                        kc_row["rev_source_kind"]
                        or item_row["source_kind"]
                        or "pasted_text"
                    ),
                    "revision_number": revision_number,
                    "version_number": int(version_row["version_number"] or 1),
                    "source_created_at": kc_row["source_created_at"],
                    "excerpt": str(kc_row["exact_text"]),
                    "contextual_prefix": str(kc_row["contextual_prefix"] or ""),
                    "section_heading_path": section_heading_path,
                    "source_spans": source_spans,
                    "assertions": assertions,
                    "is_historical": is_historical,
                    "is_legacy": False,
                    "available": True,
                }

            # Legacy fallback for pre-v2 memory_chunks (only when no source_revision_id filter
            # was passed and the evidence UUID does not belong to a v2 chunk).
            if src_rev_uuid is not None:
                return None

            if ver_uuid is None and version_row["status"] != "INDEXED":
                return None

            v2_chunk_exists = await db.fetchval(
                """
                SELECT 1
                FROM knowledge_chunks
                WHERE workspace_id = $1
                  AND user_id = $2
                  AND (id = $3 OR qdrant_point_id = $3)
                LIMIT 1;
                """,
                ws_id,
                uid,
                ev_uuid,
            )
            if v2_chunk_exists is not None:
                return None

            source_stats = await db.fetchrow(
                """
                SELECT
                    COUNT(*)::int AS total_sources,
                    COUNT(*) FILTER (WHERE ksr.deleted_at IS NULL)::int AS active_sources
                FROM memory_version_sources mvs
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = mvs.source_revision_id
                 AND ksr.workspace_id = mvs.workspace_id
                 AND ksr.user_id = mvs.user_id
                WHERE mvs.item_version_id = $1
                  AND mvs.workspace_id = $2
                  AND mvs.user_id = $3;
                """,
                target_version_id,
                ws_id,
                uid,
            )
            if (
                source_stats is not None
                and int(source_stats["total_sources"] or 0) > 0
                and int(source_stats["active_sources"] or 0) == 0
            ):
                return None

            mc_row = await db.fetchrow(
                """
                SELECT
                    mc.id AS chunk_id,
                    mc.item_id,
                    mc.item_version_id,
                    mc.chunk_index,
                    mc.source_filename,
                    mc.section_heading,
                    mc.page_number,
                    mc.char_start,
                    mc.char_end,
                    mc.chunk_text,
                    mc.created_at AS chunk_created_at,
                    us.original_filename AS upload_filename,
                    us.source_kind AS upload_source_kind,
                    us.created_at AS upload_created_at
                FROM memory_chunks mc
                LEFT JOIN upload_sources us
                  ON us.id = mc.upload_source_id
                 AND us.workspace_id = mc.workspace_id
                 AND us.user_id = mc.user_id
                WHERE mc.workspace_id = $1
                  AND mc.user_id = $2
                  AND mc.item_id = $3
                  AND mc.item_version_id = $4
                  AND (mc.id = $5 OR mc.qdrant_point_id = $5)
                  AND (
                      mc.upload_source_id IS NULL
                      OR (us.id IS NOT NULL AND us.deleted_at IS NULL)
                  )
                LIMIT 1;
                """,
                ws_id,
                uid,
                iid,
                target_version_id,
                ev_uuid,
            )
            if mc_row is None:
                return None

            section_heading_path = (
                [str(mc_row["section_heading"])]
                if mc_row["section_heading"]
                else []
            )
            legacy_spans: list[dict[str, Any]] = []
            if (
                mc_row["char_start"] is not None
                and mc_row["char_end"] is not None
                and int(mc_row["char_end"]) > int(mc_row["char_start"])
            ):
                span_entry: dict[str, Any] = {
                    "start": int(mc_row["char_start"]),
                    "end": int(mc_row["char_end"]),
                }
                if mc_row["page_number"] is not None:
                    span_entry["page_number"] = int(mc_row["page_number"])
                legacy_spans.append(span_entry)

            title_val = (
                version_row["title"]
                or item_row["title"]
                or "Untitled Memory"
            )
            return {
                "item_id": mc_row["item_id"],
                "evidence_id": str(ev_uuid),
                "chunk_id": mc_row["chunk_id"],
                "item_version_id": mc_row["item_version_id"],
                "source_revision_id": None,
                "build_id": None,
                "chunk_index": int(mc_row["chunk_index"]),
                "title": str(title_val),
                "filename": mc_row["upload_filename"] or mc_row["source_filename"],
                "source_url": item_row["canonical_url"],
                "source_kind": str(
                    mc_row["upload_source_kind"]
                    or item_row["source_kind"]
                    or "pasted_text"
                ),
                "revision_number": None,
                "version_number": int(version_row["version_number"] or 1),
                "source_created_at": (
                    mc_row["upload_created_at"]
                    or mc_row["chunk_created_at"]
                    or version_row["created_at"]
                ),
                "excerpt": str(mc_row["chunk_text"]),
                "contextual_prefix": "",
                "section_heading_path": section_heading_path,
                "source_spans": legacy_spans,
                "assertions": [],
                "is_historical": target_version_id != item_row["current_version_id"],
                "is_legacy": True,
                "available": True,
            }

    # ------------------------------------------------------------------
    # Legacy Backfill, Checkpoints & Safe Generation Rollback (P12.S1)
    # ------------------------------------------------------------------

    async def list_legacy_items_for_backfill(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 500,
        after_item_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List legacy INDEXED items without an active v2 build for backfill classification."""
        if isinstance(limit, bool) or int(limit) < 1:
            raise ValueError("limit must be a positive integer.")

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        after_uuid = as_uuid(after_item_id) if after_item_id is not None else None
        effective_limit = int(limit)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT
                    i.id AS item_id,
                    iv.id AS item_version_id,
                    i.current_version_id AS current_version_id,
                    i.workspace_id AS workspace_id,
                    i.user_id AS user_id,
                    COALESCE(NULLIF(iv.title, ''), i.title, '') AS title,
                    COALESCE(NULLIF(iv.summary, ''), i.summary, '') AS summary,
                    i.source_kind AS source_kind,
                    iv.extracted_text AS extracted_text,
                    idraft.raw_text_input AS raw_text_input,
                    COALESCE(us_agg.upload_sources, '[]'::jsonb) AS upload_sources,
                    us_primary.id AS upload_source_id,
                    us_primary.source_kind AS upload_source_kind,
                    us_primary.original_filename AS original_filename,
                    us_primary.storage_key AS storage_key,
                    us_primary.declared_mime AS declared_mime,
                    us_primary.detected_mime AS detected_mime,
                    COALESCE(idraft.id, us_primary.ingest_id) AS ingest_id,
                    i.lifecycle_status AS lifecycle_status,
                    iv.status AS version_status,
                    iv.version_number AS version_number,
                    i.deleted_at AS deleted_at,
                    i.active_knowledge_build_id AS active_knowledge_build_id,
                    COALESCE(mvs_latest.source_revision_id, idraft_ksr.id) AS source_revision_id,
                    COALESCE(corr_stats.correction_count, 0)::int AS current_correction_revision
                FROM items i
                JOIN item_versions iv
                  ON iv.id = i.current_version_id
                 AND iv.item_id = i.id
                 AND iv.workspace_id = i.workspace_id
                 AND iv.user_id = i.user_id
                LEFT JOIN LATERAL (
                    SELECT
                        d.id,
                        d.raw_text_input,
                        d.source_revision_id
                    FROM ingest_drafts d
                    WHERE d.workspace_id = i.workspace_id
                      AND d.user_id = i.user_id
                      AND (
                          d.item_version_id = iv.id
                          OR (d.item_version_id IS NULL AND d.item_id = i.id)
                      )
                    ORDER BY
                        CASE WHEN d.item_version_id = iv.id THEN 0 ELSE 1 END ASC,
                        d.updated_at DESC,
                        d.created_at DESC,
                        d.id DESC
                    LIMIT 1
                ) idraft ON TRUE
                LEFT JOIN LATERAL (
                    SELECT
                        us.id,
                        us.ingest_id,
                        us.source_kind,
                        us.original_filename,
                        us.storage_key,
                        us.declared_mime,
                        us.detected_mime
                    FROM upload_sources us
                    WHERE us.workspace_id = i.workspace_id
                      AND us.user_id = i.user_id
                      AND us.deleted_at IS NULL
                      AND (
                          us.item_version_id = iv.id
                          OR us.item_id = i.id
                          OR (idraft.id IS NOT NULL AND us.ingest_id = idraft.id)
                      )
                    ORDER BY
                        CASE
                            WHEN us.item_version_id = iv.id THEN 0
                            WHEN us.item_id = i.id THEN 1
                            ELSE 2
                        END ASC,
                        us.created_at DESC,
                        us.id DESC
                    LIMIT 1
                ) us_primary ON TRUE
                LEFT JOIN LATERAL (
                    SELECT jsonb_agg(
                        jsonb_build_object(
                            'id', us.id::text,
                            'ingest_id', us.ingest_id::text,
                            'source_kind', us.source_kind,
                            'original_filename', us.original_filename,
                            'declared_mime', us.declared_mime,
                            'detected_mime', us.detected_mime,
                            'storage_key', us.storage_key,
                            'sha256_hash', us.sha256_hash,
                            'extraction_status', us.extraction_status
                        )
                        ORDER BY
                            CASE
                                WHEN us.item_version_id = iv.id THEN 0
                                WHEN us.item_id = i.id THEN 1
                                ELSE 2
                            END ASC,
                            us.created_at DESC,
                            us.id DESC
                    ) AS upload_sources
                    FROM upload_sources us
                    WHERE us.workspace_id = i.workspace_id
                      AND us.user_id = i.user_id
                      AND us.deleted_at IS NULL
                      AND (
                          us.item_version_id = iv.id
                          OR us.item_id = i.id
                          OR (idraft.id IS NOT NULL AND us.ingest_id = idraft.id)
                      )
                ) us_agg ON TRUE
                LEFT JOIN LATERAL (
                    SELECT mvs.source_revision_id
                    FROM memory_version_sources mvs
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = mvs.source_revision_id
                     AND ksr.workspace_id = mvs.workspace_id
                     AND ksr.user_id = mvs.user_id
                    WHERE mvs.item_version_id = iv.id
                      AND mvs.workspace_id = i.workspace_id
                      AND mvs.user_id = i.user_id
                      AND ksr.deleted_at IS NULL
                    ORDER BY mvs.created_at DESC, mvs.source_revision_id DESC
                    LIMIT 1
                ) mvs_latest ON TRUE
                LEFT JOIN knowledge_source_revisions idraft_ksr
                  ON idraft_ksr.id = idraft.source_revision_id
                 AND idraft_ksr.workspace_id = i.workspace_id
                 AND idraft_ksr.user_id = i.user_id
                 AND idraft_ksr.deleted_at IS NULL
                LEFT JOIN LATERAL (
                    SELECT COUNT(*)::int AS correction_count
                    FROM memory_version_sources mvs_c
                    JOIN knowledge_source_revisions ksr_c
                      ON ksr_c.id = mvs_c.source_revision_id
                     AND ksr_c.workspace_id = mvs_c.workspace_id
                     AND ksr_c.user_id = mvs_c.user_id
                    WHERE mvs_c.item_version_id = iv.id
                      AND mvs_c.workspace_id = i.workspace_id
                      AND mvs_c.user_id = i.user_id
                      AND ksr_c.deleted_at IS NULL
                      AND (
                          ksr_c.source_kind = 'correction'
                          OR ksr_c.provenance_quality = 'user_correction'
                      )
                ) corr_stats ON TRUE
                WHERE i.workspace_id = $1
                  AND i.user_id = $2
                  AND i.deleted_at IS NULL
                  AND i.lifecycle_status = 'INDEXED'
                  AND i.active_knowledge_build_id IS NULL
                  AND ($3::uuid IS NULL OR i.id > $3::uuid)
                ORDER BY i.id ASC
                LIMIT $4;
                """,
                ws_id,
                uid,
                after_uuid,
                effective_limit,
            )

            results: list[dict[str, Any]] = []
            for row in rows:
                data = dict(row)
                data["upload_sources"] = decode_jsonb(
                    data.get("upload_sources"), default=[]
                )
                results.append(data)
            return results

    async def create_backfill_source_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        ingest_id: uuid.UUID | str | None = None,
        source_kind: str,
        exact_text: str,
        exact_sha256: str,
        approx_fingerprint: str | None = None,
        provenance_quality: str = "exact_original",
        metadata: Mapping[str, Any] | None = None,
        source_revision_id: uuid.UUID | str | None = None,
        ingested_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Insert or reuse an immutable backfill source revision without mutating title/summary."""
        if not isinstance(exact_text, str) or not exact_text:
            raise ValueError("exact_text must be a non-empty string.")
        if not isinstance(exact_sha256, str) or not exact_sha256.strip():
            raise ValueError("exact_sha256 must be a non-empty string.")

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)
        ver_id = as_uuid(item_version_id)
        ing_id = as_uuid(ingest_id) if ingest_id is not None else None
        clean_sha = exact_sha256.strip()
        target_rev_id = (
            as_uuid(source_revision_id)
            if source_revision_id is not None
            else uuid.uuid5(
                _LEGACY_BACKFILL_UUID_NAMESPACE,
                f"legacy-backfill-rev:{ver_id}:{clean_sha}",
            )
        )
        ts = utc_now(ingested_at)

        rev_meta: dict[str, Any] = dict(metadata) if metadata is not None else {}
        rev_meta.setdefault("provenance_quality", provenance_quality)
        rev_meta["backfill"] = True
        rev_meta["item_id"] = str(iid)
        rev_meta["item_version_id"] = str(ver_id)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            ver_exists = await db.fetchval(
                """
                SELECT id FROM item_versions
                WHERE id = $1
                  AND item_id = $2
                  AND workspace_id = $3
                  AND user_id = $4;
                """,
                ver_id,
                iid,
                ws_id,
                uid,
            )
            if ver_exists is None:
                raise LookupError(
                    f"Item version {ver_id} for item {iid} not found for tenant."
                )

            if ing_id is not None:
                ingest_exists = await db.fetchval(
                    """
                    SELECT id FROM ingest_drafts
                    WHERE id = $1
                      AND workspace_id = $2
                      AND user_id = $3;
                    """,
                    ing_id,
                    ws_id,
                    uid,
                )
                if ingest_exists is None:
                    raise LookupError(f"Ingest draft {ing_id} not found for tenant.")

            existing_by_id = await db.fetchrow(
                """
                SELECT * FROM knowledge_source_revisions
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3;
                """,
                target_rev_id,
                ws_id,
                uid,
            )
            if existing_by_id is not None:
                if existing_by_id["deleted_at"] is not None:
                    raise ImmutableSourceRevisionError(
                        f"Backfill source revision {target_rev_id} is deleted and cannot be reused."
                    )
                if (
                    existing_by_id["exact_sha256"] != clean_sha
                    or existing_by_id["exact_text"] != exact_text
                ):
                    raise ImmutableSourceRevisionError(
                        f"Backfill source revision {target_rev_id} already exists with a different payload."
                    )
                await db.execute(
                    """
                    INSERT INTO memory_version_sources (
                        item_version_id, source_revision_id,
                        workspace_id, user_id, source_role, created_at
                    )
                    VALUES ($1, $2, $3, $4, 'primary', $5)
                    ON CONFLICT (item_version_id, source_revision_id) DO NOTHING;
                    """,
                    ver_id,
                    existing_by_id["id"],
                    ws_id,
                    uid,
                    ts,
                )
                return _row_to_source_revision(existing_by_id)

            if source_revision_id is None:
                existing_linked = await db.fetchrow(
                    """
                    SELECT ksr.*
                    FROM memory_version_sources mvs
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = mvs.source_revision_id
                     AND ksr.workspace_id = mvs.workspace_id
                     AND ksr.user_id = mvs.user_id
                    WHERE mvs.item_version_id = $1
                      AND mvs.workspace_id = $2
                      AND mvs.user_id = $3
                      AND ksr.deleted_at IS NULL
                      AND ksr.exact_sha256 = $4
                      AND ksr.exact_text = $5
                      AND (
                          COALESCE((ksr.metadata->>'backfill')::boolean, FALSE)
                          OR COALESCE((ksr.metadata->>'legacy_backfill')::boolean, FALSE)
                      )
                    ORDER BY ksr.created_at ASC
                    LIMIT 1;
                    """,
                    ver_id,
                    ws_id,
                    uid,
                    clean_sha,
                    exact_text,
                )
                if existing_linked is not None:
                    return _row_to_source_revision(existing_linked)

            inserted = await db.fetchrow(
                """
                INSERT INTO knowledge_source_revisions (
                    id, workspace_id, user_id, ingest_id, source_kind,
                    exact_text, exact_sha256, approx_fingerprint,
                    predecessor_revision_id, provenance_quality,
                    ingested_at, metadata, created_at
                )
                VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7, $8,
                    NULL, $9,
                    $10, $11::jsonb, $12
                )
                RETURNING *;
                """,
                target_rev_id,
                ws_id,
                uid,
                ing_id,
                source_kind,
                exact_text,
                clean_sha,
                approx_fingerprint,
                provenance_quality,
                ts,
                encode_jsonb(rev_meta, default={}),
                ts,
            )
            assert inserted is not None

            await db.execute(
                """
                INSERT INTO memory_version_sources (
                    item_version_id, source_revision_id,
                    workspace_id, user_id, source_role, created_at
                )
                VALUES ($1, $2, $3, $4, 'primary', $5)
                ON CONFLICT (item_version_id, source_revision_id) DO NOTHING;
                """,
                ver_id,
                inserted["id"],
                ws_id,
                uid,
                ts,
            )
            return _row_to_source_revision(inserted)

    async def get_backfill_checkpoint(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        manifest_fingerprint: str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Read backfill checkpoint state from item_versions.model_metadata."""
        if not isinstance(manifest_fingerprint, str) or not manifest_fingerprint.strip():
            raise ValueError("manifest_fingerprint must be a non-empty string.")

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ver_id = as_uuid(item_version_id)
        fp = manifest_fingerprint.strip()

        async with borrow_conn(self._pool, conn) as db:
            raw = await db.fetchval(
                """
                SELECT model_metadata->'backfill_checkpoints'->$4
                FROM item_versions
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3;
                """,
                ver_id,
                ws_id,
                uid,
                fp,
            )
            if raw is None:
                return None
            decoded = decode_jsonb(raw, default=None)
            return dict(decoded) if isinstance(decoded, Mapping) else None

    async def save_backfill_checkpoint(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        manifest_fingerprint: str,
        source_revision_id: uuid.UUID | str | None,
        build_id: uuid.UUID | str | None,
        status: str,
        provenance_quality: str,
        action: str,
        details: Mapping[str, Any] | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Atomically persist backfill checkpoint in item_versions.model_metadata via jsonb_set."""
        if not isinstance(manifest_fingerprint, str) or not manifest_fingerprint.strip():
            raise ValueError("manifest_fingerprint must be a non-empty string.")

        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)
        ver_id = as_uuid(item_version_id)
        fp = manifest_fingerprint.strip()
        ts = utc_now(now)

        checkpoint_payload: dict[str, Any] = {
            "workspace_id": str(ws_id),
            "user_id": str(uid),
            "item_id": str(iid),
            "item_version_id": str(ver_id),
            "manifest_fingerprint": fp,
            "source_revision_id": (
                str(as_uuid(source_revision_id))
                if source_revision_id is not None
                else None
            ),
            "build_id": str(as_uuid(build_id)) if build_id is not None else None,
            "status": str(status),
            "provenance_quality": str(provenance_quality),
            "action": str(action),
            "details": dict(details) if details is not None else {},
            "updated_at": ts.isoformat(),
        }

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            raw_saved = await db.fetchval(
                """
                UPDATE item_versions
                SET model_metadata = jsonb_set(
                    CASE
                        WHEN jsonb_typeof(COALESCE(model_metadata, '{}'::jsonb)->'backfill_checkpoints') = 'object'
                            THEN COALESCE(model_metadata, '{}'::jsonb)
                        ELSE jsonb_set(
                            COALESCE(model_metadata, '{}'::jsonb),
                            '{backfill_checkpoints}',
                            '{}'::jsonb,
                            true
                        )
                    END,
                    ARRAY['backfill_checkpoints', $5::text],
                    $6::jsonb,
                    true
                )
                WHERE id = $1
                  AND item_id = $2
                  AND workspace_id = $3
                  AND user_id = $4
                RETURNING model_metadata->'backfill_checkpoints'->$5;
                """,
                ver_id,
                iid,
                ws_id,
                uid,
                fp,
                encode_jsonb(checkpoint_payload, default={}),
            )
            if raw_saved is None:
                raise LookupError(
                    f"Item version {ver_id} for item {iid} not found for tenant."
                )
            decoded = decode_jsonb(raw_saved, default=checkpoint_payload)
            return dict(decoded) if isinstance(decoded, Mapping) else checkpoint_payload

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

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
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
