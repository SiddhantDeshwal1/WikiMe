"""Phase 6 Stage 6.1 v2 index build artifact orchestration, embedding checks, and validation.

Implements P06.S1.T1-T4:
- P06.S1.T1: Idempotent ``PENDING`` build creation per ``(item_id, item_version_id,
  manifest_fingerprint)`` with expected summary/chunk/identifier counts and
  deterministic UUIDv5 point IDs scoped to ``(build_id, vector_role,
  source_revision_id, chunk_identity)``.
- P06.S1.T2: Separate passage-mode embedding of verified contextual ``retrieval_text``
  and summary routing text in batches <= 32, strictly rejecting cardinality
  mismatch, silent truncation, wrong dimensions, booleans, NaN, and Inf before
  any PG chunk write or Qdrant upsert.
- P06.S1.T3: Idempotent staging of ``knowledge_chunks`` and
  ``knowledge_chunk_identifiers`` under the inactive ``build_id`` plus Qdrant
  upserts tagged ``status="BUILDING"`` so unvalidated data never leaks to
  public ``status="INDEXED"`` queries.
- P06.S1.T4: Completeness validation across PostgreSQL counts/point references,
  Qdrant build counts, retrieved payload metadata, and sample vector retrieval
  before transitioning ``BUILDING -> VALIDATED`` (or ``FAILED`` on any error).
"""

from __future__ import annotations

import inspect
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ConfigDict, Field, model_validator
from qdrant_client.http import models as qmodels
from wikime_db.contracts import (
    NonEmptyStr,
    ProcessingManifest,
    StrictContractModel,
)
from wikime_db.embedding_fingerprint import EmbeddingFingerprint
from wikime_db.repositories._base import as_uuid, borrow_conn, decode_jsonb
from wikime_db.vector_store import (
    EMBEDDING_DIMENSION,
    WIKIME_POINT_NAMESPACE,
    VectorPoint,
    VectorSearchHit,
)

from app.chunking.contextualizer import ManifestChunkArtifact
from app.config import embedding_fingerprint_from_settings
from app.extraction.deterministic_support import extract_identifiers
from app.nvidia.protocols import EmbeddingModel

_ACTIVE_OR_STAGED_BUILD_STATES = ("PENDING", "BUILDING", "VALIDATED", "ACTIVE")
_MAX_EMBED_BATCH_SIZE = 32


def make_v2_point_id(
    build_id: uuid.UUID | str,
    vector_role: str,
    source_revision_id: uuid.UUID | str,
    chunk_identity: int | str,
) -> uuid.UUID:
    """Return a deterministic UUIDv5 Qdrant point ID for a v2 index build vector."""
    bid = str(build_id).strip() if build_id is not None else ""
    if not bid:
        raise ValueError("build_id must be non-empty when building a v2 point ID.")

    role = (vector_role or "").strip().lower()
    if not role:
        raise ValueError("vector_role must be non-empty when building a v2 point ID.")

    rev_id = str(source_revision_id).strip() if source_revision_id is not None else ""
    if not rev_id:
        raise ValueError(
            "source_revision_id must be non-empty when building a v2 point ID."
        )

    if isinstance(chunk_identity, bool):
        raise TypeError("chunk_identity must not be a boolean.")
    if isinstance(chunk_identity, int):
        if chunk_identity < 0:
            raise ValueError("chunk_identity integer must be >= 0.")
        ident = str(chunk_identity)
    else:
        ident = str(chunk_identity).strip() if chunk_identity is not None else ""
        if not ident:
            raise ValueError(
                "chunk_identity must be non-empty when building a v2 point ID."
            )

    key = f"build:{bid}:{role}:{rev_id}:{ident}"
    return uuid.uuid5(WIKIME_POINT_NAMESPACE, key)


class BuildValidationError(RuntimeError):
    """Raised when v2 build embedding, staging, or validation checks fail."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code: str = code
        self.details: dict[str, Any] = dict(details or {})


class EmbeddedBuildVectors(StrictContractModel):
    """Validated passage and optional summary embeddings paired with UUIDv5 point IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chunk_vectors: list[list[float]]
    chunk_point_ids: list[uuid.UUID]
    summary_vector: list[float] | None = None
    summary_point_id: uuid.UUID | None = None
    expected_dimension: int = Field(gt=0)

    @model_validator(mode="after")
    def _validate_alignment(self) -> EmbeddedBuildVectors:
        if len(self.chunk_vectors) != len(self.chunk_point_ids):
            raise ValueError(
                "chunk_vectors and chunk_point_ids must have identical length."
            )
        if (self.summary_vector is None) != (self.summary_point_id is None):
            raise ValueError(
                "summary_vector and summary_point_id must both be set or both None."
            )
        return self


class ChunkIdentifierInput(StrictContractModel):
    """Verbatim chunk-relative identifier span prepared for knowledge_chunk_identifiers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chunk_index: int = Field(ge=0)
    source_revision_id: NonEmptyStr | uuid.UUID
    exact_identifier: NonEmptyStr
    folded_identifier: NonEmptyStr
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)

    @model_validator(mode="after")
    def _validate_span(self) -> ChunkIdentifierInput:
        if self.char_start >= self.char_end:
            raise ValueError("ChunkIdentifierInput requires char_start < char_end.")
        return self


class V2BuildStageResult(StrictContractModel):
    """Structured outcome of staging and validating a v2 knowledge index build."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    build_id: uuid.UUID
    item_id: uuid.UUID
    item_version_id: uuid.UUID
    manifest_fingerprint: str
    state: str
    inserted_chunk_count: int = Field(ge=0)
    inserted_identifier_count: int = Field(ge=0)
    upserted_point_ids: list[uuid.UUID]
    validated_point_count: int = Field(ge=0)
    validation_errors: list[str] = Field(default_factory=list)


