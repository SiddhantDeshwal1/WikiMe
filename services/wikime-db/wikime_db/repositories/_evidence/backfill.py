"""Legacy item backfill listing, revision creation, and resumable checkpoints."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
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
from wikime_db.repositories._evidence.errors import ImmutableSourceRevisionError
from wikime_db.repositories._evidence.sql import (
    _LEGACY_BACKFILL_UUID_NAMESPACE,
    _row_to_source_revision,
)


class LegacyBackfillRepository:
    """Legacy item backfill listing, revision creation, and resumable checkpoints."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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

        async with borrow_conn(self._pool, conn) as db, in_tx(db):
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
