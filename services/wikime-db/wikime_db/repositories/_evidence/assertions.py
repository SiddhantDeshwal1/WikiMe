"""Blocks, assertions, evidence spans, relationships, and version links."""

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
from wikime_db.repositories._evidence.sql import (
    _row_to_assertion,
    _row_to_block,
    _row_to_relationship,
)


class AssertionsEvidenceRepository:
    """Blocks, assertions, evidence spans, relationships, and version links."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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
