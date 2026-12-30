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
from app.config import Settings, embedding_fingerprint_from_settings
from app.ingestion.section_builder import build_sections_and_structural_units
from app.providers import build_model_provider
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
CHUNK_VECTOR_ROLE = "chunk"

EmbedderFn = Callable[[list[str]], Awaitable[list[list[float]]]]


def revision_checkpoint_key(
    item_id: str,
    item_version_id: str,
    source_revision_id: str,
) -> str:
    """Return canonical per-revision checkpoint key."""
    return f"{item_id}:{item_version_id}:{source_revision_id}"


def _resolve_embedding_config(
    *,
    embedding_dim: int,
    fake_embedder: bool,
    cfg: Settings | None = None,
) -> tuple[Settings, str, str, str]:
    """Return (settings, provider, model, embedding_fingerprint)."""
    resolved_cfg = cfg if cfg is not None else Settings(EMBEDDING_DIMENSION=embedding_dim)
    if fake_embedder:
        provider_name = "fake-sha256"
        model_name = "sha256-unit-vector"
        fp = embedding_fingerprint_from_settings(
            resolved_cfg,
            provider=provider_name,
            model=model_name,
            model_version=model_name,
            dimension=embedding_dim,
        )
        return resolved_cfg, provider_name, model_name, fp.generation_fingerprint
    fp = embedding_fingerprint_from_settings(
        resolved_cfg,
        dimension=embedding_dim,
    )
    return (
        resolved_cfg,
        resolved_cfg.EMBEDDING_PROVIDER,
        resolved_cfg.EMBEDDING_MODEL,
        fp.generation_fingerprint,
    )


def _get_generations_repo(pool: asyncpg.Pool) -> Any | None:
    try:
        from wikime_db.repositories.generations import KnowledgeGenerationsRepository
    except Exception:  # noqa: BLE001
        return None
    return KnowledgeGenerationsRepository(pool=pool)


def _validate_embedder_vectors(
    embeddings: list[list[float]],
    expected_count: int,
    expected_dim: int,
) -> None:
    if len(embeddings) != expected_count:
        raise ValueError(
            f"Embedder returned {len(embeddings)} vectors for {expected_count} chunks."
        )
    for idx, vec in enumerate(embeddings):
        if len(vec) != expected_dim:
            raise ValueError(
                f"Embedding dimension mismatch at index {idx}: "
                f"expected {expected_dim}, got {len(vec)}."
            )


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
    """Fetch ALL non-deleted source revisions for INDEXED, non-deleted items."""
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
            ksr.metadata AS source_metadata,
            mvs.source_role
        FROM items i
        JOIN item_versions iv
          ON iv.id = i.current_version_id
         AND iv.item_id = i.id
         AND iv.workspace_id = i.workspace_id
         AND iv.user_id = i.user_id
        JOIN memory_version_sources mvs
          ON mvs.item_version_id = iv.id
         AND mvs.workspace_id = i.workspace_id
         AND mvs.user_id = i.user_id
        JOIN knowledge_source_revisions ksr
          ON ksr.id = mvs.source_revision_id
         AND ksr.workspace_id = mvs.workspace_id
         AND ksr.user_id = mvs.user_id
        WHERE {" AND ".join(where_clauses)}
        ORDER BY i.created_at ASC, i.id ASC,
                 CASE mvs.source_role WHEN 'primary' THEN 0 WHEN 'correction' THEN 1 ELSE 2 END,
                 mvs.created_at ASC, ksr.id ASC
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
                "source_role": str(row["source_role"] or "primary"),
            }
        )
    return items