def extract_chunk_identifiers(
    chunks: Sequence[ManifestChunkArtifact],
) -> list[ChunkIdentifierInput]:
    """Extract deduplicated verbatim identifier spans relative to each chunk's exact_text."""
    results: list[ChunkIdentifierInput] = []

    for chunk in chunks:
        text = chunk.exact_text
        if not text:
            continue

        extracted = extract_identifiers(text)
        if not extracted:
            continue

        # Match longer identifiers first so shorter substrings do not claim spans inside them.
        unique_idents = sorted(
            {ident for ident in extracted if ident},
            key=lambda token: (-len(token), token),
        )
        occupied = [False] * len(text)
        seen_spans: set[tuple[str, int, int]] = set()
        chunk_matches: list[tuple[int, int, str]] = []

        for ident in unique_idents:
            for match in re.finditer(re.escape(ident), text):
                start, end = match.span()
                if start >= end or any(occupied[start:end]):
                    continue
                dedup_key = (ident, start, end)
                if dedup_key in seen_spans:
                    continue
                seen_spans.add(dedup_key)
                for idx in range(start, end):
                    occupied[idx] = True
                chunk_matches.append((start, end, ident))

        chunk_matches.sort(key=lambda item: (item[0], item[1], item[2]))
        for start, end, ident in chunk_matches:
            results.append(
                ChunkIdentifierInput(
                    chunk_index=chunk.chunk_index,
                    source_revision_id=chunk.source_revision_id,
                    exact_identifier=ident,
                    folded_identifier=ident.casefold(),
                    char_start=start,
                    char_end=end,
                )
            )

    return results


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _filter_supported_kwargs(
    fn: Any,
    candidate_kwargs: Mapping[str, Any],
) -> dict[str, Any]:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return dict(candidate_kwargs)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidate_kwargs)
    return {k: v for k, v in candidate_kwargs.items() if k in params}


def _normalize_build_row(row: Any) -> dict[str, Any]:
    data = dict(row)
    data["manifest_json"] = decode_jsonb(data.get("manifest_json"), default={})
    return data


def _normalize_chunk_row(row: Any) -> dict[str, Any]:
    data = dict(row)
    for field_name, fallback in (
        ("section_heading_path", []),
        ("source_spans", []),
    ):
        data[field_name] = decode_jsonb(data.get(field_name), default=fallback)
    return data


