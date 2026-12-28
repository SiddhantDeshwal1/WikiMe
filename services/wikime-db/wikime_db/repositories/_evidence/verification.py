"""Pre-release evidence revision recheck and inspection assembly."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import asyncpg

from wikime_db.repositories._base import as_uuid, borrow_conn, decode_jsonb, utc_now
from wikime_db.repositories._evidence.sql import (
    _V2_SOURCE_FILENAME_SQL,
    _V2_SOURCE_URL_SQL,
)


class EvidenceVerificationRepository:
    """Pre-release evidence revision recheck and inspection assembly."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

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