async def _fetch_legacy_items_missing_revisions(
    pool: asyncpg.Pool,
    *,
    workspace_id: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch INDEXED items whose current version has no non-deleted knowledge_source_revisions."""
    params: list[Any] = []
    where_clauses = [
        "i.lifecycle_status = 'INDEXED'",
        "i.deleted_at IS NULL",
        "i.current_version_id IS NOT NULL",
        """NOT EXISTS (
            SELECT 1
            FROM memory_version_sources mvs
            JOIN knowledge_source_revisions ksr
              ON ksr.id = mvs.source_revision_id
             AND ksr.workspace_id = mvs.workspace_id
             AND ksr.user_id = mvs.user_id
            WHERE mvs.item_version_id = iv.id
              AND mvs.workspace_id = i.workspace_id
              AND mvs.user_id = i.user_id
              AND ksr.deleted_at IS NULL
        )""",
    ]
    if workspace_id is not None:
        params.append(uuid.UUID(workspace_id))
        where_clauses.append(f"i.workspace_id = ${len(params)}")
    query = f"""
        SELECT
            i.id AS item_id,
            i.workspace_id,
            i.user_id,
            i.current_version_id AS item_version_id,
            i.title,
            i.source_kind,
            iv.extracted_text
        FROM items i
        JOIN item_versions iv
          ON iv.id = i.current_version_id
         AND iv.item_id = i.id
         AND iv.workspace_id = i.workspace_id
         AND iv.user_id = i.user_id
        WHERE {" AND ".join(where_clauses)}
        ORDER BY i.created_at ASC, i.id ASC;
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(query, *params)
    return [
        {
            "item_id": str(row["item_id"]),
            "workspace_id": str(row["workspace_id"]),
            "user_id": str(row["user_id"]),
            "item_version_id": str(row["item_version_id"]),
            "title": str(row["title"] or ""),
            "source_kind": str(row["source_kind"] or ""),
            "extracted_text": str(row["extracted_text"] or ""),
        }
        for row in rows
    ]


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
    embedding_fingerprint: str = ""
    generation_id: str | None = None
    skipped_legacy_items: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_collection": self.target_collection,
            "rollback_collection": self.rollback_collection,
            "generation_label": self.generation_label,
            "generation_id": self.generation_id,
            "embedding_dim": self.embedding_dim,
            "embedding_fingerprint": self.embedding_fingerprint,
            "stage1_only": self.stage1_only,
            "dry_run": self.dry_run,
            "items_scanned": self.items_scanned,
            "items_backfilled": self.items_backfilled,
            "items_skipped_checkpoint": self.items_skipped_checkpoint,
            "items_failed": self.items_failed,
            "skipped_legacy_items": list(self.skipped_legacy_items),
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
    embedding_fingerprint: str,
    generation_id: str | None = None,
    gens_repo: Any | None = None,
    chunk_target_tokens: int | None = None,
    chunk_hard_max_tokens: int | None = None,
    embedding_manifest: dict[str, Any] | None = None,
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
    chunk_kwargs: dict[str, Any] = {"document_title": title}
    if chunk_target_tokens is not None:
        chunk_kwargs["target_tokens"] = chunk_target_tokens
    if chunk_hard_max_tokens is not None:
        chunk_kwargs["hard_max_tokens"] = chunk_hard_max_tokens
    chunks = chunk_sections(
        _build_chunk_inputs(build_result.sections),
        **chunk_kwargs,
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
        _validate_embedder_vectors(embeddings, len(chunks), embedding_dim)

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
                "shadow_only": True,
                "generation_label": generation_label,
                "embedding_fingerprint": embedding_fingerprint,
                **({"embedding": embedding_manifest} if embedding_manifest else {}),
                "target_collection": target_store.collection_name,
                "source_revision_id": source_revision_id,
                "source_sha256": build_result.source_sha256,
            },
            expected_summary_count=0,
            expected_chunk_count=chunk_count,
            expected_identifier_count=identifier_count,
            embedding_fingerprint=embedding_fingerprint,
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
                CHUNK_VECTOR_ROLE,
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
                            "start": chunk.char_start,
                            "end": chunk.char_end,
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
    item_tags = [str(t) for t in (item.get("tags") or ()) if str(t).strip()]
    for chunk, vec in zip(chunks, embeddings, strict=True):
        pid = point_id_by_chunk_idx[chunk.chunk_index]
        sec_id = section_id_by_order.get(chunk.section_index)
        heading_path = (
            [seg.strip() for seg in chunk.heading_display.split(" > ") if seg.strip()]
            if chunk.heading_display
            else []
        )
        point_payload: dict[str, Any] = {
            "section_id": sec_id,
            "heading_display": chunk.heading_display,
            "section_heading_path": heading_path,
            "title": title,
            "generation_label": generation_label,
            "embedding_fingerprint": embedding_fingerprint,
            "vector_role": CHUNK_VECTOR_ROLE,
        }
        if item_tags:
            point_payload["tags"] = item_tags
        raw_points.append(
            {
                "point_id": pid,
                "chunk_index": chunk.chunk_index,
                "vector": vec,
                "payload": point_payload,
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
        expected_embedding_fingerprint=embedding_fingerprint,
        require_sample_search=True,
        collection_name=target_store.collection_name,
    )
    expected_point_id_set = set(expected_point_ids)

    async def _stage_points(s: IndexBuildSpec, staged_points: list[dict[str, Any]]) -> None:
        if not staged_points:
            return
        vector_points = [
            VectorPoint(
                item_id=s.item_id,
                item_version_id=s.item_version_id,
                workspace_id=s.workspace_id,
                user_id=user_id,
                vector_role=CHUNK_VECTOR_ROLE,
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
        async with pool.acquire() as conn:
            stored_fp = await conn.fetchval(
                """
                SELECT embedding_fingerprint
                FROM knowledge_index_builds
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                uuid.UUID(s.build_id),
                uuid.UUID(s.workspace_id),
                uuid.UUID(user_id),
            )
        return {
            "section_count": int(counts.get("sections", 0)),
            "chunk_count": int(counts.get("chunks", 0)),
            "unit_count": int(counts.get("units", 0)),
            "identifier_count": int(counts.get("identifiers", 0)),
            "embedding_fingerprint": stored_fp,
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
        fp_mismatches: list[str] = []
        observed_fp: str | None = None
        if s.expected_point_ids:
            retrieved = await target_store.retrieve_points_by_ids(
                point_ids=s.expected_point_ids,
                with_payload=True,
                with_vectors=False,
            )
            for hit in retrieved:
                got_fp = (hit.payload or {}).get("embedding_fingerprint")
                if got_fp is None or str(got_fp).strip() != embedding_fingerprint:
                    fp_mismatches.append(str(hit.point_id))
                elif observed_fp is None:
                    observed_fp = str(got_fp).strip()
        else:
            observed_fp = embedding_fingerprint
        return {
            "point_count": int(q_res.get("actual_count", 0)),
            "missing_point_ids": list(q_res.get("missing_ids") or []),
            "status": "BUILDING",
            "mismatches": list(q_res.get("payload_mismatches") or []),
            "embedding_fingerprint": observed_fp if not fp_mismatches else None,
            "embedding_fingerprint_mismatches": fp_mismatches,
        }

    async def _sample_search(s: IndexBuildSpec) -> dict[str, Any]:
        if not raw_points:
            return {"ok": True, "hit_count": 0}
        hits = await target_store.search(
            query_vector=raw_points[0]["vector"],
            workspace_id=s.workspace_id,
            user_id=user_id,
            build_id=s.build_id,
            status="BUILDING",
            vector_roles=(CHUNK_VECTOR_ROLE,),
            limit=5,
        )
        if not hits:
            return {"ok": False, "hit_count": 0}
        for hit in hits:
            pl = dict(getattr(hit, "payload", None) or {})
            pid = str(getattr(hit, "point_id", "") or "")
            fp_val = pl.get("embedding_fingerprint")
            fp_ok = fp_val is not None and str(fp_val).strip() == embedding_fingerprint
            if (
                str(pl.get("build_id") or "") == s.build_id
                and str(pl.get("item_id") or "") == s.item_id
                and str(pl.get("item_version_id") or "") == s.item_version_id
                and str(pl.get("source_revision_id") or "") == s.source_revision_id
                and (not expected_point_id_set or pid in expected_point_id_set)
                and fp_ok
            ):
                return {
                    "ok": True,
                    "hit_count": len(hits),
                    "matched_build_id": str(pl.get("build_id") or ""),
                    "matched_item_id": str(pl.get("item_id") or ""),
                    "matched_item_version_id": str(pl.get("item_version_id") or ""),
                    "matched_source_revision_id": str(pl.get("source_revision_id") or ""),
                    "matched_point_id": pid,
                    "fingerprint_matched": fp_ok,
                }
        first_pl = dict(getattr(hits[0], "payload", None) or {})
        first_fp = first_pl.get("embedding_fingerprint")
        return {
            "ok": False,
            "hit_count": len(hits),
            "matched_build_id": str(first_pl.get("build_id") or ""),
            "matched_item_id": str(first_pl.get("item_id") or ""),
            "matched_item_version_id": str(first_pl.get("item_version_id") or ""),
            "matched_source_revision_id": str(first_pl.get("source_revision_id") or ""),
            "matched_point_id": str(getattr(hits[0], "point_id", "") or ""),
            "fingerprint_matched": (
                first_fp is not None and str(first_fp).strip() == embedding_fingerprint
            ),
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

    async def _mark_shadow_validated(s: IndexBuildSpec) -> None:
        # Shadow-only build: transition BUILDING -> VALIDATED and record generation manifest.
        # NEVER call evidence_repo.activate_build or mutate items.active_knowledge_build_id!
        ts = datetime.now(UTC)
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
                ts,
            )
            if gens_repo is not None and generation_id is not None:
                await gens_repo.record_generation_build(
                    generation_id=generation_id,
                    workspace_id=s.workspace_id,
                    user_id=user_id,
                    item_id=s.item_id,
                    item_version_id=s.item_version_id,
                    source_revision_id=s.source_revision_id,
                    build_id=s.build_id,
                    is_active=True,
                    now=ts,
                    conn=conn,
                )

    async def _mark_build_failed(
        s: IndexBuildSpec,
        reason: str,
        details: dict[str, Any],
    ) -> None:
        try:
            await target_store.delete_build_vectors(
                workspace_id=s.workspace_id,
                user_id=user_id,
                build_id=s.build_id,
            )
        except Exception:  # noqa: BLE001 - best-effort cleanup of failed shadow points
            pass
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
        activate_build=_mark_shadow_validated,
        mark_build_failed=_mark_build_failed,
        sample_search=_sample_search,
    )
    pub_result = await publisher.publish(spec, raw_points)

    # Confirm post-promotion Qdrant parity at status="INDEXED" including embedding_fingerprint.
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
    if expected_point_ids:
        post_hits = await target_store.retrieve_points_by_ids(
            point_ids=expected_point_ids,
            with_payload=True,
            with_vectors=False,
        )
        bad_fps = [
            str(h.point_id)
            for h in post_hits
            if str((h.payload or {}).get("embedding_fingerprint") or "").strip()
            != embedding_fingerprint
        ]
        if bad_fps:
            raise ParityCheckError(
                "PARITY_CHECK_FAILED",
                f"Post-promotion embedding_fingerprint mismatch for build {build_id}.",
                details={"mismatched_point_ids": bad_fps},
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
    include_legacy_reconstructed: bool = False,
    embedder: EmbedderFn | None = None,
    fake_embedder: bool = False,
    cfg: Settings | None = None,
) -> BackfillSummary:
    """Execute a resumable, shadow-only, rollback-safe backfill into a separate collection."""
    target_name, rollback_name = validate_collection_separation(
        target_collection, rollback_collection
    )
    if not stage1_only:
        raise ValueError(
            "Only --stage1-only (zero LLM calls) is supported by this backfill CLI."
        )
    if embedding_dim <= 0:
        raise ValueError(f"embedding_dim must be > 0, got {embedding_dim}.")

    resolved_cfg, provider_name, model_name, emb_fp = _resolve_embedding_config(
        embedding_dim=embedding_dim,
        fake_embedder=fake_embedder,
        cfg=cfg,
    )
    emb_fp_manifest = embedding_fingerprint_from_settings(
        resolved_cfg,
        provider=provider_name,
        model=model_name,
        model_version=model_name if fake_embedder else None,
        dimension=embedding_dim,
    ).to_manifest_dict()

    provider_ctx: Any = None
    if embedder is None:
        if dry_run:
            embedder = make_fake_embedder(embedding_dim)
        elif fake_embedder:
            if os.getenv("WIKIME_ALLOW_FAKE_EMBEDDER") != "1":
                raise ValueError(
                    "Refusing to run with --fake-embedder without WIKIME_ALLOW_FAKE_EMBEDDER=1."
                )
            embedder = make_fake_embedder(embedding_dim)
        else:
            provider_ctx = build_model_provider(resolved_cfg)
            await provider_ctx.__aenter__()

            async def _live_embed(texts: list[str]) -> list[list[float]]:
                vecs = await provider_ctx.embed_texts(
                    texts,
                    input_type="passage",
                    model=resolved_cfg.EMBEDDING_MODEL,
                )
                _validate_embedder_vectors(vecs, len(texts), embedding_dim)
                return vecs

            embedder = _live_embed

    completed_ids = load_checkpoint(checkpoint_file)
    summary = BackfillSummary(
        target_collection=target_name,
        rollback_collection=rollback_name,
        generation_label=generation_label,
        embedding_dim=embedding_dim,
        embedding_fingerprint=emb_fp,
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
    gens_repo = _get_generations_repo(pool)

    try:
        summary.rollback_point_count_before = await _get_rollback_collection_count(
            qdrant_client, rollback_name
        )

        if not dry_run:
            await target_store.ensure_collection()
            if gens_repo is not None:
                try:
                    gen_row = await gens_repo.create_or_get_generation(
                        generation_label=generation_label,
                        collection_name=target_name,
                        embedding_provider=provider_name,
                        embedding_model=model_name,
                        embedding_fingerprint=emb_fp,
                        embedding_dimension=embedding_dim,
                        status="BUILDING",
                    )
                    summary.generation_id = str(gen_row["id"])
                except asyncpg.UndefinedTableError:
                    gens_repo = None

        legacy_items = await _fetch_legacy_items_missing_revisions(
            pool,
            workspace_id=workspace_id,
        )
        if include_legacy_reconstructed and legacy_items:
            for legacy in legacy_items:
                extracted = legacy["extracted_text"]
                if not extracted.strip():
                    summary.skipped_legacy_items.append(
                        {
                            "item_id": legacy["item_id"],
                            "item_version_id": legacy["item_version_id"],
                            "reason": "EMPTY_LEGACY_TEXT",
                        }
                    )
                    continue
                if dry_run:
                    summary.skipped_legacy_items.append(
                        {
                            "item_id": legacy["item_id"],
                            "item_version_id": legacy["item_version_id"],
                            "reason": "WOULD_RECONSTRUCT_DRY_RUN",
                        }
                    )
                    continue
                exact_sha = hashlib.sha256(extracted.encode("utf-8")).hexdigest()
                await evidence_repo.create_backfill_source_revision(
                    workspace_id=legacy["workspace_id"],
                    user_id=legacy["user_id"],
                    item_id=legacy["item_id"],
                    item_version_id=legacy["item_version_id"],
                    source_kind="file" if legacy["source_kind"] == "file" else "pasted_text",
                    exact_text=extracted,
                    exact_sha256=exact_sha,
                    provenance_quality="reconstructed",
                    metadata={"reconstructed_by": "v1_053_backfill_cli"},
                )
        else:
            for legacy in legacy_items:
                summary.skipped_legacy_items.append(
                    {
                        "item_id": legacy["item_id"],
                        "item_version_id": legacy["item_version_id"],
                        "reason": "MISSING_SOURCE_REVISION",
                    }
                )

        candidates = await _fetch_candidate_items(
            pool,
            workspace_id=workspace_id,
            limit=limit,
        )
        summary.items_scanned = len(candidates)

        for item in candidates:
            item_id = item["item_id"]
            rev_key = revision_checkpoint_key(
                item_id, item["item_version_id"], item["source_revision_id"]
            )
            if rev_key in completed_ids or item_id in completed_ids:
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
                    embedding_fingerprint=emb_fp,
                    generation_id=summary.generation_id,
                    gens_repo=gens_repo,
                    chunk_target_tokens=resolved_cfg.CHUNK_TARGET_TOKENS,
                    chunk_hard_max_tokens=resolved_cfg.CHUNK_HARD_MAX_TOKENS,
                    embedding_manifest=emb_fp_manifest,
                    dry_run=dry_run,
                )
                summary.sections_created += int(outcome["sections_created"])
                summary.chunks_created += int(outcome["chunks_created"])
                summary.units_created += int(outcome["units_created"])
                summary.identifiers_created += int(outcome["identifiers_created"])
                summary.vectors_promoted += int(outcome["vectors_promoted"])
                summary.items_backfilled += 1
                if not dry_run:
                    completed_ids.add(rev_key)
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
                        "source_revision_id": item["source_revision_id"],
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
        if provider_ctx is not None:
            await provider_ctx.__aexit__(None, None, None)


async def run_verify_only(
    *,
    postgres_url: str,
    qdrant_url: str,
    qdrant_api_key: str | None = None,
    target_collection: str = DEFAULT_TARGET_COLLECTION,
    rollback_collection: str = DEFAULT_ROLLBACK_COLLECTION,
    generation_label: str = DEFAULT_GENERATION_LABEL,
    embedding_dim: int = DEFAULT_EMBEDDING_DIM,
    workspace_id: str | None = None,
    fake_embedder: bool = False,
    cfg: Settings | None = None,
) -> dict[str, Any]:
    """Verify shadow generation coverage, PG/Qdrant parity, fingerprints, tenant isolation, and search."""
    target_name, rollback_name = validate_collection_separation(
        target_collection, rollback_collection
    )
    _resolved_cfg, _provider_name, _model_name, expected_fp = _resolve_embedding_config(
        embedding_dim=embedding_dim,
        fake_embedder=fake_embedder,
        cfg=cfg,
    )

    pool = await asyncpg.create_pool(postgres_url, min_size=1, max_size=4)
    qdrant_client = AsyncQdrantClient(url=qdrant_url, api_key=qdrant_api_key or None)
    target_store = QdrantVectorStore(
        collection_name=target_name,
        dimension=embedding_dim,
        client=qdrant_client,
    )
    sections_repo = KnowledgeSectionsRepository(pool=pool)
    gens_repo = _get_generations_repo(pool)
    errors: list[str] = []
    report: dict[str, Any] = {
        "mode": "verify_only",
        "target_collection": target_name,
        "rollback_collection": rollback_name,
        "generation_label": generation_label,
        "embedding_dim": embedding_dim,
        "expected_embedding_fingerprint": expected_fp,
        "revisions_expected": 0,
        "revisions_verified": 0,
        "missing_revisions": [],
        "cross_tenant_hits": 0,
        "sample_searches_passed": 0,
        "sample_searches_total": 0,
        "passed": False,
        "errors": errors,
    }
    try:
        if not await qdrant_client.collection_exists(target_name):
            errors.append(f"target_collection_missing:{target_name}")
            return report

        col_info = await qdrant_client.get_collection(target_name)
        col_dim = getattr(getattr(getattr(col_info, "config", None), "params", None), "vectors", None)
        actual_dim = getattr(col_dim, "size", None)
        if actual_dim != embedding_dim:
            errors.append(f"collection_dim_mismatch:expected={embedding_dim},actual={actual_dim}")

        candidates = await _fetch_candidate_items(pool, workspace_id=workspace_id)
        report["revisions_expected"] = len(candidates)

        gen_row: dict[str, Any] | None = None
        if gens_repo is not None:
            try:
                gen_row = await gens_repo.get_generation(generation_label=generation_label)
            except asyncpg.UndefinedTableError:
                gens_repo = None
                gen_row = None

        manifest_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        if gens_repo is not None and gen_row is not None:
            builds = await gens_repo.list_generation_builds(
                generation_id=gen_row["id"],
                workspace_id=workspace_id,
                active_only=True,
            )
            for b in builds:
                manifest_by_key[(str(b["item_id"]), str(b["source_revision_id"]))] = b

        if gen_row is not None and gen_row.get("embedding_fingerprint"):
            gen_fp = str(gen_row["embedding_fingerprint"]).strip()
            if gen_fp and gen_fp != expected_fp:
                errors.append(
                    f"generation_fingerprint_mismatch:db={gen_fp},env={expected_fp}"
                )
        expected_fp_to_check = expected_fp
        report["expected_embedding_fingerprint"] = expected_fp_to_check

        bogus_ws = str(uuid.uuid4())
        bogus_uid = str(uuid.uuid4())
        for item in candidates:
            iid = item["item_id"]
            srid = item["source_revision_id"]
            ws_id = item["workspace_id"]
            uid = item["user_id"]
            build_id: str | None = None
            manifest_entry = manifest_by_key.get((iid, srid))
            if manifest_entry is not None:
                build_id = str(manifest_entry["build_id"])
            else:
                async with pool.acquire() as conn:
                    row_bid = await conn.fetchval(
                        """
                        SELECT b.id
                        FROM knowledge_index_builds b
                        WHERE b.workspace_id = $1
                          AND b.user_id = $2
                          AND b.item_id = $3
                          AND b.item_version_id = $4
                          AND b.generation_label = $5
                          AND b.state IN ('VALIDATED', 'ACTIVE')
                          AND b.manifest_json->>'source_revision_id' = $6
                        ORDER BY b.created_at DESC
                        LIMIT 1;
                        """,
                        uuid.UUID(ws_id),
                        uuid.UUID(uid),
                        uuid.UUID(iid),
                        uuid.UUID(item["item_version_id"]),
                        generation_label,
                        srid,
                    )
                    if row_bid is not None:
                        build_id = str(row_bid)

            if build_id is None:
                report["missing_revisions"].append(
                    {"item_id": iid, "source_revision_id": srid}
                )
                continue

            pg_parity = await sections_repo.verify_build_parity_pg(
                build_id=build_id,
                workspace_id=ws_id,
                user_id=uid,
            )
            if not pg_parity.get("ok"):
                errors.append(f"pg_parity_failed:{build_id}:{pg_parity.get('errors')}")
                continue

            async with pool.acquire() as conn:
                stored_fp = await conn.fetchval(
                    "SELECT embedding_fingerprint FROM knowledge_index_builds WHERE id = $1;",
                    uuid.UUID(build_id),
                )
                chunk_rows = await conn.fetch(
                    "SELECT qdrant_point_id, section_id FROM knowledge_chunks WHERE build_id = $1;",
                    uuid.UUID(build_id),
                )
            if str(stored_fp or "").strip() != expected_fp_to_check:
                errors.append(f"pg_fingerprint_mismatch:{build_id}")
                continue

            exp_pids = [str(r["qdrant_point_id"]) for r in chunk_rows]
            exp_secs = {
                str(r["qdrant_point_id"]): str(r["section_id"])
                for r in chunk_rows
                if r["section_id"] is not None
            }
            q_parity = await target_store.verify_build_vector_parity(
                workspace_id=ws_id,
                user_id=uid,
                build_id=build_id,
                expected_point_ids=exp_pids,
                expected_status="INDEXED",
                expected_section_ids=exp_secs,
            )
            if not q_parity.get("ok"):
                errors.append(f"qdrant_parity_failed:{build_id}")
                continue

            if exp_pids:
                recs = await qdrant_client.retrieve(
                    collection_name=target_name,
                    ids=exp_pids,
                    with_payload=True,
                    with_vectors=True,
                )
                bad_fp = False
                for rec in recs:
                    pl = dict(getattr(rec, "payload", None) or {})
                    vec = getattr(rec, "vector", None)
                    if isinstance(vec, dict):
                        vec = next(iter(vec.values()), None)
                    if vec is None or len(vec) != embedding_dim:
                        errors.append(f"vector_dim_mismatch:{build_id}:{rec.id}")
                        bad_fp = True
                        break
                    if str(pl.get("embedding_fingerprint") or "").strip() != expected_fp_to_check:
                        errors.append(f"qdrant_fingerprint_mismatch:{build_id}:{rec.id}")
                        bad_fp = True
                        break
                if bad_fp:
                    continue

                # Sample search + cross-tenant isolation check using first point vector
                sample_vec = getattr(recs[0], "vector", None)
                if isinstance(sample_vec, dict):
                    sample_vec = next(iter(sample_vec.values()), None)
                if sample_vec is not None:
                    report["sample_searches_total"] += 1
                    hits = await target_store.search(
                        query_vector=sample_vec,
                        workspace_id=ws_id,
                        user_id=uid,
                        build_id=build_id,
                        status="INDEXED",
                        vector_roles=(CHUNK_VECTOR_ROLE,),
                        limit=5,
                    )
                    if any(
                        str((h.payload or {}).get("build_id") or "") == build_id
                        and str((h.payload or {}).get("item_id") or "") == iid
                        and str(h.point_id) in set(exp_pids)
                        for h in hits
                    ):
                        report["sample_searches_passed"] += 1
                    else:
                        errors.append(f"sample_search_failed:{build_id}")
                        continue

                    cross_hits = await target_store.search(
                        query_vector=sample_vec,
                        workspace_id=bogus_ws,
                        user_id=bogus_uid,
                        status="INDEXED",
                        limit=5,
                    )
                    report["cross_tenant_hits"] += len(cross_hits)
                    if cross_hits:
                        errors.append(f"cross_tenant_leak:{build_id}:{len(cross_hits)}")
                        continue

            report["revisions_verified"] += 1

        if report["missing_revisions"]:
            errors.append(f"missing_revisions:{len(report['missing_revisions'])}")

        passed = (
            len(errors) == 0
            and report["revisions_verified"] == report["revisions_expected"]
            and report["cross_tenant_hits"] == 0
            and report["sample_searches_passed"] == report["sample_searches_total"]
        )
        report["passed"] = passed

        if passed and gens_repo is not None and gen_row is not None:
            await gens_repo.mark_generation_validated(
                generation_id=gen_row["id"],
                parity_report=report,
            )
            report["generation_marked_validated"] = True
        return report
    finally:
        await qdrant_client.close()
        await pool.close()


async def run_switch_workspace(
    *,
    postgres_url: str,
    workspace_id: str,
    generation_label: str,
    expected_route_version: int,
    dual_index_generation_label: str | None = None,
    updated_by: str = "backfill_cli",
) -> dict[str, Any]:
    """CAS-switch a workspace route to a validated generation."""
    pool = await asyncpg.create_pool(postgres_url, min_size=1, max_size=2)
    try:
        gens_repo = _get_generations_repo(pool)
        if gens_repo is None:
            raise RuntimeError("KnowledgeGenerationsRepository is unavailable.")
        target = await gens_repo.get_generation(generation_label=generation_label)
        if target is None:
            raise LookupError(f"Target generation {generation_label!r} not found.")
        dual_id: uuid.UUID | None = None
        if dual_index_generation_label:
            dual_gen = await gens_repo.get_generation(
                generation_label=dual_index_generation_label
            )
            if dual_gen is None:
                raise LookupError(
                    f"Dual-index generation {dual_index_generation_label!r} not found."
                )
            dual_id = dual_gen["id"]
        snap = await gens_repo.switch_workspace_route(
            workspace_id=workspace_id,
            expected_route_version=expected_route_version,
            target_generation_id=target["id"],
            dual_index_generation_id=dual_id,
            updated_by=updated_by,
        )
        return {
            "mode": "switch_workspace",
            "workspace_id": str(snap.workspace_id),
            "active_generation_id": str(snap.generation_id),
            "active_generation_label": snap.generation_label,
            "previous_generation_id": (
                str(snap.previous_generation_id) if snap.previous_generation_id else None
            ),
            "dual_index_generation_id": (
                str(snap.dual_index_generation_id) if snap.dual_index_generation_id else None
            ),
            "route_version": snap.route_version,
        }
    finally:
        await pool.close()


async def run_rollback_workspace(
    *,
    postgres_url: str,
    workspace_id: str,
    expected_route_version: int,
    updated_by: str = "backfill_cli",
) -> dict[str, Any]:
    """CAS-rollback a workspace route to its previous generation."""
    pool = await asyncpg.create_pool(postgres_url, min_size=1, max_size=2)
    try:
        gens_repo = _get_generations_repo(pool)
        if gens_repo is None:
            raise RuntimeError("KnowledgeGenerationsRepository is unavailable.")
        snap = await gens_repo.rollback_workspace_route(
            workspace_id=workspace_id,
            expected_route_version=expected_route_version,
            updated_by=updated_by,
        )
        return {
            "mode": "rollback_workspace",
            "workspace_id": str(snap.workspace_id),
            "active_generation_id": str(snap.generation_id),
            "active_generation_label": snap.generation_label,
            "previous_generation_id": (
                str(snap.previous_generation_id) if snap.previous_generation_id else None
            ),
            "route_version": snap.route_version,
        }
    finally:
        await pool.close()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Resumable V1_053 shadow-only backfill/reindex CLI: backfills INDEXED items from "
            "all immutable source revisions into a separate Qdrant collection without "
            "mutating the rollback collection or activating builds."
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
        default=None,
        help="Embedding vector dimension (defaults to Settings().EMBEDDING_DIMENSION).",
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
        help="Optional max number of source revisions to scan.",
    )
    parser.add_argument(
        "--checkpoint-file",
        type=pathlib.Path,
        default=None,
        help="JSON checkpoint file tracking completed item_id:item_version_id:source_revision_id keys.",
    )
    parser.add_argument(
        "--workspace-id",
        default=None,
        help="Optional workspace UUID filter.",
    )
    parser.add_argument(
        "--include-legacy-reconstructed",
        action="store_true",
        help="Create auditable reconstructed source revisions for INDEXED items lacking one.",
    )
    parser.add_argument(
        "--fake-embedder",
        action="store_true",
        help="Use deterministic SHA-256 unit vectors (requires WIKIME_ALLOW_FAKE_EMBEDDER=1).",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify shadow generation coverage, parity, fingerprints, isolation, and sample search.",
    )
    parser.add_argument(
        "--switch-workspace",
        default=None,
        help="Workspace UUID to CAS-switch to --generation-label.",
    )
    parser.add_argument(
        "--rollback-workspace",
        default=None,
        help="Workspace UUID to CAS-rollback to its previous generation.",
    )
    parser.add_argument(
        "--expected-route-version",
        type=int,
        default=None,
        help="Expected current route_version for --switch-workspace / --rollback-workspace.",
    )
    parser.add_argument(
        "--dual-index-generation",
        default=None,
        help="Optional dual-index generation label to set during --switch-workspace.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if not args.postgres_url:
        print(json.dumps({"error": "MISSING_POSTGRES_URL", "message": "--postgres-url or POSTGRES_URL required."}))
        return 2

    if args.switch_workspace and args.rollback_workspace:
        print(json.dumps({"error": "CONFLICTING_MODES", "message": "Specify only one of --switch-workspace or --rollback-workspace."}))
        return 2

    if args.switch_workspace or args.rollback_workspace:
        if args.expected_route_version is None:
            print(json.dumps({"error": "MISSING_ROUTE_VERSION", "message": "--expected-route-version is required."}))
            return 2
        try:
            if args.switch_workspace:
                res = asyncio.run(
                    run_switch_workspace(
                        postgres_url=args.postgres_url,
                        workspace_id=args.switch_workspace,
                        generation_label=args.generation_label,
                        expected_route_version=args.expected_route_version,
                        dual_index_generation_label=args.dual_index_generation,
                    )
                )
            else:
                res = asyncio.run(
                    run_rollback_workspace(
                        postgres_url=args.postgres_url,
                        workspace_id=args.rollback_workspace,
                        expected_route_version=args.expected_route_version,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"error": type(exc).__name__, "message": str(exc)}))
            return 1
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0

    try:
        validate_collection_separation(args.target_collection, args.rollback_collection)
    except ValueError as exc:
        print(json.dumps({"error": "COLLECTION_SAFETY_REFUSAL", "message": str(exc)}))
        return 2

    if not args.qdrant_url:
        print(json.dumps({"error": "MISSING_QDRANT_URL", "message": "--qdrant-url or QDRANT_URL required."}))
        return 2

    resolved_embedding_dim = (
        args.embedding_dim
        if args.embedding_dim is not None
        else Settings().EMBEDDING_DIMENSION
    )

    if args.verify_only:
        try:
            report = asyncio.run(
                run_verify_only(
                    postgres_url=args.postgres_url,
                    qdrant_url=args.qdrant_url,
                    qdrant_api_key=args.qdrant_api_key,
                    target_collection=args.target_collection,
                    rollback_collection=args.rollback_collection,
                    generation_label=args.generation_label,
                    embedding_dim=resolved_embedding_dim,
                    workspace_id=args.workspace_id,
                    fake_embedder=args.fake_embedder,
                )
            )
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"error": type(exc).__name__, "message": str(exc)}))
            return 1
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report.get("passed") else 1

    if args.fake_embedder and not args.dry_run and os.getenv("WIKIME_ALLOW_FAKE_EMBEDDER") != "1":
        print(
            json.dumps(
                {
                    "error": "FAKE_EMBEDDER_REFUSED",
                    "message": "Refusing to run with --fake-embedder without WIKIME_ALLOW_FAKE_EMBEDDER=1.",
                }
            )
        )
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
                embedding_dim=resolved_embedding_dim,
                dry_run=args.dry_run,
                stage1_only=args.stage1_only,
                limit=args.limit,
                checkpoint_file=args.checkpoint_file,
                workspace_id=args.workspace_id,
                include_legacy_reconstructed=args.include_legacy_reconstructed,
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