def _extract_point_record(record: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(record, Mapping):
        pid = record.get("id") or record.get("point_id") or ""
        payload = dict(record.get("payload") or {})
        return (str(pid), payload)
    if isinstance(record, VectorSearchHit):
        return (str(record.point_id), dict(record.payload))
    if isinstance(record, VectorPoint):
        return (str(record.resolved_point_id()), record.to_payload())
    pid = getattr(record, "id", None) or getattr(record, "point_id", "")
    payload = dict(getattr(record, "payload", None) or {})
    return (str(pid), payload)


class V2BuildArtifactBuilder:
    """Orchestrator for v2 index build creation, embedding, staging, and validation."""

    def __init__(
        self,
        evidence_repo: Any,
        embedding_model: EmbeddingModel,
        vector_store: Any,
        expected_dimension: int = EMBEDDING_DIMENSION,
        embed_batch_size: int = 32,
        embedding_fingerprint: EmbeddingFingerprint | None = None,
    ) -> None:
        if evidence_repo is None:
            raise ValueError("evidence_repo must not be None.")
        if embedding_model is None:
            raise ValueError("embedding_model must not be None.")
        if vector_store is None:
            raise ValueError("vector_store must not be None.")
        if isinstance(expected_dimension, bool) or int(expected_dimension) < 1:
            raise ValueError("expected_dimension must be a positive integer.")
        if (
            isinstance(embed_batch_size, bool)
            or int(embed_batch_size) < 1
            or int(embed_batch_size) > _MAX_EMBED_BATCH_SIZE
        ):
            raise ValueError(
                f"embed_batch_size must be between 1 and {_MAX_EMBED_BATCH_SIZE}."
            )
        resolved_dim = int(expected_dimension)
        if embedding_fingerprint is not None:
            if embedding_fingerprint.dimension != resolved_dim:
                raise ValueError(
                    f"embedding_fingerprint.dimension ({embedding_fingerprint.dimension}) "
                    f"must match expected_dimension ({resolved_dim})."
                )
            resolved_fp = embedding_fingerprint
        else:
            resolved_fp = embedding_fingerprint_from_settings(dimension=resolved_dim)

        self._evidence_repo = evidence_repo
        self._embedding_model = embedding_model
        self._vector_store = vector_store
        self._expected_dimension = resolved_dim
        self._embed_batch_size = int(embed_batch_size)
        self._embedding_fingerprint = resolved_fp

    @property
    def embedding_fingerprint(self) -> EmbeddingFingerprint:
        return self._embedding_fingerprint

    def _validate_vector_batch(
        self,
        raw_vectors: Any,
        *,
        expected_count: int,
        role: str,
        batch_start: int = 0,
    ) -> list[list[float]]:
        if not isinstance(raw_vectors, Sequence) or isinstance(
            raw_vectors, (str, bytes)
        ):
            raise BuildValidationError(
                f"Embedding provider returned invalid {role} response type.",
                code="VECTOR_CARDINALITY_MISMATCH",
                details={
                    "role": role,
                    "expected_count": expected_count,
                    "actual_count": None,
                    "batch_start": batch_start,
                },
            )
        if len(raw_vectors) != expected_count:
            raise BuildValidationError(
                f"Embedding cardinality mismatch for {role}: expected {expected_count}, got {len(raw_vectors)}.",
                code="VECTOR_CARDINALITY_MISMATCH",
                details={
                    "role": role,
                    "expected_count": expected_count,
                    "actual_count": len(raw_vectors),
                    "batch_start": batch_start,
                },
            )

        validated: list[list[float]] = []
        for offset, raw_vec in enumerate(raw_vectors):
            item_index = batch_start + offset
            if not isinstance(raw_vec, Sequence) or isinstance(raw_vec, (str, bytes)):
                raise BuildValidationError(
                    f"Vector for {role}[{item_index}] is not a numeric sequence.",
                    code="VECTOR_DIMENSION_MISMATCH",
                    details={
                        "role": role,
                        "index": item_index,
                        "expected_dimension": self._expected_dimension,
                        "actual_dimension": None,
                    },
                )
            if len(raw_vec) != self._expected_dimension:
                raise BuildValidationError(
                    f"Vector dimension mismatch for {role}[{item_index}]: "
                    f"expected {self._expected_dimension}, got {len(raw_vec)}.",
                    code="VECTOR_DIMENSION_MISMATCH",
                    details={
                        "role": role,
                        "index": item_index,
                        "expected_dimension": self._expected_dimension,
                        "actual_dimension": len(raw_vec),
                    },
                )

            cleaned: list[float] = []
            for elem_idx, raw_val in enumerate(raw_vec):
                if isinstance(raw_val, bool):
                    raise BuildValidationError(
                        f"Vector {role}[{item_index}][{elem_idx}] contains a boolean.",
                        code="VECTOR_NON_FINITE",
                        details={
                            "role": role,
                            "index": item_index,
                            "element_index": elem_idx,
                        },
                    )
                try:
                    val = float(raw_val)
                except (TypeError, ValueError) as exc:
                    raise BuildValidationError(
                        f"Vector {role}[{item_index}][{elem_idx}] is non-numeric.",
                        code="VECTOR_NON_FINITE",
                        details={
                            "role": role,
                            "index": item_index,
                            "element_index": elem_idx,
                        },
                    ) from exc
                if not math.isfinite(val):
                    raise BuildValidationError(
                        f"Vector {role}[{item_index}][{elem_idx}] is non-finite ({val!r}).",
                        code="VECTOR_NON_FINITE",
                        details={
                            "role": role,
                            "index": item_index,
                            "element_index": elem_idx,
                        },
                    )
                cleaned.append(val)
            validated.append(cleaned)

        return validated

    def _validate_manifest_chunks(
        self,
        *,
        manifest: ProcessingManifest,
        chunks: Sequence[ManifestChunkArtifact],
    ) -> None:
        for chunk in chunks:
            if chunk.manifest_fingerprint != manifest.manifest_fingerprint:
                raise BuildValidationError(
                    f"Chunk {chunk.chunk_index} manifest_fingerprint does not match build manifest.",
                    code="MANIFEST_MISMATCH",
                    details={
                        "chunk_index": chunk.chunk_index,
                        "chunk_manifest": chunk.manifest_fingerprint,
                        "expected_manifest": manifest.manifest_fingerprint,
                    },
                )

    async def _find_existing_build(
        self,
        *,
        item_id: uuid.UUID,
        item_version_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        manifest_fingerprint: str,
        conn: Any | None = None,
    ) -> dict[str, Any] | None:
        if hasattr(self._evidence_repo, "find_index_build_by_manifest"):
            found = await self._evidence_repo.find_index_build_by_manifest(
                item_id=item_id,
                item_version_id=item_version_id,
                workspace_id=workspace_id,
                user_id=user_id,
                manifest_fingerprint=manifest_fingerprint,
                states=_ACTIVE_OR_STAGED_BUILD_STATES,
                conn=conn,
            )
            return _normalize_build_row(found) if found is not None else None

        pool = getattr(self._evidence_repo, "_pool", None)
        async with borrow_conn(pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT *
                FROM knowledge_index_builds
                WHERE item_id = $1
                  AND item_version_id = $2
                  AND workspace_id = $3
                  AND user_id = $4
                  AND manifest_fingerprint = $5
                  AND state IN ('PENDING', 'BUILDING', 'VALIDATED', 'ACTIVE')
                ORDER BY created_at DESC
                LIMIT 1;
                """,
                item_id,
                item_version_id,
                workspace_id,
                user_id,
                manifest_fingerprint,
            )
            return _normalize_build_row(row) if row is not None else None

    async def _list_build_chunks(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        if hasattr(self._evidence_repo, "list_build_chunks"):
            rows = await self._evidence_repo.list_build_chunks(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                conn=conn,
            )
            return [_normalize_chunk_row(row) for row in rows]

        pool = getattr(self._evidence_repo, "_pool", None)
        async with borrow_conn(pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT *
                FROM knowledge_chunks
                WHERE build_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                ORDER BY chunk_index ASC, id ASC;
                """,
                build_id,
                workspace_id,
                user_id,
            )
            return [_normalize_chunk_row(row) for row in rows]

    async def _list_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        if hasattr(self._evidence_repo, "list_chunk_identifiers"):
            rows = await self._evidence_repo.list_chunk_identifiers(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                conn=conn,
            )
            return [dict(row) for row in rows]

        pool = getattr(self._evidence_repo, "_pool", None)
        async with borrow_conn(pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT *
                FROM knowledge_chunk_identifiers
                WHERE build_id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                ORDER BY char_start ASC, id ASC;
                """,
                build_id,
                workspace_id,
                user_id,
            )
            return [dict(row) for row in rows]

    async def _count_qdrant_build_points(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        build_id: uuid.UUID,
        status: str = "BUILDING",
    ) -> int:
        if hasattr(self._vector_store, "count_build_points"):
            count = await _maybe_await(
                self._vector_store.count_build_points(
                    workspace_id=str(workspace_id),
                    user_id=str(user_id),
                    build_id=str(build_id),
                    status=status,
                )
            )
            return int(count)

        if hasattr(self._vector_store, "_client"):
            flt = qmodels.Filter(
                must=[
                    qmodels.FieldCondition(
                        key="workspace_id",
                        match=qmodels.MatchValue(value=str(workspace_id)),
                    ),
                    qmodels.FieldCondition(
                        key="user_id",
                        match=qmodels.MatchValue(value=str(user_id)),
                    ),
                    qmodels.FieldCondition(
                        key="build_id",
                        match=qmodels.MatchValue(value=str(build_id)),
                    ),
                    qmodels.FieldCondition(
                        key="status",
                        match=qmodels.MatchValue(value=status),
                    ),
                ]
            )
            response = await _maybe_await(
                self._vector_store._client.count(
                    collection_name=self._vector_store.collection_name,
                    count_filter=flt,
                    exact=True,
                )
            )
            return int(getattr(response, "count", response))

        if hasattr(self._vector_store, "points"):
            return sum(
                1
                for rec in self._vector_store.points.values()
                if rec["payload"].get("workspace_id") == str(workspace_id)
                and rec["payload"].get("user_id") == str(user_id)
                and rec["payload"].get("build_id") == str(build_id)
                and rec["payload"].get("status") == status
            )

        raise BuildValidationError(
            "Vector store does not support count_build_points.",
            code="VECTOR_STORE_UNSUPPORTED",
        )

    async def _retrieve_qdrant_points_by_ids(
        self,
        *,
        point_ids: Sequence[uuid.UUID],
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> list[Any]:
        if not point_ids:
            return []

        if hasattr(self._vector_store, "retrieve_points_by_ids"):
            fn = self._vector_store.retrieve_points_by_ids
            sig = inspect.signature(fn)
            params = sig.parameters
            kwargs: dict[str, Any] = {}
            if "point_ids" in params:
                kwargs["point_ids"] = list(point_ids)
            elif "ids" in params:
                kwargs["ids"] = list(point_ids)
            if "workspace_id" in params:
                kwargs["workspace_id"] = str(workspace_id)
            if "user_id" in params:
                kwargs["user_id"] = str(user_id)

            if kwargs:
                result = await _maybe_await(fn(**kwargs))
            else:
                result = await _maybe_await(fn(list(point_ids)))
            return list(result or [])

        if hasattr(self._vector_store, "_client"):
            records = await _maybe_await(
                self._vector_store._client.retrieve(
                    collection_name=self._vector_store.collection_name,
                    ids=[str(pid) for pid in point_ids],
                    with_payload=True,
                    with_vectors=False,
                )
            )
            return list(records or [])

        if hasattr(self._vector_store, "points"):
            return [
                self._vector_store.points[str(pid)]
                for pid in point_ids
                if str(pid) in self._vector_store.points
            ]

        raise BuildValidationError(
            "Vector store does not support retrieve_points_by_ids.",
            code="VECTOR_STORE_UNSUPPORTED",
        )

    async def _search_build_sample(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        build_id: uuid.UUID,
        status: str = "BUILDING",
        limit: int = 1,
    ) -> list[VectorSearchHit]:
        fn = self._vector_store.search
        sig = inspect.signature(fn)
        params = sig.parameters
        accepts_kwargs = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        if "build_id" in params or accepts_kwargs:
            hits = await fn(
                query_vector=query_vector,
                workspace_id=str(workspace_id),
                user_id=str(user_id),
                status=status,
                build_id=str(build_id),
                limit=limit,
            )
            return list(hits)

        if hasattr(self._vector_store, "_client"):
            flt = qmodels.Filter(
                must=[
                    qmodels.FieldCondition(
                        key="workspace_id",
                        match=qmodels.MatchValue(value=str(workspace_id)),
                    ),
                    qmodels.FieldCondition(
                        key="user_id",
                        match=qmodels.MatchValue(value=str(user_id)),
                    ),
                    qmodels.FieldCondition(
                        key="build_id",
                        match=qmodels.MatchValue(value=str(build_id)),
                    ),
                    qmodels.FieldCondition(
                        key="status",
                        match=qmodels.MatchValue(value=status),
                    ),
                ]
            )
            response = await _maybe_await(
                self._vector_store._client.query_points(
                    collection_name=self._vector_store.collection_name,
                    query=list(query_vector),
                    query_filter=flt,
                    limit=max(1, int(limit)),
                    with_payload=True,
                )
            )
            raw_points = getattr(response, "points", response) or []
            return [
                VectorSearchHit(
                    point_id=str(getattr(item, "id", "")),
                    score=float(getattr(item, "score", 0.0)),
                    payload=dict(getattr(item, "payload", None) or {}),
                )
                for item in raw_points
            ]

        hits = await fn(
            query_vector=query_vector,
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            status=status,
            limit=max(20, int(limit)),
        )
        filtered = [
            hit
            for hit in hits
            if str(hit.payload.get("build_id", "")) == str(build_id)
        ]
        return filtered[:limit]

    async def get_or_create_build(
        self,
        conn: Any | None = None,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest: ProcessingManifest,
        chunks: Sequence[ManifestChunkArtifact],
        summary_text: str | None = None,
        identifiers: Sequence[ChunkIdentifierInput] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Idempotently return an active/staged build for the manifest or create a PENDING one."""
        iid = as_uuid(item_id)
        ver_id = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        self._validate_manifest_chunks(manifest=manifest, chunks=chunks)
        if (
            manifest.embedding_generation is not None
            and manifest.embedding_generation
            != self._embedding_fingerprint.generation_fingerprint
        ):
            raise BuildValidationError(
                "Manifest embedding_generation does not match builder embedding_fingerprint.",
                code="EMBEDDING_FINGERPRINT_MISMATCH",
                details={
                    "manifest_embedding_generation": manifest.embedding_generation,
                    "builder_embedding_fingerprint": self._embedding_fingerprint.generation_fingerprint,
                },
            )

        existing = await self._find_existing_build(
            item_id=iid,
            item_version_id=ver_id,
            workspace_id=ws_id,
            user_id=uid,
            manifest_fingerprint=manifest.manifest_fingerprint,
            conn=conn,
        )
        if existing is not None:
            return (existing, False)

        resolved_summary = summary_text.strip() if summary_text is not None else ""
        expected_summary_count = 1 if resolved_summary else 0
        expected_chunk_count = len(chunks)
        resolved_identifiers = (
            list(identifiers)
            if identifiers is not None
            else extract_chunk_identifiers(chunks)
        )
        expected_identifier_count = len(resolved_identifiers)

        manifest_json = manifest.model_dump(mode="json")
        manifest_json["embedding_generation"] = (
            manifest.embedding_generation
            or self._embedding_fingerprint.generation_fingerprint
        )
        manifest_json["embedding"] = self._embedding_fingerprint.to_manifest_dict()

        create_kwargs = _filter_supported_kwargs(
            self._evidence_repo.create_index_build,
            {
                "item_id": iid,
                "item_version_id": ver_id,
                "workspace_id": ws_id,
                "user_id": uid,
                "manifest_fingerprint": manifest.manifest_fingerprint,
                "manifest_json": manifest_json,
                "expected_summary_count": expected_summary_count,
                "expected_chunk_count": expected_chunk_count,
                "expected_identifier_count": expected_identifier_count,
                "embedding_fingerprint": self._embedding_fingerprint.generation_fingerprint,
                "generation_label": self._embedding_fingerprint.generation_label,
                "conn": conn,
            },
        )
        created = await self._evidence_repo.create_index_build(**create_kwargs)
        return (_normalize_build_row(created), True)

    async def embed_build_texts(
        self,
        *,
        build_id: uuid.UUID | str,
        chunks: Sequence[ManifestChunkArtifact],
        summary_text: str | None,
        source_revision_id: uuid.UUID | str,
    ) -> EmbeddedBuildVectors:
        """Embed contextual chunk retrieval_text and summary_text separately with strict validation."""
        bid = as_uuid(build_id)
        rev_id = str(source_revision_id).strip()
        if not rev_id:
            raise BuildValidationError(
                "source_revision_id must be non-empty.",
                code="INVALID_SOURCE_REVISION",
            )

        chunk_vectors: list[list[float]] = []
        chunk_point_ids: list[uuid.UUID] = []

        if chunks:
            texts: list[str] = []
            for chunk in chunks:
                if not chunk.retrieval_text or not chunk.retrieval_text.strip():
                    raise BuildValidationError(
                        f"Chunk {chunk.chunk_index} has empty retrieval_text.",
                        code="EMPTY_RETRIEVAL_TEXT",
                        details={"chunk_index": chunk.chunk_index},
                    )
                texts.append(chunk.retrieval_text)
                chunk_point_ids.append(
                    make_v2_point_id(
                        bid,
                        "chunk",
                        chunk.source_revision_id,
                        chunk.chunk_index,
                    )
                )

            for start in range(0, len(texts), self._embed_batch_size):
                batch = texts[start : start + self._embed_batch_size]
                raw_batch = await self._embedding_model.embed_texts(
                    batch,
                    input_type=self._embedding_fingerprint.passage_input_type,
                )
                validated_batch = self._validate_vector_batch(
                    raw_batch,
                    expected_count=len(batch),
                    role="chunk",
                    batch_start=start,
                )
                chunk_vectors.extend(validated_batch)

        summary_vector: list[float] | None = None
        summary_point_id: uuid.UUID | None = None
        resolved_summary = summary_text.strip() if summary_text is not None else ""
        if resolved_summary:
            raw_summary = await self._embedding_model.embed_texts(
                [resolved_summary],
                input_type=self._embedding_fingerprint.passage_input_type,
            )
            validated_summary = self._validate_vector_batch(
                raw_summary,
                expected_count=1,
                role="summary",
                batch_start=0,
            )
            summary_vector = validated_summary[0]
            summary_point_id = make_v2_point_id(
                bid,
                "summary",
                rev_id,
                "summary",
            )

        return EmbeddedBuildVectors(
            chunk_vectors=chunk_vectors,
            chunk_point_ids=chunk_point_ids,
            summary_vector=summary_vector,
            summary_point_id=summary_point_id,
            expected_dimension=self._expected_dimension,
        )

    def _validate_embedded_for_stage(
        self,
        *,
        chunks: Sequence[ManifestChunkArtifact],
        summary_text: str | None,
        embedded: EmbeddedBuildVectors,
    ) -> None:
        if embedded.expected_dimension != self._expected_dimension:
            raise BuildValidationError(
                f"EmbeddedBuildVectors expected_dimension {embedded.expected_dimension} "
                f"does not match builder dimension {self._expected_dimension}.",
                code="VECTOR_DIMENSION_MISMATCH",
                details={
                    "expected_dimension": self._expected_dimension,
                    "actual_dimension": embedded.expected_dimension,
                },
            )
        if len(embedded.chunk_vectors) != len(chunks) or len(
            embedded.chunk_point_ids
        ) != len(chunks):
            raise BuildValidationError(
                f"Chunk vector cardinality mismatch: expected {len(chunks)}, "
                f"got {len(embedded.chunk_vectors)}.",
                code="VECTOR_CARDINALITY_MISMATCH",
                details={
                    "expected_count": len(chunks),
                    "actual_count": len(embedded.chunk_vectors),
                    "role": "chunk",
                },
            )

        self._validate_vector_batch(
            embedded.chunk_vectors,
            expected_count=len(chunks),
            role="chunk",
        )

        has_summary = bool(summary_text and summary_text.strip())
        if has_summary and embedded.summary_vector is None:
            raise BuildValidationError(
                "Summary vector missing for non-empty summary_text.",
                code="VECTOR_CARDINALITY_MISMATCH",
                details={"expected_count": 1, "actual_count": 0, "role": "summary"},
            )
        if not has_summary and embedded.summary_vector is not None:
            raise BuildValidationError(
                "Unexpected summary vector when summary_text is empty.",
                code="VECTOR_CARDINALITY_MISMATCH",
                details={"expected_count": 0, "actual_count": 1, "role": "summary"},
            )
        if embedded.summary_vector is not None:
            self._validate_vector_batch(
                [embedded.summary_vector],
                expected_count=1,
                role="summary",
            )

    async def stage_build_artifacts(
        self,
        *,
        build: Mapping[str, Any],
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest: ProcessingManifest,
        chunks: Sequence[ManifestChunkArtifact],
        summary_text: str | None,
        identifiers: Sequence[ChunkIdentifierInput] | None,
        embedded: EmbeddedBuildVectors,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        """Stage PG chunks/identifiers and Qdrant BUILDING points idempotently."""
        bid = as_uuid(build["id"])
        iid = as_uuid(item_id)
        ver_id = as_uuid(item_version_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        self._validate_manifest_chunks(manifest=manifest, chunks=chunks)
        self._validate_embedded_for_stage(
            chunks=chunks,
            summary_text=summary_text,
            embedded=embedded,
        )

        current_state = str(build["state"])
        if current_state == "PENDING":
            staged_build = await self._evidence_repo.transition_build_state(
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                to_state="BUILDING",
                conn=conn,
            )
        elif current_state == "BUILDING":
            staged_build = _normalize_build_row(build)
        else:
            raise BuildValidationError(
                f"Cannot stage artifacts into build {bid} in state {current_state}.",
                code="INVALID_BUILD_STATE",
                details={"build_id": str(bid), "state": current_state},
            )

        existing_chunks = await self._list_build_chunks(
            build_id=bid,
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        chunks_by_key: dict[tuple[str, int], dict[str, Any]] = {
            (str(as_uuid(row["source_revision_id"])), int(row["chunk_index"])): row
            for row in existing_chunks
        }

        missing_chunks: list[dict[str, Any]] = []
        for idx, chunk in enumerate(chunks):
            chunk_rev = as_uuid(chunk.source_revision_id)
            key = (str(chunk_rev), int(chunk.chunk_index))
            if key in chunks_by_key:
                continue
            missing_chunks.append(
                {
                    "source_revision_id": chunk_rev,
                    "parent_block_id": chunk.parent_block_id,
                    "section_heading_path": list(chunk.heading_path),
                    "chunk_index": chunk.chunk_index,
                    "exact_text": chunk.exact_text,
                    "contextual_prefix": chunk.contextual_prefix,
                    "retrieval_text": chunk.retrieval_text,
                    "exact_token_count": chunk.exact_token_count,
                    "retrieval_token_count": chunk.retrieval_token_count,
                    "source_spans": [
                        span.model_dump(mode="json") for span in chunk.source_spans
                    ],
                    "qdrant_point_id": embedded.chunk_point_ids[idx],
                }
            )

        inserted_chunks: list[dict[str, Any]] = []
        if missing_chunks:
            inserted_chunks = await self._evidence_repo.insert_build_chunks(
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                chunks=missing_chunks,
                conn=conn,
            )
            for row in inserted_chunks:
                key = (str(as_uuid(row["source_revision_id"])), int(row["chunk_index"]))
                chunks_by_key[key] = _normalize_chunk_row(row)

        resolved_identifiers = (
            list(identifiers)
            if identifiers is not None
            else extract_chunk_identifiers(chunks)
        )
        existing_identifiers = await self._list_chunk_identifiers(
            build_id=bid,
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        seen_ident_keys: set[tuple[str, str, str, int, int]] = {
            (
                str(as_uuid(row["chunk_id"])),
                str(as_uuid(row["source_revision_id"])),
                str(row["exact_identifier"]),
                int(row["char_start"]),
                int(row["char_end"]),
            )
            for row in existing_identifiers
        }

        missing_identifiers: list[dict[str, Any]] = []
        for ident in resolved_identifiers:
            ident_rev = as_uuid(ident.source_revision_id)
            chunk_row = chunks_by_key.get((str(ident_rev), int(ident.chunk_index)))
            if chunk_row is None:
                raise BuildValidationError(
                    f"Identifier '{ident.exact_identifier}' references missing chunk "
                    f"index {ident.chunk_index} for source revision {ident_rev}.",
                    code="MISSING_CHUNK_FOR_IDENTIFIER",
                    details={
                        "chunk_index": ident.chunk_index,
                        "source_revision_id": str(ident_rev),
                        "exact_identifier": ident.exact_identifier,
                    },
                )
            cid = as_uuid(chunk_row["id"])
            dedup_key = (
                str(cid),
                str(ident_rev),
                ident.exact_identifier,
                ident.char_start,
                ident.char_end,
            )
            if dedup_key in seen_ident_keys:
                continue
            seen_ident_keys.add(dedup_key)
            missing_identifiers.append(
                {
                    "chunk_id": cid,
                    "source_revision_id": ident_rev,
                    "exact_identifier": ident.exact_identifier,
                    "folded_identifier": ident.folded_identifier,
                    "char_start": ident.char_start,
                    "char_end": ident.char_end,
                }
            )

        inserted_identifiers: list[dict[str, Any]] = []
        if missing_identifiers:
            inserted_identifiers = await self._evidence_repo.insert_chunk_identifiers(
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                identifiers=missing_identifiers,
                conn=conn,
            )

        points_to_upsert: list[VectorPoint] = []
        for idx, chunk in enumerate(chunks):
            chunk_rev = as_uuid(chunk.source_revision_id)
            chunk_row = chunks_by_key[(str(chunk_rev), int(chunk.chunk_index))]
            points_to_upsert.append(
                VectorPoint(
                    item_id=iid,
                    item_version_id=ver_id,
                    workspace_id=ws_id,
                    user_id=uid,
                    vector_role="chunk",
                    vector=embedded.chunk_vectors[idx],
                    status="BUILDING",
                    chunk_index=chunk.chunk_index,
                    point_id=embedded.chunk_point_ids[idx],
                    build_id=str(bid),
                    source_revision_id=str(chunk_rev),
                    payload={
                        "manifest_fingerprint": manifest.manifest_fingerprint,
                        "chunk_id": str(chunk_row["id"]),
                    },
                )
            )

        if embedded.summary_vector is not None and embedded.summary_point_id is not None:
            points_to_upsert.append(
                VectorPoint(
                    item_id=iid,
                    item_version_id=ver_id,
                    workspace_id=ws_id,
                    user_id=uid,
                    vector_role="summary",
                    vector=embedded.summary_vector,
                    status="BUILDING",
                    chunk_index=None,
                    point_id=embedded.summary_point_id,
                    build_id=str(bid),
                    source_revision_id=str(manifest.source_revision_id).strip(),
                    payload={
                        "manifest_fingerprint": manifest.manifest_fingerprint,
                    },
                )
            )

        upserted_point_ids = (
            await self._vector_store.upsert_version_points(points=points_to_upsert)
            if points_to_upsert
            else []
        )

        return {
            "build": staged_build,
            "newly_inserted_chunk_count": len(inserted_chunks),
            "newly_inserted_identifier_count": len(inserted_identifiers),
            "total_chunk_count": len(chunks_by_key),
            "total_identifier_count": len(seen_ident_keys),
            "upserted_point_ids": list(upserted_point_ids),
        }

    def _validate_pg_build_state(
        self,
        *,
        build: Mapping[str, Any],
        manifest: ProcessingManifest,
        pg_chunks: Sequence[Mapping[str, Any]],
        pg_ident_count: int,
        embedded: EmbeddedBuildVectors,
    ) -> tuple[list[str], str]:
        errors: list[str] = []
        failure_code = "BUILD_VALIDATION_FAILED"

        if str(build["manifest_fingerprint"]) != manifest.manifest_fingerprint:
            failure_code = "MANIFEST_MISMATCH"
            errors.append(
                f"manifest_fingerprint mismatch: build has {build['manifest_fingerprint']}, "
                f"expected {manifest.manifest_fingerprint}."
            )

        expected_chunk_count = int(build.get("expected_chunk_count", 0))
        expected_summary_count = int(build.get("expected_summary_count", 0))
        expected_identifier_count = int(build.get("expected_identifier_count", 0))

        if len(pg_chunks) != expected_chunk_count:
            errors.append(
                f"PG knowledge_chunks count mismatch: expected {expected_chunk_count}, found {len(pg_chunks)}."
            )
        if len(pg_chunks) != len(embedded.chunk_point_ids):
            errors.append(
                f"PG knowledge_chunks count ({len(pg_chunks)}) does not match embedded "
                f"chunk_point_ids ({len(embedded.chunk_point_ids)})."
            )

        actual_summary_count = 1 if embedded.summary_point_id is not None else 0
        if actual_summary_count != expected_summary_count:
            errors.append(
                f"Summary count mismatch: expected {expected_summary_count}, got {actual_summary_count}."
            )

        if pg_ident_count != expected_identifier_count:
            errors.append(
                f"PG knowledge_chunk_identifiers count mismatch: expected {expected_identifier_count}, "
                f"found {pg_ident_count}."
            )

        expected_item_id = as_uuid(build["item_id"])
        expected_ver_id = as_uuid(build["item_version_id"])
        expected_pid_list = list(embedded.chunk_point_ids)
        actual_pid_list: list[uuid.UUID | None] = []
        for idx, chunk_row in enumerate(pg_chunks):
            if as_uuid(chunk_row["item_id"]) != expected_item_id:
                errors.append(
                    f"PG chunk {chunk_row.get('id')} item_id {chunk_row['item_id']} != {expected_item_id}."
                )
            if as_uuid(chunk_row["item_version_id"]) != expected_ver_id:
                errors.append(
                    f"PG chunk {chunk_row.get('id')} item_version_id {chunk_row['item_version_id']} != {expected_ver_id}."
                )
            raw_pid = chunk_row.get("qdrant_point_id")
            parsed_pid = as_uuid(raw_pid) if raw_pid is not None else None
            actual_pid_list.append(parsed_pid)
            if parsed_pid is None:
                errors.append(
                    f"PG chunk index {chunk_row.get('chunk_index', idx)} missing qdrant_point_id."
                )

        if len(actual_pid_list) == len(expected_pid_list) and any(
            actual != expected
            for actual, expected in zip(actual_pid_list, expected_pid_list)
        ):
            errors.append(
                "PG chunk qdrant_point_id list does not match deterministic embedded chunk_point_ids."
            )

        return errors, failure_code

    async def _validate_qdrant_build_points(
        self,
        *,
        build: Mapping[str, Any],
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        embedded: EmbeddedBuildVectors,
    ) -> tuple[list[str], int, str]:
        bid = as_uuid(build["id"])
        expected_item_id = str(as_uuid(build["item_id"]))
        expected_ver_id = str(as_uuid(build["item_version_id"]))
        expected_chunk_pids = {str(pid): "chunk" for pid in embedded.chunk_point_ids}
        expected_roles: dict[str, str] = dict(expected_chunk_pids)
        if embedded.summary_point_id is not None:
            expected_roles[str(embedded.summary_point_id)] = "summary"

        expected_point_ids: list[uuid.UUID] = list(embedded.chunk_point_ids)
        if embedded.summary_point_id is not None:
            expected_point_ids.append(embedded.summary_point_id)
        expected_total_points = len(expected_point_ids)

        errors: list[str] = []
        validated_count = 0
        failure_code = "QDRANT_VALIDATION_FAILED"

        try:
            qdrant_count = await self._count_qdrant_build_points(
                workspace_id=workspace_id,
                user_id=user_id,
                build_id=bid,
                status="BUILDING",
            )
            if qdrant_count != expected_total_points:
                errors.append(
                    f"Qdrant BUILDING point count mismatch: expected {expected_total_points}, found {qdrant_count}."
                )

            retrieved = await self._retrieve_qdrant_points_by_ids(
                point_ids=expected_point_ids,
                workspace_id=workspace_id,
                user_id=user_id,
            )
            retrieved_by_id: dict[str, dict[str, Any]] = {}
            for rec in retrieved:
                pid_str, payload = _extract_point_record(rec)
                if pid_str:
                    retrieved_by_id[pid_str] = payload

            for pid in expected_point_ids:
                pid_str = str(pid)
                payload = retrieved_by_id.get(pid_str)
                if payload is None:
                    errors.append(f"Missing expected Qdrant point {pid_str} for build {bid}.")
                    continue

                expected_role = expected_roles[pid_str]
                point_ok = True
                checks = (
                    ("build_id", str(bid)),
                    ("workspace_id", str(workspace_id)),
                    ("user_id", str(user_id)),
                    ("item_id", expected_item_id),
                    ("item_version_id", expected_ver_id),
                    ("status", "BUILDING"),
                    ("vector_role", expected_role),
                )
                for key, expected_val in checks:
                    actual_val = payload.get(key)
                    if str(actual_val) != expected_val:
                        point_ok = False
                        errors.append(
                            f"Qdrant point {pid_str} payload '{key}' mismatch: "
                            f"expected {expected_val!r}, got {actual_val!r}."
                        )
                if point_ok:
                    validated_count += 1

            sample_vector: list[float] | None = None
            sample_expected_pid: str | None = None
            if embedded.chunk_vectors:
                sample_vector = embedded.chunk_vectors[0]
                sample_expected_pid = str(embedded.chunk_point_ids[0])
            elif embedded.summary_vector is not None and embedded.summary_point_id is not None:
                sample_vector = embedded.summary_vector
                sample_expected_pid = str(embedded.summary_point_id)

            if sample_vector is not None and sample_expected_pid is not None:
                hits = await self._search_build_sample(
                    query_vector=sample_vector,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    build_id=bid,
                    status="BUILDING",
                    limit=1,
                )
                if not hits:
                    errors.append(
                        f"Sample Qdrant query returned 0 hits for build {bid} in BUILDING status."
                    )
                else:
                    top_hit = hits[0]
                    if str(top_hit.point_id) != sample_expected_pid:
                        errors.append(
                            f"Sample Qdrant query top hit point_id mismatch: "
                            f"expected {sample_expected_pid}, got {top_hit.point_id}."
                        )
                    if str(top_hit.payload.get("build_id")) != str(bid):
                        errors.append(
                            f"Sample Qdrant query top hit build_id mismatch: "
                            f"expected {bid}, got {top_hit.payload.get('build_id')!r}."
                        )
                    if str(top_hit.payload.get("status")) != "BUILDING":
                        errors.append(
                            f"Sample Qdrant query top hit status mismatch: "
                            f"expected 'BUILDING', got {top_hit.payload.get('status')!r}."
                        )
                    if str(top_hit.payload.get("item_version_id")) != expected_ver_id:
                        errors.append(
                            f"Sample Qdrant query top hit item_version_id mismatch: "
                            f"expected {expected_ver_id}, got {top_hit.payload.get('item_version_id')!r}."
                        )
        except Exception as exc:  # noqa: BLE001
            failure_code = "QDRANT_PROVIDER_ERROR"
            errors.append(f"Qdrant validation error: {exc}")

        return errors, validated_count, failure_code

    async def validate_and_finalize_build(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest: ProcessingManifest,
        embedded: EmbeddedBuildVectors,
        conn: Any | None = None,
    ) -> V2BuildStageResult:
        """Verify PG + Qdrant completeness and transition BUILDING -> VALIDATED or FAILED."""
        bid = as_uuid(build_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        build = await self._evidence_repo.get_index_build(
            build_id=bid,
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        if build is None:
            raise BuildValidationError(
                f"Build {bid} not found for tenant.",
                code="BUILD_NOT_FOUND",
                details={"build_id": str(bid)},
            )
        build = _normalize_build_row(build)

        if build["state"] != "BUILDING":
            raise BuildValidationError(
                f"Cannot validate build {bid} in state {build['state']}.",
                code="INVALID_BUILD_STATE",
                details={"build_id": str(bid), "state": build["state"]},
            )

        pg_chunks = await self._list_build_chunks(
            build_id=bid,
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        pg_identifiers = await self._list_chunk_identifiers(
            build_id=bid,
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        pg_ident_count = len(pg_identifiers)

        pg_errors, pg_failure_code = self._validate_pg_build_state(
            build=build,
            manifest=manifest,
            pg_chunks=pg_chunks,
            pg_ident_count=pg_ident_count,
            embedded=embedded,
        )
        qdrant_errors, validated_point_count, qdrant_failure_code = (
            await self._validate_qdrant_build_points(
                build=build,
                workspace_id=ws_id,
                user_id=uid,
                embedded=embedded,
            )
        )

        validation_errors = [*pg_errors, *qdrant_errors]
        expected_point_ids = list(embedded.chunk_point_ids)
        if embedded.summary_point_id is not None:
            expected_point_ids.append(embedded.summary_point_id)

        if validation_errors:
            failure_code = pg_failure_code if pg_errors else qdrant_failure_code
            failed_build = await self._evidence_repo.transition_build_state(
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                to_state="FAILED",
                failure_code=failure_code,
                failure_message="; ".join(validation_errors)[:2000],
                conn=conn,
            )
            return V2BuildStageResult(
                build_id=bid,
                item_id=as_uuid(build["item_id"]),
                item_version_id=as_uuid(build["item_version_id"]),
                manifest_fingerprint=manifest.manifest_fingerprint,
                state=str(failed_build["state"]),
                inserted_chunk_count=len(pg_chunks),
                inserted_identifier_count=pg_ident_count,
                upserted_point_ids=expected_point_ids,
                validated_point_count=validated_point_count,
                validation_errors=validation_errors,
            )

        validated_build = await self._evidence_repo.transition_build_state(
            build_id=bid,
            workspace_id=ws_id,
            user_id=uid,
            to_state="VALIDATED",
            conn=conn,
        )
        return V2BuildStageResult(
            build_id=bid,
            item_id=as_uuid(build["item_id"]),
            item_version_id=as_uuid(build["item_version_id"]),
            manifest_fingerprint=manifest.manifest_fingerprint,
            state=str(validated_build["state"]),
            inserted_chunk_count=len(pg_chunks),
            inserted_identifier_count=pg_ident_count,
            upserted_point_ids=expected_point_ids,
            validated_point_count=validated_point_count,
            validation_errors=[],
        )

    async def run_build(
        self,
        conn: Any | None = None,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest: ProcessingManifest,
        chunks: Sequence[ManifestChunkArtifact],
        summary_text: str | None = None,
        identifiers: Sequence[ChunkIdentifierInput] | None = None,
        source_revision_id: uuid.UUID | str | None = None,
    ) -> V2BuildStageResult:
        """Run Steps 1-4 end-to-end with idempotent retry & interrupted-write recovery."""
        resolved_identifiers = (
            list(identifiers)
            if identifiers is not None
            else extract_chunk_identifiers(chunks)
        )
        build, _ = await self.get_or_create_build(
            conn=conn,
            item_id=item_id,
            item_version_id=item_version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            manifest=manifest,
            chunks=chunks,
            summary_text=summary_text,
            identifiers=resolved_identifiers,
        )

        bid = as_uuid(build["id"])
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        rev_id = (
            source_revision_id
            if source_revision_id is not None
            else manifest.source_revision_id
        )

        if build["state"] in {"VALIDATED", "ACTIVE"}:
            pg_chunks = await self._list_build_chunks(
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                conn=conn,
            )
            pg_identifiers = await self._list_chunk_identifiers(
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                conn=conn,
            )
            point_ids: list[uuid.UUID] = [
                as_uuid(row["qdrant_point_id"])
                for row in pg_chunks
                if row.get("qdrant_point_id") is not None
            ]
            if int(build.get("expected_summary_count", 0)) > 0:
                point_ids.append(
                    make_v2_point_id(bid, "summary", rev_id, "summary")
                )
            return V2BuildStageResult(
                build_id=bid,
                item_id=as_uuid(build["item_id"]),
                item_version_id=as_uuid(build["item_version_id"]),
                manifest_fingerprint=manifest.manifest_fingerprint,
                state=str(build["state"]),
                inserted_chunk_count=len(pg_chunks),
                inserted_identifier_count=len(pg_identifiers),
                upserted_point_ids=point_ids,
                validated_point_count=len(point_ids),
                validation_errors=[],
            )

        try:
            embedded = await self.embed_build_texts(
                build_id=bid,
                chunks=chunks,
                summary_text=summary_text,
                source_revision_id=rev_id,
            )
        except BuildValidationError as exc:
            await self._evidence_repo.transition_build_state(
                build_id=bid,
                workspace_id=ws_id,
                user_id=uid,
                to_state="FAILED",
                failure_code=exc.code,
                failure_message=str(exc)[:2000],
                conn=conn,
            )
            raise

        # Leave build in BUILDING state if stage_build_artifacts is interrupted so retries resume cleanly.
        await self.stage_build_artifacts(
            build=build,
            item_id=item_id,
            item_version_id=item_version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            manifest=manifest,
            chunks=chunks,
            summary_text=summary_text,
            identifiers=resolved_identifiers,
            embedded=embedded,
            conn=conn,
        )

        return await self.validate_and_finalize_build(
            build_id=bid,
            workspace_id=workspace_id,
            user_id=user_id,
            manifest=manifest,
            embedded=embedded,
            conn=conn,
        )


__all__ = [
    "BuildValidationError",
    "ChunkIdentifierInput",
    "EmbeddedBuildVectors",
    "V2BuildArtifactBuilder",
    "V2BuildStageResult",
    "embedding_fingerprint_from_settings",
    "extract_chunk_identifiers",
    "make_v2_point_id",
]
