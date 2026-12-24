#!/usr/bin/env python3
"""Resumable, idempotent V1_053 backfill/reindex CLI.

Backfills existing ``INDEXED`` items from their immutable original
``knowledge_source_revisions`` / ``item_versions`` into a **separate** target
Qdrant collection (default ``wikime_memories_kf_bge_m3_1024``) while NEVER
mutating or deleting the rollback collection (default
``wikime_memories_cf_bge_m3_1024``).

Default mode is ``--stage1-only`` (zero LLM calls).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import pathlib
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

# Ensure services/wikime-ai and services/wikime-db are importable regardless of cwd.
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_AI_ROOT = _REPO_ROOT / "services" / "wikime-ai"
_DB_ROOT = _REPO_ROOT / "services" / "wikime-db"
for _path in (str(_AI_ROOT), str(_DB_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import asyncpg
from app.chunking.section_chunker import SectionChunk, SectionInput, chunk_sections
from app.ingestion.section_builder import build_sections_and_structural_units
from app.publication.index_publisher import (
    IndexBuildSpec,
    ParityCheckError,
    StagedIndexPublisher,
)
from qdrant_client import AsyncQdrantClient
from wikime_db.repositories.evidence import KnowledgeEvidenceRepository
from wikime_db.repositories.sections_and_units import (
    KnowledgeSectionsRepository,
    KnowledgeUnitsRepository,
)
from wikime_db.vector_store import (
    QdrantVectorStore,
    VectorPoint,
    make_v2_build_point_id,
)

DEFAULT_TARGET_COLLECTION = "wikime_memories_kf_bge_m3_1024"
DEFAULT_ROLLBACK_COLLECTION = "wikime_memories_cf_bge_m3_1024"
DEFAULT_EMBEDDING_DIM = 1024
DEFAULT_GENERATION_LABEL = "kf_bge_m3_1024"

EmbedderFn = Callable[[list[str]], Awaitable[list[list[float]]]]


def validate_collection_separation(
    target_collection: str,
    rollback_collection: str,
) -> tuple[str, str]:
    """Fail loudly if target and rollback Qdrant collections are missing or identical."""
    target = (target_collection or "").strip()
    rollback = (rollback_collection or "").strip()
    if not target:
        raise ValueError("target_collection must be non-empty.")
    if not rollback:
        raise ValueError("rollback_collection must be non-empty.")
    if target == rollback:
        raise ValueError(
            f"Refusing to overwrite rollback collection: target_collection "
            f"({target!r}) must differ from rollback_collection ({rollback!r})."
        )
    return target, rollback


def make_fake_embedder(dim: int) -> EmbedderFn:
    """Return a deterministic, zero-network SHA-256 embedder for offline/CI runs."""
    if dim <= 0:
        raise ValueError(f"embedding_dim must be > 0, got {dim}.")

    def _embed_one(text: str) -> list[float]:
        seed = hashlib.sha256(text.encode("utf-8")).digest()
        raw: list[float] = []
        counter = 0
        while len(raw) < dim:
            block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            for idx in range(0, len(block), 2):
                if len(raw) >= dim:
                    break
                value = int.from_bytes(block[idx : idx + 2], "big")
                raw.append((value / 32767.5) - 1.0)
            counter += 1
        norm = math.sqrt(sum(v * v for v in raw)) or 1.0
        return [v / norm for v in raw]

    async def _embed(texts: list[str]) -> list[list[float]]:
        return [_embed_one(text) for text in texts]

    return _embed


def load_checkpoint(path: pathlib.Path | None) -> set[str]:
    """Load completed item IDs from JSON checkpoint file if present."""
    if path is None or not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_ids = data.get("completed_item_ids", [])
    if not isinstance(raw_ids, list):
        raise TypeError(f"Checkpoint file {path} has invalid completed_item_ids.")
    return {str(item_id).strip() for item_id in raw_ids if str(item_id).strip()}


def save_checkpoint(
    path: pathlib.Path | None,
    completed_item_ids: set[str],
    *,
    target_collection: str,
    generation_label: str,
) -> None:
    """Atomically write completed item IDs to JSON checkpoint file."""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "completed_item_ids": sorted(completed_item_ids),
        "target_collection": target_collection,
        "generation_label": generation_label,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _infer_file_extension(source_kind: str | None, title: str | None, metadata: dict[str, Any]) -> str | None:
    filename = metadata.get("filename")
    if isinstance(filename, str) and "." in filename:
        return pathlib.Path(filename).suffix.lower()
    if isinstance(title, str) and "." in title and " " not in title.strip():
        return pathlib.Path(title.strip()).suffix.lower()
    if source_kind == "markdown":
        return ".md"
    return None


def _compute_manifest_fingerprint(
    *,
    item_id: str,
    item_version_id: str,
    source_revision_id: str,
    source_sha256: str,
    generation_label: str,
    section_count: int,
    chunk_count: int,
    unit_count: int,
    identifier_count: int,
) -> str:
    raw = (
        f"v1_053_backfill|{item_id}|{item_version_id}|{source_revision_id}|"
        f"{source_sha256}|{generation_label}|{section_count}|{chunk_count}|"
        f"{unit_count}|{identifier_count}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _fetch_candidate_items(
    pool: asyncpg.Pool,
    *,
    workspace_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Fetch INDEXED, non-deleted items paired with their immutable original source revision."""
    params: list[Any] = []
    where_clauses = [
        "i.lifecycle_status = 'INDEXED'",
        "i.deleted_at IS NULL",
        "i.current_version_id IS NOT NULL",
        "ksr.deleted_at IS NULL",
    ]
    if workspace_id is not None:
        params.append(uuid.UUID(workspace_id))
        where_clauses.append(f"i.workspace_id = ${len(params)}")

    limit_sql = ""
    if limit is not None:
        params.append(max(0, int(limit)))
        limit_sql = f"LIMIT ${len(params)}"

    query = f"""
        SELECT
            i.id AS item_id,
            i.workspace_id,
            i.user_id,
            i.current_version_id AS item_version_id,
            i.title,
            i.source_kind,
            ksr.id AS source_revision_id,
            ksr.exact_text AS source_text,
            ksr.exact_sha256 AS source_sha256,
            ksr.metadata AS source_metadata
        FROM items i
        JOIN item_versions iv
          ON iv.id = i.current_version_id
         AND iv.item_id = i.id
         AND iv.workspace_id = i.workspace_id
         AND iv.user_id = i.user_id
        JOIN LATERAL (
            SELECT sr.id, sr.exact_text, sr.exact_sha256, sr.metadata, sr.deleted_at
            FROM memory_version_sources mvs
            JOIN knowledge_source_revisions sr
              ON sr.id = mvs.source_revision_id
             AND sr.workspace_id = mvs.workspace_id
             AND sr.user_id = mvs.user_id
            WHERE mvs.item_version_id = iv.id
              AND mvs.workspace_id = i.workspace_id
              AND mvs.user_id = i.user_id
              AND sr.deleted_at IS NULL
            ORDER BY CASE mvs.source_role WHEN 'primary' THEN 0 WHEN 'correction' THEN 1 ELSE 2 END,
                     mvs.created_at ASC
            LIMIT 1
        ) ksr ON TRUE
        WHERE {" AND ".join(where_clauses)}
        ORDER BY i.created_at ASC, i.id ASC
        {limit_sql};
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(query, *params)
    items: list[dict[str, Any]] = []
    for row in rows:
        meta_raw = row["source_metadata"]
        if isinstance(meta_raw, str):
            try:
                meta = json.loads(meta_raw)
            except json.JSONDecodeError:
                meta = {}
        elif isinstance(meta_raw, dict):
            meta = dict(meta_raw)
        else:
            meta = {}
        items.append(
            {
                "item_id": str(row["item_id"]),
                "workspace_id": str(row["workspace_id"]),
                "user_id": str(row["user_id"]),
                "item_version_id": str(row["item_version_id"]),
                "title": str(row["title"] or ""),
                "source_kind": str(row["source_kind"] or ""),
                "source_revision_id": str(row["source_revision_id"]),
                "source_text": str(row["source_text"] or ""),
                "source_sha256": str(row["source_sha256"] or ""),
                "source_metadata": meta,
            }
        )
    return items


async def _get_rollback_collection_count(
    client: AsyncQdrantClient,
    rollback_collection: str,
) -> int | None:
    """Read-only point count check for the rollback collection (never mutates)."""
    exists = await client.collection_exists(rollback_collection)
    if not exists:
        return None
    res = await client.count(collection_name=rollback_collection, exact=True)
    return int(getattr(res, "count", res) or 0)


@dataclass(slots=True)
class BackfillSummary:
    """Structured summary emitted by backfill_ingestion_generation.py."""

    target_collection: str
    rollback_collection: str
    generation_label: str
    embedding_dim: int
    stage1_only: bool
    dry_run: bool
    items_scanned: int = 0
    items_backfilled: int = 0
    items_skipped_checkpoint: int = 0
    items_failed: int = 0
    parity_ok: bool = True
    rollback_collection_preserved: bool = True
    rollback_point_count_before: int | None = None
    rollback_point_count_after: int | None = None
    sections_created: int = 0
    chunks_created: int = 0
    units_created: int = 0
    identifiers_created: int = 0
    vectors_promoted: int = 0
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_collection": self.target_collection,
            "rollback_collection": self.rollback_collection,
            "generation_label": self.generation_label,
            "embedding_dim": self.embedding_dim,
            "stage1_only": self.stage1_only,
            "dry_run": self.dry_run,
            "items_scanned": self.items_scanned,
            "items_backfilled": self.items_backfilled,
            "items_skipped_checkpoint": self.items_skipped_checkpoint,
            "items_failed": self.items_failed,
            "parity_ok": self.parity_ok,
            "rollback_collection_preserved": self.rollback_collection_preserved,
            "rollback_point_count_before": self.rollback_point_count_before,
            "rollback_point_count_after": self.rollback_point_count_after,
            "sections_created": self.sections_created,
            "chunks_created": self.chunks_created,
            "units_created": self.units_created,
            "identifiers_created": self.identifiers_created,
            "vectors_promoted": self.vectors_promoted,
            "errors": list(self.errors),
        }


def _build_chunk_inputs(
    sections: Sequence[dict[str, Any]],
) -> list[SectionInput]:
    return [
        SectionInput(
            section_index=int(sec["section_order"]),
            heading_display=str(sec.get("heading_display") or ""),
            text=str(sec["exact_text"]),
            char_start=int(sec["char_start"]),
            line_start=int(sec.get("line_start") or 1),
            line_end=int(sec["line_end"]) if sec.get("line_end") is not None else None,
        )
        for sec in sections
    ]


def _prepare_identifier_rows(
    chunks: Sequence[SectionChunk],
    inserted_chunks: Sequence[dict[str, Any]],
    source_revision_id: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    chunk_id_by_idx = {int(row["chunk_index"]): str(row["id"]) for row in inserted_chunks}
    for chunk in chunks:
        chunk_id = chunk_id_by_idx[chunk.chunk_index]
        for ident in chunk.identifiers:
            abs_start = chunk.char_start + ident.char_start
            abs_end = chunk.char_start + ident.char_end
            if abs_start < 0 or abs_start >= abs_end:
                continue
            rows.append(
                {
                    "chunk_id": chunk_id,
                    "source_revision_id": source_revision_id,
                    "exact_identifier": ident.value,
                    "folded_identifier": ident.value.casefold(),
                    "char_start": abs_start,
                    "char_end": abs_end,
                }
            )
    return rows


async def _backfill_single_item(
    *,
    item: dict[str, Any],
    pool: asyncpg.Pool,
    target_store: QdrantVectorStore,
    evidence_repo: KnowledgeEvidenceRepository,
    sections_repo: KnowledgeSectionsRepository,
    units_repo: KnowledgeUnitsRepository,
    embedder: EmbedderFn,
    generation_label: str,
    embedding_dim: int,
    dry_run: bool,
) -> dict[str, Any]:
    item_id = item["item_id"]
    item_version_id = item["item_version_id"]
    workspace_id = item["workspace_id"]
    user_id = item["user_id"]
    source_revision_id = item["source_revision_id"]
    source_text = item["source_text"]
    title = item["title"] or "Untitled"
    file_ext = _infer_file_extension(item["source_kind"], item["title"], item["source_metadata"])

    build_result = build_sections_and_structural_units(
        source_text,
        document_title=title,
        file_extension=file_ext,
    )
    chunks = chunk_sections(
        _build_chunk_inputs(build_result.sections),
        document_title=title,
    )

    section_count = len(build_result.sections)
    chunk_count = len(chunks)
    unit_count = len(build_result.structural_units)
    identifier_count = sum(len(chunk.identifiers) for chunk in chunks)

    if dry_run:
        return {
            "sections_created": section_count,
            "chunks_created": chunk_count,
            "units_created": unit_count,
            "identifiers_created": identifier_count,
            "vectors_promoted": chunk_count,
            "parity_ok": True,
        }

    embeddings: list[list[float]] = []
    if chunks:
        embeddings = await embedder([c.retrieval_text for c in chunks])
        if len(embeddings) != len(chunks):
            raise ValueError(
                f"Embedder returned {len(embeddings)} vectors for {len(chunks)} chunks."
            )

    manifest_fp = _compute_manifest_fingerprint(
        item_id=item_id,
        item_version_id=item_version_id,
        source_revision_id=source_revision_id,
        source_sha256=build_result.source_sha256,
        generation_label=generation_label,
        section_count=section_count,
        chunk_count=chunk_count,
        unit_count=unit_count,
        identifier_count=identifier_count,
    )

    # Phase 1: Create PG build + insert sections, chunks, identifiers, and structural units.
    async with pool.acquire() as conn, conn.transaction():
        build_row = await evidence_repo.create_index_build(
            item_id=item_id,
            item_version_id=item_version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            manifest_fingerprint=manifest_fp,
            manifest_json={
                "source": "v1_053_backfill_cli",
                "stage1_only": True,
                "generation_label": generation_label,
                "target_collection": target_store.collection_name,
                "source_revision_id": source_revision_id,
                "source_sha256": build_result.source_sha256,
            },
            expected_summary_count=0,
            expected_chunk_count=chunk_count,
            expected_identifier_count=identifier_count,
            embedding_fingerprint=f"gen:{generation_label}:dim:{embedding_dim}",
            generation_label=generation_label,
            conn=conn,
        )
        build_id = str(build_row["id"])

        await conn.execute(
            """
            UPDATE knowledge_index_builds
            SET state = 'BUILDING',
                expected_section_count = $2,
                expected_unit_count = $3,
                updated_at = $4
            WHERE id = $1;
            """,
            uuid.UUID(build_id),
            section_count,
            unit_count,
            datetime.now(UTC),
        )

        section_dicts = [
            {
                **sec,
                "parent_section_order": sec.get("parent_section_index"),
            }
            for sec in build_result.sections
        ]
        inserted_sections = await sections_repo.insert_build_sections(
            build_id=build_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_revision_id,
            workspace_id=workspace_id,
            user_id=user_id,
            sections=section_dicts,
            conn=conn,
        )
        section_id_by_order = {
            int(row["section_order"]): str(row["id"]) for row in inserted_sections
        }

        chunk_payloads: list[dict[str, Any]] = []
        point_id_by_chunk_idx: dict[int, uuid.UUID] = {}
        point_to_section: dict[str, str] = {}
        for chunk in chunks:
            pid = make_v2_build_point_id(
                build_id,
                "child_chunk",
                source_revision_id,
                chunk.chunk_index,
            )
            point_id_by_chunk_idx[chunk.chunk_index] = pid
            sec_id = section_id_by_order.get(chunk.section_index)
            if sec_id:
                point_to_section[str(pid)] = sec_id
            chunk_payloads.append(
                {
                    "source_revision_id": source_revision_id,
                    "chunk_index": chunk.chunk_index,
                    "section_heading_path": [chunk.heading_display] if chunk.heading_display else [],
                    "exact_text": chunk.exact_text,
                    "contextual_prefix": chunk.retrieval_prefix,
                    "retrieval_text": chunk.retrieval_text,
                    "exact_token_count": chunk.token_count,
                    "retrieval_token_count": chunk.token_count,
                    "source_spans": [
                        {
                            "char_start": chunk.char_start,
                            "char_end": chunk.char_end,
                            "line_start": chunk.line_start,
                            "line_end": chunk.line_end,
                        }
                    ],
                    "qdrant_point_id": pid,
                }
            )

        inserted_chunks = await evidence_repo.insert_build_chunks(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            chunks=chunk_payloads,
            conn=conn,
        )

        # Link migration 0012 section_id/line_start/line_end onto inserted chunks.
        chunk_by_idx = {c.chunk_index: c for c in chunks}
        for row in inserted_chunks:
            chunk_obj = chunk_by_idx[int(row["chunk_index"])]
            sec_id_str = section_id_by_order.get(chunk_obj.section_index)
            await conn.execute(
                """
                UPDATE knowledge_chunks
                SET section_id = $2,
                    line_start = $3,
                    line_end = $4
                WHERE id = $1;
                """,
                row["id"],
                uuid.UUID(sec_id_str) if sec_id_str else None,
                chunk_obj.line_start,
                chunk_obj.line_end,
            )

        identifier_rows = _prepare_identifier_rows(chunks, inserted_chunks, source_revision_id)
        inserted_identifiers = (
            await evidence_repo.insert_chunk_identifiers(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                identifiers=identifier_rows,
                conn=conn,
            )
            if identifier_rows
            else []
        )

        unit_dicts = [
            {
                **unit,
                "section_id": section_id_by_order.get(int(unit["section_order"])),
            }
            for unit in build_result.structural_units
        ]
        inserted_units = await units_repo.insert_build_units(
            build_id=build_id,
            item_id=item_id,
            item_version_id=item_version_id,
            source_revision_id=source_revision_id,
            workspace_id=workspace_id,
            user_id=user_id,
            units=unit_dicts,
            conn=conn,
        )

    # Phase 2: Staged Qdrant publish + strict PG & Qdrant parity gate via StagedIndexPublisher.
    expected_point_ids = tuple(str(point_id_by_chunk_idx[c.chunk_index]) for c in chunks)
    raw_points: list[dict[str, Any]] = []
    for chunk, vec in zip(chunks, embeddings, strict=True):
        pid = point_id_by_chunk_idx[chunk.chunk_index]
        sec_id = section_id_by_order.get(chunk.section_index)
        raw_points.append(
            {
                "point_id": pid,
                "chunk_index": chunk.chunk_index,
                "vector": vec,
                "payload": {
                    "section_id": sec_id,
                    "heading_display": chunk.heading_display,
                    "generation_label": generation_label,
                    "vector_role": "child_chunk",
                },
            }
        )

    spec = IndexBuildSpec(
        build_id=build_id,
        workspace_id=workspace_id,
        item_id=item_id,
        item_version_id=item_version_id,
        source_revision_id=source_revision_id,
        expected_section_count=len(inserted_sections),
        expected_chunk_count=len(inserted_chunks),
        expected_unit_count=len(inserted_units),
        expected_identifier_count=len(inserted_identifiers),
        expected_point_ids=expected_point_ids,
        collection_name=target_store.collection_name,
    )

    async def _stage_points(s: IndexBuildSpec, staged_points: list[dict[str, Any]]) -> None:
        if not staged_points:
            return
        vector_points = [
            VectorPoint(
                item_id=s.item_id,
                item_version_id=s.item_version_id,
                workspace_id=s.workspace_id,
                user_id=user_id,
                vector_role="child_chunk",
                vector=p["vector"],
                status="BUILDING",
                chunk_index=int(p["chunk_index"]),
                point_id=p["point_id"],
                payload=dict(p["payload"]),
                build_id=s.build_id,
                source_revision_id=s.source_revision_id,
            )
            for p in staged_points
        ]
        await target_store.upsert_version_points(points=vector_points)

    async def _check_pg_parity(s: IndexBuildSpec) -> dict[str, Any]:
        pg_res = await sections_repo.verify_build_parity_pg(
            build_id=s.build_id,
            workspace_id=s.workspace_id,
            user_id=user_id,
        )
        counts = pg_res.get("counts") or {}
        return {
            "section_count": int(counts.get("sections", 0)),
            "chunk_count": int(counts.get("chunks", 0)),
            "unit_count": int(counts.get("units", 0)),
            "identifier_count": int(counts.get("identifiers", 0)),
            "mismatches": list(pg_res.get("errors") or []),
        }

    async def _check_qdrant_parity(s: IndexBuildSpec) -> dict[str, Any]:
        q_res = await target_store.verify_build_vector_parity(
            workspace_id=s.workspace_id,
            user_id=user_id,
            build_id=s.build_id,
            expected_point_ids=s.expected_point_ids,
            expected_status="BUILDING",
            expected_section_ids=point_to_section,
        )
        return {
            "point_count": int(q_res.get("actual_count", 0)),
            "missing_point_ids": list(q_res.get("missing_ids") or []),
            "status": "BUILDING",
            "mismatches": list(q_res.get("payload_mismatches") or []),
        }

    async def _promote_points(s: IndexBuildSpec) -> None:
        if not s.expected_point_ids:
            return
        await target_store.set_build_points_status(
            workspace_id=s.workspace_id,
            user_id=user_id,
            build_id=s.build_id,
            status="INDEXED",
        )

    async def _activate_build(s: IndexBuildSpec) -> None:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """
                UPDATE knowledge_index_builds
                SET state = 'VALIDATED',
                    validated_at = $2,
                    updated_at = $2
                WHERE id = $1 AND state = 'BUILDING';
                """,
                uuid.UUID(s.build_id),
                datetime.now(UTC),
            )
            await evidence_repo.activate_build(
                build_id=s.build_id,
                workspace_id=s.workspace_id,
                user_id=user_id,
                conn=conn,
            )

    async def _mark_build_failed(
        s: IndexBuildSpec,
        reason: str,
        details: dict[str, Any],
    ) -> None:
        await evidence_repo.mark_build_failed(
            build_id=s.build_id,
            workspace_id=s.workspace_id,
            user_id=user_id,
            failure_code=reason,
            failure_message=json.dumps(details, default=str)[:500],
        )

    publisher = StagedIndexPublisher(
        stage_points=_stage_points,
        check_pg_parity=_check_pg_parity,
        check_qdrant_parity=_check_qdrant_parity,
        promote_points=_promote_points,
        activate_build=_activate_build,
        mark_build_failed=_mark_build_failed,
    )
    pub_result = await publisher.publish(spec, raw_points)

    # Confirm post-promotion Qdrant parity at status="INDEXED".
    post_parity = await target_store.verify_build_vector_parity(
        workspace_id=workspace_id,
        user_id=user_id,
        build_id=build_id,
        expected_point_ids=expected_point_ids,
        expected_status="INDEXED",
        expected_section_ids=point_to_section,
    )
    if not post_parity.get("ok"):
        raise ParityCheckError(
            "PARITY_CHECK_FAILED",
            f"Post-promotion Qdrant parity failed for build {build_id}.",
            details=post_parity,
        )

    return {
        "build_id": build_id,
        "sections_created": len(inserted_sections),
        "chunks_created": len(inserted_chunks),
        "units_created": len(inserted_units),
        "identifiers_created": len(inserted_identifiers),
        "vectors_promoted": pub_result.promoted_point_count,
        "parity_ok": True,
    }


async def run_backfill(
    *,
    postgres_url: str,
    qdrant_url: str,
    qdrant_api_key: str | None = None,
    target_collection: str = DEFAULT_TARGET_COLLECTION,
    rollback_collection: str = DEFAULT_ROLLBACK_COLLECTION,
    generation_label: str = DEFAULT_GENERATION_LABEL,
    embedding_dim: int = DEFAULT_EMBEDDING_DIM,
    dry_run: bool = False,
    stage1_only: bool = True,
    limit: int | None = None,
    checkpoint_file: pathlib.Path | None = None,
    workspace_id: str | None = None,
    embedder: EmbedderFn | None = None,
    fake_embedder: bool = False,
) -> BackfillSummary:
    """Execute a resumable, rollback-safe backfill into a separate target collection."""
    target_name, rollback_name = validate_collection_separation(
        target_collection, rollback_collection
    )
    if not stage1_only:
        raise ValueError(
            "Only --stage1-only (zero LLM calls) is supported by this backfill CLI."
        )
    if embedding_dim <= 0:
        raise ValueError(f"embedding_dim must be > 0, got {embedding_dim}.")

    if embedder is None:
        if fake_embedder or dry_run:
            embedder = make_fake_embedder(embedding_dim)
        else:
            raise ValueError(
                "An embedder callback or --fake-embedder is required when not running --dry-run."
            )

    completed_ids = load_checkpoint(checkpoint_file)
    summary = BackfillSummary(
        target_collection=target_name,
        rollback_collection=rollback_name,
        generation_label=generation_label,
        embedding_dim=embedding_dim,
        stage1_only=stage1_only,
        dry_run=dry_run,
    )

    pool = await asyncpg.create_pool(postgres_url, min_size=1, max_size=4)
    qdrant_client = AsyncQdrantClient(url=qdrant_url, api_key=qdrant_api_key or None)
    target_store = QdrantVectorStore(
        collection_name=target_name,
        dimension=embedding_dim,
        client=qdrant_client,
    )
    evidence_repo = KnowledgeEvidenceRepository(pool=pool)
    sections_repo = KnowledgeSectionsRepository(pool=pool)
    units_repo = KnowledgeUnitsRepository(pool=pool)

    try:
        summary.rollback_point_count_before = await _get_rollback_collection_count(
            qdrant_client, rollback_name
        )

        if not dry_run:
            await target_store.ensure_collection()

        candidates = await _fetch_candidate_items(
            pool,
            workspace_id=workspace_id,
            limit=limit,
        )
        summary.items_scanned = len(candidates)

        for item in candidates:
            item_id = item["item_id"]
            if item_id in completed_ids:
                summary.items_skipped_checkpoint += 1
                continue
            try:
                outcome = await _backfill_single_item(
                    item=item,
                    pool=pool,
                    target_store=target_store,
                    evidence_repo=evidence_repo,
                    sections_repo=sections_repo,
                    units_repo=units_repo,
                    embedder=embedder,
                    generation_label=generation_label,
                    embedding_dim=embedding_dim,
                    dry_run=dry_run,
                )
                summary.sections_created += int(outcome["sections_created"])
                summary.chunks_created += int(outcome["chunks_created"])
                summary.units_created += int(outcome["units_created"])
                summary.identifiers_created += int(outcome["identifiers_created"])
                summary.vectors_promoted += int(outcome["vectors_promoted"])
                summary.items_backfilled += 1
                if not dry_run:
                    completed_ids.add(item_id)
                    save_checkpoint(
                        checkpoint_file,
                        completed_ids,
                        target_collection=target_name,
                        generation_label=generation_label,
                    )
            except Exception as exc:  # noqa: BLE001 - record per-item error and keep summary honest
                summary.items_failed += 1
                summary.parity_ok = False
                summary.errors.append(
                    {
                        "item_id": item_id,
                        "error_type": type(exc).__name__,
                        "message": str(exc)[:300],
                    }
                )

        summary.rollback_point_count_after = await _get_rollback_collection_count(
            qdrant_client, rollback_name
        )
        summary.rollback_collection_preserved = (
            summary.rollback_point_count_before == summary.rollback_point_count_after
        )
        return summary
    finally:
        await qdrant_client.close()
        await pool.close()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Resumable V1_053 backfill/reindex CLI: backfills INDEXED items from "
            "immutable original source revisions into a separate Qdrant collection "
            "without mutating the rollback collection."
        )
    )
    parser.add_argument(
        "--postgres-url",
        default=os.getenv("POSTGRES_URL"),
        help="PostgreSQL connection URL (or POSTGRES_URL env var).",
    )
    parser.add_argument(
        "--qdrant-url",
        default=os.getenv("QDRANT_URL"),
        help="Qdrant HTTP URL (or QDRANT_URL env var).",
    )
    parser.add_argument(
        "--qdrant-api-key",
        default=os.getenv("QDRANT_API_KEY"),
        help="Optional Qdrant API key (or QDRANT_API_KEY env var).",
    )
    parser.add_argument(
        "--target-collection",
        default=DEFAULT_TARGET_COLLECTION,
        help=f"Target Qdrant collection (default: {DEFAULT_TARGET_COLLECTION}).",
    )
    parser.add_argument(
        "--rollback-collection",
        default=DEFAULT_ROLLBACK_COLLECTION,
        help=f"Protected rollback Qdrant collection (default: {DEFAULT_ROLLBACK_COLLECTION}).",
    )
    parser.add_argument(
        "--generation-label",
        default=DEFAULT_GENERATION_LABEL,
        help=f"Index build generation label (default: {DEFAULT_GENERATION_LABEL}).",
    )
    parser.add_argument(
        "--embedding-dim",
        type=int,
        default=DEFAULT_EMBEDDING_DIM,
        help=f"Embedding vector dimension (default: {DEFAULT_EMBEDDING_DIM}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and report planned counts with zero DB, Qdrant, or checkpoint writes.",
    )
    parser.add_argument(
        "--stage1-only",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run deterministic Stage 1 backfill only with zero LLM calls (default: True).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of INDEXED items to scan.",
    )
    parser.add_argument(
        "--checkpoint-file",
        type=pathlib.Path,
        default=None,
        help="JSON checkpoint file tracking completed item_ids for clean resume.",
    )
    parser.add_argument(
        "--workspace-id",
        default=None,
        help="Optional workspace UUID filter.",
    )
    parser.add_argument(
        "--fake-embedder",
        action="store_true",
        help="Use deterministic SHA-256 unit vectors (offline/CI verification only).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        validate_collection_separation(args.target_collection, args.rollback_collection)
    except ValueError as exc:
        print(json.dumps({"error": "COLLECTION_SAFETY_REFUSAL", "message": str(exc)}))
        return 2

    if not args.postgres_url:
        print(json.dumps({"error": "MISSING_POSTGRES_URL", "message": "--postgres-url or POSTGRES_URL required."}))
        return 2
    if not args.qdrant_url:
        print(json.dumps({"error": "MISSING_QDRANT_URL", "message": "--qdrant-url or QDRANT_URL required."}))
        return 2

    try:
        summary = asyncio.run(
            run_backfill(
                postgres_url=args.postgres_url,
                qdrant_url=args.qdrant_url,
                qdrant_api_key=args.qdrant_api_key,
                target_collection=args.target_collection,
                rollback_collection=args.rollback_collection,
                generation_label=args.generation_label,
                embedding_dim=args.embedding_dim,
                dry_run=args.dry_run,
                stage1_only=args.stage1_only,
                limit=args.limit,
                checkpoint_file=args.checkpoint_file,
                workspace_id=args.workspace_id,
                fake_embedder=args.fake_embedder,
            )
        )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}))
        return 1

    print(json.dumps(summary.to_dict(), indent=2, sort_keys=True))
    if (
        summary.items_failed > 0
        or not summary.parity_ok
        or not summary.rollback_collection_preserved
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
