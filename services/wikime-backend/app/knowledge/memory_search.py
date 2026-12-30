"""Memory management, source deletion/download, evidence inspection, and hybrid search."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import asyncpg
from fastapi import status
from wikime_db import QdrantVectorStore, VectorIndex, acquire_workspace_lock
from wikime_db.repositories import (
    AuditRepository,
    ConflictRepository,
    ConversationRepository,
    IdempotencyRepository,
    IngestRepository,
    InvalidDraftTransitionError,
    JobRepository,
    KnowledgeEvidenceRepository,
    KnowledgeSectionsRepository,
    KnowledgeTagSyncRepository,
    KnowledgeUnitsRepository,
    MemoryRepository,
    RevisionConflictError,
    compute_request_hash,
)
from wikime_db.repositories._base import decode_jsonb, encode_jsonb
from wikime_db.tags import InvalidTagError, normalize_tags

from app import wake
from app.ai_client import AiClientProtocol, AiServiceError
from app.auth.deps import ApiError, AuthContext
from app.config import Settings, get_settings
from app.knowledge.schemas import (
    AssertionPreviewDTO,
    ConfirmIngestRequest,
    ConflictResolveRequest,
    ConflictResolveResponse,
    DeadReportDTO,
    EvidenceAssertionSummaryDTO,
    EvidenceExcerptDTO,
    EvidenceInspectionResponse,
    IngestAssertionListResponse,
    IngestBatchSubmitResponse,
    IngestConflictDTO,
    IngestCorrectionRequest,
    IngestCorrectionResponse,
    IngestDraftDTO,
    IngestFailureDTO,
    IngestSourceDTO,
    IngestSubmitResponse,
    KnowledgeUnitDTO,
    MemoryCorrectionRequest,
    MemoryCorrectionResponse,
    MemoryDetailDTO,
    MemorySummaryDTO,
    MemoryTagsResponse,
    PatchIngestRequest,
    RejectedFileDTO,
    SearchResultDTO,
    SourceAffectedMemoryDTO,
    SourceDeleteResponse,
    UnitDecisionRequest,
    UnitDecisionResponse,
    UnitListResponse,
    project_ingest_display,
)
from app.knowledge.storage import (
    StagedUploadFile,
    build_pasted_text_source_record,
    delete_staged_files,
    normalize_text_hash,
    resolve_source_path,
    validate_pasted_text_limit,
)

from app.knowledge.mappers import _draft_to_dto, _parse_optional_uuid, _source_to_dto

logger = logging.getLogger(__name__)


class MemorySearchService:
    """Service handling memories CRUD, authenticated source downloads, search, and dead reports."""

    def __init__(
        self,
        *,
        cfg: Settings,
        ai_client: AiClientProtocol,
        qdrant_store: VectorIndex,
        now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._cfg = cfg
        self._ai_client = ai_client
        self._qdrant_store = qdrant_store
        self._now = now_fn
        self._memory_repo = MemoryRepository()
        self._sections_repo = KnowledgeSectionsRepository()
        self._conv_repo = ConversationRepository()
        self._ingest_repo = IngestRepository()
        self._audit_repo = AuditRepository()
        self._evidence_repo = KnowledgeEvidenceRepository()
        self._tag_sync_repo = KnowledgeTagSyncRepository()
        self._job_repo = JobRepository()

    async def _notify_worker(self, cfg: Settings) -> None:
        await wake.publish_wake_signal(
            cfg.REDIS_URL,
            wake.WAKE_CHANNEL_KNOWLEDGE,
            enabled=cfg.REDIS_ENABLED and cfg.REDIS_WAKE_ENABLED,
        )

    async def list_memories(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[MemorySummaryDTO], int]:
        rows, total = await self._memory_repo.list_memories(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            query=query,
            limit=max(1, min(100, limit)),
            offset=max(0, offset),
            conn=conn,
        )
        if not rows:
            return [], total

        item_ids = [r["id"] for r in rows]
        chunk_counts = {
            r["item_id"]: int(r["cnt"])
            for r in await conn.fetch(
                """
                SELECT i.id AS item_id, COUNT(mc.id) AS cnt
                FROM items i
                LEFT JOIN memory_chunks mc ON mc.item_version_id = i.current_version_id
                WHERE i.id = ANY($1::uuid[])
                GROUP BY i.id;
                """,
                item_ids,
            )
        }
        source_counts = {
            r["item_id"]: int(r["cnt"])
            for r in await conn.fetch(
                """
                SELECT item_id, COUNT(*) AS cnt
                FROM upload_sources
                WHERE item_id = ANY($1::uuid[]) AND deleted_at IS NULL
                GROUP BY item_id;
                """,
                item_ids,
            )
        }

        summaries = [
            MemorySummaryDTO(
                item_id=r["id"],
                title=str(r.get("title") or "Untitled Memory"),
                summary=r.get("summary"),
                source_kind=str(r.get("source_kind") or "file"),
                lifecycle_status=str(r.get("lifecycle_status") or "INDEXED"),
                topics=list(r.get("topics") or []),
                entities=list(r.get("entities") or []),
                version_number=int(r.get("version_number") or 1),
                chunks_count=chunk_counts.get(r["id"], 0),
                source_count=source_counts.get(r["id"], 0),
                created_at=r["created_at"],
                updated_at=r["updated_at"],
                indexed_at=r.get("indexed_at"),
            )
            for r in rows
        ]
        return summaries, total

    async def get_memory(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
    ) -> MemoryDetailDTO:
        detail = await self._memory_repo.get_memory_detail(
            item_id=item_id,
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            conn=conn,
        )
        if detail is None or detail.get("lifecycle_status") in {"DELETED", "DISCARDED"}:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="MEMORY_NOT_FOUND",
                detail="Memory item not found.",
            )
        current_version_id = detail.get("current_version_id")
        if current_version_id is not None:
            source_stats = await conn.fetchrow(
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
                current_version_id,
                auth.workspace_id,
                auth.user_id,
            )
            if (
                source_stats is not None
                and int(source_stats["total_sources"] or 0) > 0
                and int(source_stats["active_sources"] or 0) == 0
            ):
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="MEMORY_NOT_FOUND",
                    detail="Memory item not found.",
                )
        ver = detail.get("version") or {}
        sources = [_source_to_dto(s) for s in (detail.get("sources") or [])]
        return MemoryDetailDTO(
            item_id=detail["id"],
            title=str(detail.get("title") or "Untitled Memory"),
            summary=detail.get("summary"),
            source_kind=str(detail.get("source_kind") or "file"),
            lifecycle_status=str(detail.get("lifecycle_status") or "INDEXED"),
            topics=list(ver.get("topics") or []),
            entities=list(ver.get("entities") or []),
            version_number=int(ver.get("version_number") or 1),
            chunks_count=int(detail.get("chunks_count") or 0),
            source_count=len(sources),
            canonical_url=detail.get("canonical_url"),
            created_at=detail["created_at"],
            updated_at=detail["updated_at"],
            indexed_at=ver.get("indexed_at"),
            current_version_id=detail.get("current_version_id"),
            claims=list(ver.get("claims") or []),
            extracted_text=ver.get("extracted_text"),
            sources=sources,
        )

    async def delete_memory(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
    ) -> dict[str, Any]:
        now = self._now()
        storage_keys: list[str] = []

        async with conn.transaction():
            detail = await self._memory_repo.get_memory_detail(
                item_id=item_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                conn=conn,
            )
            if detail is None:
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="MEMORY_NOT_FOUND",
                    detail="Memory item not found.",
                )
            storage_keys = [
                str(s["storage_key"])
                for s in (detail.get("sources") or [])
                if s.get("storage_key")
            ]

            deleted = await self._memory_repo.soft_delete_memory(
                item_id=item_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                now=now,
                conn=conn,
            )
            if deleted is None:
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="MEMORY_NOT_FOUND",
                    detail="Memory item not found.",
                )

            await self._evidence_repo.revoke_memory_and_prune_unreferenced_sources(
                item_id=item_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                deleted_at=now,
                conn=conn,
            )

            await conn.execute(
                """
                UPDATE upload_sources
                SET deleted_at = $2
                WHERE item_id = $1 AND deleted_at IS NULL;
                """,
                item_id,
                now,
            )
            await self._audit_repo.append_event(
                action="memory.deleted",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="item",
                resource_id=str(item_id),
                payload={"title": detail.get("title")},
                now=now,
                conn=conn,
            )

        stores = await self._resolve_qdrant_stores(conn, auth.workspace_id)
        try:
            for store in stores:
                await store.delete_item_vectors(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    item_id=item_id,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Vector purge failed during delete_memory for item %s; enqueuing REBUILD_VECTORS: %s",
                item_id,
                exc,
            )
            await self._job_repo.enqueue_job(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                job_type="REBUILD_VECTORS",
                max_attempts=3,
                payload={"item_ids": [str(item_id)], "reason": "MEMORY_DELETED"},
                now=self._now(),
                conn=conn,
            )
            await self._notify_worker(self._cfg)
        delete_staged_files(self._cfg.UPLOAD_STORAGE_ROOT, storage_keys)
        return {"item_id": str(item_id), "status": "DELETED"}

    async def _resolve_qdrant_stores(
        self,
        conn: asyncpg.Connection,
        workspace_id: uuid.UUID,
    ) -> list[VectorIndex]:
        """Return default, active routed, and dual-index Qdrant stores when routes exist."""
        stores: list[VectorIndex] = [self._qdrant_store]
        seen_cols = {str(getattr(self._qdrant_store, "collection_name", "") or "")}
        raw_client = getattr(self._qdrant_store, "_client", None)
        if raw_client is None:
            return stores
        try:
            row = await conn.fetchrow(
                """
                SELECT ag.collection_name AS active_collection,
                       dg.collection_name AS dual_collection
                FROM workspace_generation_routes r
                JOIN knowledge_generations ag ON ag.id = r.active_generation_id
                LEFT JOIN knowledge_generations dg ON dg.id = r.dual_index_generation_id
                WHERE r.workspace_id = $1;
                """,
                workspace_id,
            )
        except asyncpg.UndefinedTableError:
            return stores
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Routed Qdrant collection lookup failed for workspace %s: %s",
                workspace_id,
                exc,
            )
            return stores
        if row is None:
            return stores
        for col in (row["active_collection"], row["dual_collection"]):
            col_name = str(col or "").strip()
            if col_name and col_name not in seen_cols:
                stores.append(
                    QdrantVectorStore(
                        client=raw_client,
                        collection_name=col_name,
                        dimension=self._qdrant_store.dimension,
                    )
                )
                seen_cols.add(col_name)
        return stores

    async def update_memory_tags(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
        tags: Sequence[str],
    ) -> MemoryTagsResponse:
        """Replace canonical item tags and bump tag_revision + vector sync job inside conn."""
        try:
            result = await self._tag_sync_repo.set_item_tags(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                item_id=item_id,
                tags=tags,
                conn=conn,
            )
        except InvalidTagError as exc:
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_TAGS",
                detail=str(exc),
            ) from exc
        except LookupError as exc:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="MEMORY_NOT_FOUND",
                detail="Memory item not found.",
            ) from exc

        if result.get("changed"):
            await self._notify_worker(self._cfg)

        return MemoryTagsResponse(
            item_id=result["item_id"],
            tags=list(result["tags"]),
            tag_revision=int(result["tag_revision"]),
        )

    async def delete_source_revision(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        source_revision_id: uuid.UUID,
        confirm: bool = False,
    ) -> SourceDeleteResponse:
        """Delete a source revision everywhere with explicit confirmation over referencing memories."""
        refs = await self._evidence_repo.list_source_revision_references(
            source_revision_id=source_revision_id,
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            conn=conn,
        )
        if refs is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SOURCE_NOT_FOUND",
                detail="Source revision not found.",
            )

        affected = [
            SourceAffectedMemoryDTO(
                item_id=m["item_id"],
                title=str(m.get("title") or "Untitled Memory"),
                item_version_id=m["item_version_id"],
                source_role=str(m.get("source_role") or "primary"),
                is_current_version=bool(m.get("is_current_version", False)),
            )
            for m in (refs.get("memories") or [])
        ]

        if not confirm:
            raise ApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="SOURCE_DELETE_CONFIRMATION_REQUIRED",
                detail="Confirm explicit deletion of this source revision across referencing memories.",
                extra={
                    "source_revision_id": str(source_revision_id),
                    "affected_memories": [a.model_dump(mode="json") for a in affected],
                },
            )

        now = self._now()
        async with conn.transaction():
            res = await self._evidence_repo.delete_source_revision_everywhere(
                source_revision_id=source_revision_id,
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                deleted_at=now,
                conn=conn,
            )
            if res is None:
                raise ApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="SOURCE_NOT_FOUND",
                    detail="Source revision not found.",
                )

            affected_item_ids = list(res.get("affected_item_ids") or [])
            invalidated_build_ids = list(res.get("invalidated_build_ids") or [])

            await conn.execute(
                """
                UPDATE upload_sources us
                SET deleted_at = $4
                FROM knowledge_source_revisions ksr
                WHERE ksr.id = $1
                  AND ksr.workspace_id = $2
                  AND ksr.user_id = $3
                  AND us.ingest_id = ksr.ingest_id
                  AND us.workspace_id = $2
                  AND us.user_id = $3
                  AND us.deleted_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1
                      FROM knowledge_source_revisions other_ksr
                      WHERE other_ksr.ingest_id = ksr.ingest_id
                        AND other_ksr.workspace_id = $2
                        AND other_ksr.user_id = $3
                        AND other_ksr.id <> ksr.id
                        AND other_ksr.deleted_at IS NULL
                  );
                """,
                source_revision_id,
                auth.workspace_id,
                auth.user_id,
                now,
            )

            cleanup_job = await self._job_repo.enqueue_job(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                job_type="REBUILD_VECTORS",
                max_attempts=3,
                payload={
                    "source_revision_id": str(source_revision_id),
                    "item_ids": [str(i) for i in affected_item_ids],
                    "invalidated_build_ids": [str(b) for b in invalidated_build_ids],
                    "reason": "SOURCE_DELETED",
                },
                now=now,
                conn=conn,
            )
            await self._audit_repo.append_event(
                action="source_revision.deleted",
                workspace_id=auth.workspace_id,
                actor_id=auth.user_id,
                resource_type="source_revision",
                resource_id=str(source_revision_id),
                payload={
                    "affected_item_ids": [str(i) for i in affected_item_ids],
                    "invalidated_build_ids": [str(b) for b in invalidated_build_ids],
                    "cleanup_job_id": str(cleanup_job["id"]),
                },
                now=now,
                conn=conn,
            )

        await self._notify_worker(self._cfg)

        stores = await self._resolve_qdrant_stores(conn, auth.workspace_id)
        for store in stores:
            if not hasattr(store, "delete_build_vectors"):
                continue
            try:
                await store.delete_build_vectors(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    source_revision_id=source_revision_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Best-effort source vector purge failed for %s (%s); cleanup job %s queued: %s",
                    source_revision_id,
                    getattr(store, "collection_name", "default"),
                    cleanup_job["id"],
                    exc,
                )
            for bid in invalidated_build_ids:
                try:
                    await store.delete_build_vectors(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        build_id=bid,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Best-effort build vector purge failed for build %s (%s); cleanup job %s queued: %s",
                        bid,
                        getattr(store, "collection_name", "default"),
                        cleanup_job["id"],
                        exc,
                    )

        return SourceDeleteResponse(
            source_revision_id=source_revision_id,
            status="DELETED",
            affected_memories=affected,
            invalidated_build_ids=invalidated_build_ids,
            cleanup_job_id=cleanup_job["id"],
        )

    async def get_download_source(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> tuple[Path, str, str]:
        row = await conn.fetchrow(
            """
            SELECT us.original_filename, us.detected_mime, us.storage_key
            FROM upload_sources us
            JOIN items i ON i.id = us.item_id
            WHERE us.id = $1
              AND us.item_id = $2
              AND us.workspace_id = $3
              AND us.user_id = $4
              AND us.deleted_at IS NULL
              AND i.deleted_at IS NULL
              AND i.lifecycle_status NOT IN ('DELETED', 'DISCARDED')
              AND NOT EXISTS (
                  SELECT 1
                  FROM knowledge_source_revisions ksr
                  WHERE ksr.ingest_id = us.ingest_id
                    AND ksr.workspace_id = us.workspace_id
                    AND ksr.user_id = us.user_id
                    AND ksr.deleted_at IS NOT NULL
                    AND NOT EXISTS (
                        SELECT 1
                        FROM knowledge_source_revisions ksr2
                        WHERE ksr2.ingest_id = us.ingest_id
                          AND ksr2.workspace_id = us.workspace_id
                          AND ksr2.user_id = us.user_id
                          AND ksr2.deleted_at IS NULL
                    )
              )
            LIMIT 1;
            """,
            source_id,
            item_id,
            auth.workspace_id,
            auth.user_id,
        )
        if row is None or not row["storage_key"]:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SOURCE_NOT_FOUND",
                detail="Source file not found.",
            )

        file_path = resolve_source_path(self._cfg.UPLOAD_STORAGE_ROOT, row["storage_key"])
        if not file_path.is_file():
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SOURCE_FILE_MISSING",
                detail="Source file is unavailable on disk.",
            )

        filename = str(row["original_filename"] or file_path.name)
        media_type = str(row["detected_mime"] or "application/octet-stream")
        return file_path, filename, media_type

    @staticmethod
    def _parse_evidence_uuid(evidence_id: str | uuid.UUID) -> uuid.UUID:
        if isinstance(evidence_id, uuid.UUID):
            return evidence_id
        if not isinstance(evidence_id, str):
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_EVIDENCE_ID",
                detail="Invalid evidence identifier.",
            )
        if (
            not evidence_id
            or evidence_id != evidence_id.strip()
            or "/" in evidence_id
            or "\\" in evidence_id
            or ".." in evidence_id
            or "\x00" in evidence_id
        ):
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_EVIDENCE_ID",
                detail="Invalid evidence identifier.",
            )
        try:
            return uuid.UUID(evidence_id)
        except ValueError as exc:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_EVIDENCE_ID",
                detail="Invalid evidence identifier.",
            ) from exc

    async def get_evidence_inspection(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        item_id: uuid.UUID,
        evidence_id: str | uuid.UUID,
        version_id: uuid.UUID | None = None,
        source_revision_id: uuid.UUID | None = None,
    ) -> EvidenceInspectionResponse:
        evidence_uuid = self._parse_evidence_uuid(evidence_id)
        record = await self._evidence_repo.get_evidence_inspection(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            item_id=item_id,
            evidence_id=evidence_uuid,
            version_id=version_id,
            source_revision_id=source_revision_id,
            conn=conn,
        )
        if record is None:
            raise ApiError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="EVIDENCE_UNAVAILABLE",
                detail="This evidence or its source has been deleted or is no longer accessible.",
            )

        assertions = [
            EvidenceAssertionSummaryDTO(
                assertion_id=a["assertion_id"],
                source_revision_id=a["source_revision_id"],
                text=str(a["text"]),
                kind=str(a["kind"]),
                polarity=str(a.get("polarity") or "affirmative"),
                verification_status=str(a.get("verification_status") or "PENDING"),
                status=str(a.get("status") or "INCLUDED"),
                superseded_by_assertion_id=a.get("superseded_by_assertion_id"),
                explicit_time=a.get("explicit_time"),
                evidence_excerpts=[
                    EvidenceExcerptDTO(
                        span_id=ev["span_id"],
                        block_id=ev["block_id"],
                        block_type=ev.get("block_type"),
                        start=int(ev["start"]),
                        end=int(ev["end"]),
                        quotation=str(ev["quotation"]),
                        heading_path=list(ev.get("heading_path") or []),
                    )
                    for ev in (a.get("evidence_excerpts") or [])
                ],
            )
            for a in (record.get("assertions") or [])
        ]

        return EvidenceInspectionResponse(
            item_id=record["item_id"],
            evidence_id=str(record["evidence_id"]),
            chunk_id=record.get("chunk_id"),
            item_version_id=record["item_version_id"],
            source_revision_id=record.get("source_revision_id"),
            build_id=record.get("build_id"),
            chunk_index=int(record["chunk_index"]),
            title=str(record["title"]),
            filename=record.get("filename"),
            source_url=record.get("source_url"),
            source_kind=str(record["source_kind"]),
            revision_number=record.get("revision_number"),
            version_number=int(record.get("version_number") or 1),
            source_created_at=record.get("source_created_at"),
            excerpt=str(record["excerpt"]),
            contextual_prefix=str(record.get("contextual_prefix") or ""),
            section_heading_path=list(record.get("section_heading_path") or []),
            source_spans=list(record.get("source_spans") or []),
            assertions=assertions,
            is_historical=bool(record.get("is_historical", False)),
            available=bool(record.get("available", True)),
        )

    async def search(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
        query: str,
        category: str = "all",
        limit: int = 20,
        request_id: str | None = None,
    ) -> list[SearchResultDTO]:
        if category not in {"all", "memories", "chats"}:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_SEARCH_CATEGORY",
                detail="category must be one of: all, memories, chats.",
            )
        cleaned = (query or "").strip()
        if not cleaned:
            return []

        clamped_limit = max(1, min(50, int(limit)))
        memory_hits_by_item: dict[uuid.UUID, SearchResultDTO] = {}
        results: list[SearchResultDTO] = []

        if category in {"all", "memories"}:
            fts_rows = await self._memory_repo.search_chunks_fts(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query_text=cleaned,
                limit=clamped_limit,
                conn=conn,
            )
            for r in fts_rows:
                iid = r["item_id"]
                score = float(r.get("fts_score") or 0.0)
                existing = memory_hits_by_item.get(iid)
                if existing is None or score > (existing.score or 0.0):
                    memory_hits_by_item[iid] = SearchResultDTO(
                        id=f"memory:{iid}",
                        category="memories",
                        title=str(r.get("item_title") or "Untitled Memory"),
                        snippet=str(r.get("chunk_text") or r.get("item_summary") or "")[:300],
                        score=score,
                        item_id=iid,
                    )

            # Merge active knowledge_sections heading FTS hits (pre-reindex items fall back to chunk/title search)
            section_rows = await self._sections_repo.search_active_sections_by_heading_fts(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query_text=cleaned,
                limit=clamped_limit,
                conn=conn,
            )
            for r in section_rows:
                iid = r["item_id"]
                score = float(r.get("fts_score") or 0.0)
                existing = memory_hits_by_item.get(iid)
                if existing is None or score > (existing.score or 0.0):
                    heading_label = str(r.get("heading_display") or "").strip()
                    body_text = str(r.get("exact_text") or "").strip()
                    snippet = (
                        f"{heading_label}: {body_text}"
                        if heading_label and body_text
                        else (heading_label or body_text)
                    )[:300]
                    memory_hits_by_item[iid] = SearchResultDTO(
                        id=f"memory:{iid}",
                        category="memories",
                        title=str(r.get("item_title") or "Untitled Memory"),
                        snippet=snippet,
                        score=score,
                        item_id=iid,
                    )

            # Supplement with ILIKE title/summary matches if FTS returned fewer hits
            title_rows, _ = await self._memory_repo.list_memories(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query=cleaned,
                limit=clamped_limit,
                offset=0,
                conn=conn,
            )
            for r in title_rows:
                iid = r["id"]
                if iid not in memory_hits_by_item:
                    memory_hits_by_item[iid] = SearchResultDTO(
                        id=f"memory:{iid}",
                        category="memories",
                        title=str(r.get("title") or "Untitled Memory"),
                        snippet=str(r.get("summary") or "")[:300],
                        score=0.5,
                        item_id=iid,
                        updated_at=r.get("updated_at"),
                    )

            # Optional semantic merge verified strictly against PG
            try:
                sem_hits = await self._ai_client.semantic_search(
                    workspace_id=str(auth.workspace_id),
                    user_id=str(auth.user_id),
                    query=cleaned,
                    limit=clamped_limit,
                    request_id=request_id,
                )
                version_ids = [
                    h["item_version_id"]
                    for h in sem_hits
                    if h.get("item_version_id")
                ]
                if version_ids:
                    verified_chunks = await self._memory_repo.verify_indexed_chunks(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        item_version_ids=version_ids,
                        conn=conn,
                    )
                    verified_by_ver = {
                        str(c["item_version_id"]): c for c in verified_chunks
                    }
                    for hit in sem_hits:
                        vid = str(hit.get("item_version_id") or "")
                        verified = verified_by_ver.get(vid)
                        if verified is None:
                            continue
                        iid = verified["item_id"]
                        sem_score = float(hit.get("score") or 0.0)
                        prev = memory_hits_by_item.get(iid)
                        if prev is None or sem_score > (prev.score or 0.0):
                            memory_hits_by_item[iid] = SearchResultDTO(
                                id=f"memory:{iid}",
                                category="memories",
                                title=str(verified.get("item_title") or "Untitled Memory"),
                                snippet=str(
                                    hit.get("snippet")
                                    or verified.get("chunk_text")
                                    or verified.get("item_summary")
                                    or ""
                                )[:300],
                                score=sem_score,
                                item_id=iid,
                            )
            except AiServiceError:
                pass

            results.extend(memory_hits_by_item.values())

        if category in {"all", "chats"}:
            chat_rows = await self._conv_repo.search_conversations(
                workspace_id=auth.workspace_id,
                user_id=auth.user_id,
                query_text=cleaned,
                limit=clamped_limit,
                conn=conn,
            )
            for c in chat_rows:
                cid = c["conversation_id"]
                results.append(
                    SearchResultDTO(
                        id=f"chat:{cid}",
                        category="chats",
                        title=str(c.get("title") or "Chat"),
                        snippet=str(c.get("matched_content") or "")[:300],
                        score=0.4,
                        conversation_id=cid,
                        updated_at=c.get("last_message_at"),
                    )
                )

        results.sort(key=lambda r: float(r.score or 0.0), reverse=True)
        return results[:clamped_limit]

    async def list_dead_reports(
        self,
        conn: asyncpg.Connection,
        *,
        auth: AuthContext,
    ) -> list[DeadReportDTO]:
        failed_drafts = await self._ingest_repo.list_drafts(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            status_filter="failed",
            limit=50,
            offset=0,
            conn=conn,
        )
        reports: list[DeadReportDTO] = []
        for d in failed_drafts:
            sources = d.get("sources") or []
            source_label = "pasted_text"
            if sources and sources[0].get("original_filename"):
                source_label = str(sources[0]["original_filename"])
            reports.append(
                DeadReportDTO(
                    id=d["id"],
                    ingest_id=d["id"],
                    user_id=auth.user_id,
                    source_url=source_label,
                    error_code=str(d.get("failure_code") or "INGEST_FAILED"),
                    error_message=str(
                        d.get("failure_message") or "Ingestion failed during processing."
                    ),
                    retry_count=0,
                    failed_at=d["updated_at"],
                    status=str(d["status"]),
                )
            )
        return reports
