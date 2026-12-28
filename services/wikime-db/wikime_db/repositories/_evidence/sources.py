"""Source revisions, immutability guards, and raw snippet reads."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, NoReturn

import asyncpg

from wikime_db.hashing import compute_approx_fingerprint, compute_exact_source_sha256
from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    encode_jsonb,
    in_tx,
    utc_now,
)
from wikime_db.repositories._evidence.errors import ImmutableSourceRevisionError
from wikime_db.repositories._evidence.sql import _row_to_source_revision


class SourceRevisionsRepository:
    """Source revisions, immutability guards, and raw snippet reads."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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
