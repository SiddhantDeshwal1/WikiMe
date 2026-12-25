"""Repository for knowledge generations, generation build manifests, and workspace route CAS."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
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

VALID_GENERATION_STATUSES: frozenset[str] = frozenset(
    {"BUILDING", "VALIDATED", "ACTIVE", "ROLLBACK", "RETIRED"}
)

VALID_PARITY_STATUSES: frozenset[str] = frozenset(
    {"PENDING", "PASSED", "FAILED"}
)

SWITCHABLE_GENERATION_STATUSES: frozenset[str] = frozenset(
    {"VALIDATED", "ACTIVE", "ROLLBACK"}
)


@dataclass(frozen=True)
class GenerationRouteSnapshot:
    """Immutable snapshot of a workspace's active generation route and embedding metadata."""

    workspace_id: uuid.UUID
    generation_id: uuid.UUID
    generation_label: str
    collection_name: str
    embedding_provider: str
    embedding_model: str
    embedding_fingerprint: str
    embedding_dimension: int
    route_version: int
    previous_generation_id: uuid.UUID | None = None
    dual_index_generation_id: uuid.UUID | None = None


@asynccontextmanager
async def _in_tx(db: asyncpg.Connection) -> AsyncIterator[asyncpg.Connection]:
    if db.is_in_transaction():
        yield db
        return
    async with db.transaction():
        yield db


def _row_to_generation(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["parity_report"] = decode_jsonb(data.get("parity_report"), default={})
    return data


def _row_to_generation_build(row: asyncpg.Record) -> dict[str, Any]:
    return dict(row)


def _row_to_route_snapshot(row: asyncpg.Record) -> GenerationRouteSnapshot:
    return GenerationRouteSnapshot(
        workspace_id=row["workspace_id"],
        generation_id=row["generation_id"],
        generation_label=row["generation_label"],
        collection_name=row["collection_name"],
        embedding_provider=row["embedding_provider"],
        embedding_model=row["embedding_model"],
        embedding_fingerprint=row["embedding_fingerprint"],
        embedding_dimension=int(row["embedding_dimension"]),
        route_version=int(row["route_version"]),
        previous_generation_id=row["previous_generation_id"],
        dual_index_generation_id=row["dual_index_generation_id"],
    )


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = str(value).strip() if value is not None else ""
    if not cleaned:
        raise ValueError(f"{field_name} must be a non-empty string.")
    return cleaned


class KnowledgeGenerationsRepository:
    """Authoritative repository for knowledge_generations, manifests, and workspace route CAS."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def create_or_get_generation(
        self,
        *,
        generation_label: str,
        collection_name: str,
        embedding_provider: str,
        embedding_model: str,
        embedding_fingerprint: str,
        embedding_dimension: int,
        status: str = "BUILDING",
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Idempotently create a generation or return the existing row after verifying identity."""
        label = _require_non_empty(generation_label, "generation_label")
        collection = _require_non_empty(collection_name, "collection_name")
        provider = _require_non_empty(embedding_provider, "embedding_provider")
        model = _require_non_empty(embedding_model, "embedding_model")
        fingerprint = _require_non_empty(embedding_fingerprint, "embedding_fingerprint")
        dimension = int(embedding_dimension)
        if dimension <= 0:
            raise ValueError(
                f"embedding_dimension must be > 0, got {dimension}."
            )
        if status not in VALID_GENERATION_STATUSES:
            raise ValueError(
                f"Invalid generation status {status!r}; expected one of {sorted(VALID_GENERATION_STATUSES)}."
            )
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            inserted = await db.fetchrow(
                """
                INSERT INTO knowledge_generations (
                    generation_label,
                    collection_name,
                    embedding_provider,
                    embedding_model,
                    embedding_fingerprint,
                    embedding_dimension,
                    status,
                    created_at,
                    updated_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8)
                ON CONFLICT (generation_label) DO NOTHING
                RETURNING *;
                """,
                label,
                collection,
                provider,
                model,
                fingerprint,
                dimension,
                status,
                ts,
            )
            if inserted is not None:
                return _row_to_generation(inserted)

            existing = await db.fetchrow(
                """
                SELECT *
                FROM knowledge_generations
                WHERE generation_label = $1;
                """,
                label,
            )
            if existing is None:
                raise RuntimeError(
                    f"Generation {label!r} conflicted on insert but could not be read back."
                )

            mismatches: list[str] = []
            for field_name, expected_val in (
                ("collection_name", collection),
                ("embedding_dimension", dimension),
                ("embedding_fingerprint", fingerprint),
                ("embedding_model", model),
            ):
                actual_val = existing[field_name]
                if field_name == "embedding_dimension":
                    actual_val = int(actual_val)
                if actual_val != expected_val:
                    mismatches.append(
                        f"{field_name}: existing={actual_val!r} != requested={expected_val!r}"
                    )
            if mismatches:
                raise ValueError(
                    f"Generation {label!r} already exists with incompatible identity: "
                    + "; ".join(mismatches)
                )
            return _row_to_generation(existing)

    async def get_generation(
        self,
        *,
        generation_id: uuid.UUID | str | None = None,
        generation_label: str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch a generation by ID, label, or both."""
        if generation_id is None and generation_label is None:
            raise ValueError(
                "Either generation_id or generation_label must be provided."
            )

        async with borrow_conn(self._pool, conn) as db:
            if generation_id is not None and generation_label is not None:
                row = await db.fetchrow(
                    """
                    SELECT *
                    FROM knowledge_generations
                    WHERE id = $1 AND generation_label = $2;
                    """,
                    as_uuid(generation_id),
                    str(generation_label).strip(),
                )
            elif generation_id is not None:
                row = await db.fetchrow(
                    "SELECT * FROM knowledge_generations WHERE id = $1;",
                    as_uuid(generation_id),
                )
            else:
                row = await db.fetchrow(
                    "SELECT * FROM knowledge_generations WHERE generation_label = $1;",
                    str(generation_label).strip(),
                )
            return _row_to_generation(row) if row is not None else None

    async def record_generation_build(
        self,
        *,
        generation_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        is_active: bool = True,
        supersede_prior_versions: bool = False,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Upsert a generation build manifest entry keyed by (generation_id, item_id, source_revision_id).

        When ``is_active=True`` and ``supersede_prior_versions=True``, any prior active
        entries for the same ``(generation_id, workspace_id, user_id, item_id)`` pointing
        to a different ``item_version_id`` are atomically deactivated so superseded
        revisions do not remain searchable alongside the new version.
        """
        gen_id = as_uuid(generation_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)
        ivid = as_uuid(item_version_id)
        srid = as_uuid(source_revision_id)
        bid = as_uuid(build_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            tx = (
                contextlib.nullcontext()
                if db.is_in_transaction()
                else db.transaction()
            )
            async with tx:
                if bool(is_active) and bool(supersede_prior_versions):
                    await db.execute(
                        """
                        UPDATE knowledge_generation_builds
                        SET is_active = FALSE
                        WHERE generation_id = $1
                          AND workspace_id = $2
                          AND user_id = $3
                          AND item_id = $4
                          AND item_version_id <> $5
                          AND is_active = TRUE;
                        """,
                        gen_id,
                        ws_id,
                        uid,
                        iid,
                        ivid,
                    )
                row = await db.fetchrow(
                    """
                    INSERT INTO knowledge_generation_builds (
                        generation_id,
                        workspace_id,
                        user_id,
                        item_id,
                        item_version_id,
                        source_revision_id,
                        build_id,
                        is_active,
                        created_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                    ON CONFLICT (generation_id, item_id, source_revision_id) DO UPDATE
                    SET workspace_id = EXCLUDED.workspace_id,
                        user_id = EXCLUDED.user_id,
                        item_version_id = EXCLUDED.item_version_id,
                        build_id = EXCLUDED.build_id,
                        is_active = EXCLUDED.is_active
                    RETURNING *;
                    """,
                    gen_id,
                    ws_id,
                    uid,
                    iid,
                    ivid,
                    srid,
                    bid,
                    bool(is_active),
                    ts,
                )
                assert row is not None
                return _row_to_generation_build(row)

    async def list_generation_builds(
        self,
        *,
        generation_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
        active_only: bool = True,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List manifest build entries for a generation, optionally filtered by tenant and active flag."""
        gen_id = as_uuid(generation_id)
        ws_id = as_uuid(workspace_id) if workspace_id is not None else None
        uid = as_uuid(user_id) if user_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT *
                FROM knowledge_generation_builds
                WHERE generation_id = $1
                  AND ($2::uuid IS NULL OR workspace_id = $2)
                  AND ($3::uuid IS NULL OR user_id = $3)
                  AND (NOT $4::boolean OR is_active = TRUE)
                ORDER BY created_at ASC, item_id ASC, source_revision_id ASC;
                """,
                gen_id,
                ws_id,
                uid,
                bool(active_only),
            )
            return [_row_to_generation_build(r) for r in rows]

    async def is_build_referenced_by_route(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> bool:
        """Return True if build_id belongs to the workspace's active, previous, or dual-index generation."""
        bid = as_uuid(build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            referenced = await db.fetchval(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM workspace_generation_routes wgr
                    JOIN knowledge_generation_builds kgb
                      ON kgb.workspace_id = wgr.workspace_id
                     AND kgb.generation_id IN (
                         wgr.active_generation_id,
                         wgr.previous_generation_id,
                         wgr.dual_index_generation_id
                     )
                    WHERE wgr.workspace_id = $1
                      AND kgb.user_id = $2
                      AND kgb.build_id = $3
                      AND kgb.is_active = TRUE
                );
                """,
                ws_id,
                uid,
                bid,
            )
            return bool(referenced)

    async def get_workspace_route_snapshot(
        self,
        workspace_id: uuid.UUID | str,
        *,
        conn: asyncpg.Connection | None = None,
    ) -> GenerationRouteSnapshot | None:
        """Return the current active GenerationRouteSnapshot for a workspace, or None if uninitialized."""
        ws_id = as_uuid(workspace_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT
                    wgr.workspace_id,
                    kg.id AS generation_id,
                    kg.generation_label,
                    kg.collection_name,
                    kg.embedding_provider,
                    kg.embedding_model,
                    kg.embedding_fingerprint,
                    kg.embedding_dimension,
                    wgr.route_version,
                    wgr.previous_generation_id,
                    wgr.dual_index_generation_id
                FROM workspace_generation_routes wgr
                JOIN knowledge_generations kg
                  ON kg.id = wgr.active_generation_id
                WHERE wgr.workspace_id = $1;
                """,
                ws_id,
            )
            return _row_to_route_snapshot(row) if row is not None else None

    async def initialize_workspace_route(
        self,
        *,
        workspace_id: uuid.UUID | str,
        active_generation_id: uuid.UUID | str,
        previous_generation_id: uuid.UUID | str | None = None,
        dual_index_generation_id: uuid.UUID | str | None = None,
        updated_by: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> GenerationRouteSnapshot:
        """Idempotently initialize a workspace's generation route at route_version=1."""
        ws_id = as_uuid(workspace_id)
        active_id = as_uuid(active_generation_id)
        prev_id = (
            as_uuid(previous_generation_id)
            if previous_generation_id is not None
            else None
        )
        dual_id = (
            as_uuid(dual_index_generation_id)
            if dual_index_generation_id is not None
            else None
        )
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            await db.execute(
                """
                INSERT INTO workspace_generation_routes (
                    workspace_id,
                    active_generation_id,
                    previous_generation_id,
                    dual_index_generation_id,
                    route_version,
                    updated_by,
                    updated_at
                )
                VALUES ($1, $2, $3, $4, 1, $5, $6)
                ON CONFLICT (workspace_id) DO NOTHING;
                """,
                ws_id,
                active_id,
                prev_id,
                dual_id,
                updated_by,
                ts,
            )
            snapshot = await self.get_workspace_route_snapshot(ws_id, conn=db)
            if snapshot is None:
                raise LookupError(
                    f"Workspace route for {ws_id} could not be loaded after initialization."
                )
            return snapshot

    async def mark_generation_validated(
        self,
        *,
        generation_id: uuid.UUID | str,
        parity_report: Mapping[str, Any],
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Mark a generation's parity as PASSED and promote BUILDING -> VALIDATED."""
        gen_id = as_uuid(generation_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            existing = await db.fetchrow(
                "SELECT * FROM knowledge_generations WHERE id = $1 FOR UPDATE;",
                gen_id,
            )
            if existing is None:
                raise LookupError(f"Generation {gen_id} not found.")

            row = await db.fetchrow(
                """
                UPDATE knowledge_generations
                SET parity_status = 'PASSED',
                    parity_report = $2::jsonb,
                    status = CASE WHEN status = 'BUILDING' THEN 'VALIDATED' ELSE status END,
                    validated_at = $3,
                    updated_at = $3
                WHERE id = $1
                RETURNING *;
                """,
                gen_id,
                encode_jsonb(dict(parity_report), default={}),
                ts,
            )
            assert row is not None
            return _row_to_generation(row)

    async def switch_workspace_route(
        self,
        *,
        workspace_id: uuid.UUID | str,
        expected_route_version: int,
        target_generation_id: uuid.UUID | str,
        dual_index_generation_id: uuid.UUID | str | None = None,
        updated_by: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> GenerationRouteSnapshot:
        """Optimistically CAS-switch a workspace to a validated generation."""
        ws_id = as_uuid(workspace_id)
        target_id = as_uuid(target_generation_id)
        dual_id = (
            as_uuid(dual_index_generation_id)
            if dual_index_generation_id is not None
            else None
        )
        expected_ver = int(expected_route_version)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            target = await db.fetchrow(
                "SELECT * FROM knowledge_generations WHERE id = $1 FOR UPDATE;",
                target_id,
            )
            if target is None:
                raise LookupError(f"Target generation {target_id} not found.")
            if (
                target["parity_status"] != "PASSED"
                or target["status"] not in SWITCHABLE_GENERATION_STATUSES
            ):
                raise ValueError(
                    f"Target generation {target_id} is not eligible for cutover "
                    f"(status={target['status']!r}, parity_status={target['parity_status']!r})."
                )

            current = await db.fetchrow(
                """
                SELECT *
                FROM workspace_generation_routes
                WHERE workspace_id = $1
                FOR UPDATE;
                """,
                ws_id,
            )
            if current is None:
                raise LookupError(
                    f"Workspace generation route not found for workspace {ws_id}."
                )

            old_active_id = current["active_generation_id"]
            updated = await db.fetchrow(
                """
                UPDATE workspace_generation_routes
                SET previous_generation_id = active_generation_id,
                    active_generation_id = $3,
                    dual_index_generation_id = $4,
                    route_version = route_version + 1,
                    updated_by = $5,
                    updated_at = $6
                WHERE workspace_id = $1
                  AND route_version = $2
                RETURNING *;
                """,
                ws_id,
                expected_ver,
                target_id,
                dual_id,
                updated_by,
                ts,
            )
            if updated is None:
                raise RuntimeError(
                    f"Route version conflict for workspace {ws_id}: "
                    f"expected {expected_ver}, actual {int(current['route_version'])}."
                )

            await db.execute(
                """
                UPDATE knowledge_generations
                SET status = 'ACTIVE',
                    activated_at = $2,
                    updated_at = $2
                WHERE id = $1;
                """,
                target_id,
                ts,
            )
            if old_active_id != target_id:
                await db.execute(
                    """
                    UPDATE knowledge_generations
                    SET status = 'ROLLBACK',
                        updated_at = $2
                    WHERE id = $1
                      AND status = 'ACTIVE'
                      AND NOT EXISTS (
                          SELECT 1
                          FROM workspace_generation_routes
                          WHERE active_generation_id = $1
                      );
                    """,
                    old_active_id,
                    ts,
                )

            snapshot = await self.get_workspace_route_snapshot(ws_id, conn=db)
            assert snapshot is not None
            return snapshot

    async def rollback_workspace_route(
        self,
        *,
        workspace_id: uuid.UUID | str,
        expected_route_version: int,
        updated_by: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> GenerationRouteSnapshot:
        """Optimistically CAS-swap a workspace route back to its previous_generation_id."""
        ws_id = as_uuid(workspace_id)
        expected_ver = int(expected_route_version)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db, _in_tx(db):
            current = await db.fetchrow(
                """
                SELECT *
                FROM workspace_generation_routes
                WHERE workspace_id = $1
                FOR UPDATE;
                """,
                ws_id,
            )
            if current is None:
                raise LookupError(
                    f"Workspace generation route not found for workspace {ws_id}."
                )
            if current["previous_generation_id"] is None:
                raise ValueError(
                    f"Workspace {ws_id} has no previous_generation_id to roll back to."
                )

            old_active_id = current["active_generation_id"]
            previous_id = current["previous_generation_id"]
            updated = await db.fetchrow(
                """
                UPDATE workspace_generation_routes
                SET active_generation_id = previous_generation_id,
                    previous_generation_id = active_generation_id,
                    route_version = route_version + 1,
                    updated_by = $3,
                    updated_at = $4
                WHERE workspace_id = $1
                  AND route_version = $2
                  AND previous_generation_id IS NOT NULL
                RETURNING *;
                """,
                ws_id,
                expected_ver,
                updated_by,
                ts,
            )
            if updated is None:
                raise RuntimeError(
                    f"Route version conflict for workspace {ws_id}: "
                    f"expected {expected_ver}, actual {int(current['route_version'])}."
                )

            await db.execute(
                """
                UPDATE knowledge_generations
                SET status = 'ACTIVE',
                    activated_at = $2,
                    updated_at = $2
                WHERE id = $1;
                """,
                previous_id,
                ts,
            )
            if old_active_id != previous_id:
                await db.execute(
                    """
                    UPDATE knowledge_generations
                    SET status = 'ROLLBACK',
                        updated_at = $2
                    WHERE id = $1
                      AND status = 'ACTIVE'
                      AND NOT EXISTS (
                          SELECT 1
                          FROM workspace_generation_routes
                          WHERE active_generation_id = $1
                      );
                    """,
                    old_active_id,
                    ts,
                )

            snapshot = await self.get_workspace_route_snapshot(ws_id, conn=db)
            assert snapshot is not None
            return snapshot
