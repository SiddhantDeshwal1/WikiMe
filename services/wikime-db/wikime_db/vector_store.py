"""Qdrant vector store abstraction and 2,048-dim implementation for WikiMe."""

from __future__ import annotations

import inspect
import math
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qmodels

DEFAULT_QDRANT_COLLECTION_NAME = "wikime_memories_v1_2048"
EMBEDDING_DIMENSION = 2048
WIKIME_POINT_NAMESPACE = uuid.UUID("a4b8f19c-3d2e-4f7a-9b1c-6e8d2a0f4c12")

PAYLOAD_INDEX_FIELDS: tuple[str, ...] = (
    "workspace_id",
    "user_id",
    "item_id",
    "item_version_id",
    "build_id",
    "source_revision_id",
    "status",
    "vector_role",
    "section_id",
    "unit_id",
    "subject_scope",
    "publication_state",
    "tags",
)

REQUIRED_PAYLOAD_FIELDS: tuple[str, ...] = (
    "workspace_id",
    "user_id",
    "item_id",
    "item_version_id",
    "status",
    "vector_role",
)


def make_point_id(
    item_version_id: uuid.UUID | str,
    vector_role: str,
    chunk_index: int | None = None,
) -> uuid.UUID:
    """Return a deterministic UUIDv5 Qdrant point ID for an item version vector."""
    role = (vector_role or "").strip().lower()
    if not role:
        raise ValueError("vector_role must be non-empty when building a point ID.")
    idx = 0 if chunk_index is None else int(chunk_index)
    if idx < 0:
        raise ValueError("chunk_index must be >= 0.")
    key = f"{item_version_id}:{role}:{idx}"
    return uuid.uuid5(WIKIME_POINT_NAMESPACE, key)


def make_v2_build_point_id(
    build_id: uuid.UUID | str,
    vector_role: str,
    source_revision_id: uuid.UUID | str,
    chunk_identity: int | str,
) -> uuid.UUID:
    """Return a deterministic UUIDv5 Qdrant point ID scoped to a v2 index build."""
    bid = _require_non_empty_id(build_id, "build_id")
    role = (vector_role or "").strip().lower()
    if not role:
        raise ValueError("vector_role must be non-empty when building a point ID.")
    srid = _require_non_empty_id(source_revision_id, "source_revision_id")
    if isinstance(chunk_identity, bool):
        raise ValueError(  # noqa: TRY004
            "chunk_identity must be a non-empty str or int >= 0."
        )
    if isinstance(chunk_identity, int):
        if chunk_identity < 0:
            raise ValueError("chunk_identity must be >= 0.")
        identity = str(chunk_identity)
    elif isinstance(chunk_identity, str):
        identity = chunk_identity.strip()
        if not identity:
            raise ValueError("chunk_identity must be non-empty.")
    else:
        raise ValueError(  # noqa: TRY004
            "chunk_identity must be a non-empty str or int >= 0."
        )
    key = f"build:{bid}:{role}:{srid}:{identity}"
    return uuid.uuid5(WIKIME_POINT_NAMESPACE, key)


@dataclass(slots=True, frozen=True)
class VectorPoint:
    """Normalized vector payload prepared for Qdrant upsert."""

    item_id: uuid.UUID | str
    item_version_id: uuid.UUID | str
    workspace_id: uuid.UUID | str
    user_id: uuid.UUID | str
    vector_role: str
    vector: Sequence[float]
    status: str = "INDEXED"
    chunk_index: int | None = None
    point_id: uuid.UUID | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    build_id: uuid.UUID | str | None = None
    source_revision_id: uuid.UUID | str | None = None

    def resolved_point_id(self) -> uuid.UUID:
        """Return explicit point_id or deterministic UUIDv5 derived from build or version identity."""
        if self.point_id is not None:
            return self.point_id
        if self.build_id is not None and self.source_revision_id is not None:
            return make_v2_build_point_id(
                self.build_id,
                self.vector_role,
                self.source_revision_id,
                self.chunk_index if self.chunk_index is not None else 0,
            )
        return make_point_id(self.item_version_id, self.vector_role, self.chunk_index)

    def to_payload(self) -> dict[str, Any]:
        """Build Qdrant payload enforcing canonical tenant and version keys."""
        merged = dict(self.payload)
        merged["workspace_id"] = str(self.workspace_id)
        merged["user_id"] = str(self.user_id)
        merged["item_id"] = str(self.item_id)
        merged["item_version_id"] = str(self.item_version_id)
        merged["status"] = str(self.status)
        merged["vector_role"] = str(self.vector_role)
        if self.chunk_index is not None:
            merged["chunk_index"] = int(self.chunk_index)
        if self.build_id is not None:
            merged["build_id"] = str(self.build_id)
        if self.source_revision_id is not None:
            merged["source_revision_id"] = str(self.source_revision_id)
        return merged


@dataclass(slots=True, frozen=True)
class VectorSearchHit:
    """Normalized vector similarity result returned by VectorIndex.search."""

    point_id: str
    score: float
    payload: dict[str, Any]


@runtime_checkable
class VectorIndex(Protocol):
    """Dependency Inversion Protocol for vector storage and semantic search."""

    @property
    def collection_name(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    async def ensure_collection(self) -> None: ...

    async def upsert_version_points(
        self,
        *,
        points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]: ...

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
    ) -> list[VectorSearchHit]: ...

    async def swap_item_version(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        new_version_id: uuid.UUID | str,
        new_points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]: ...

    async def delete_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str | None = None,
    ) -> None: ...

    async def reconcile_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        active_version_id: uuid.UUID | str | None,
    ) -> int: ...


@runtime_checkable
class BuildAwareVectorIndex(VectorIndex, Protocol):
    """Additive Protocol extending VectorIndex with v2 build lifecycle operations."""

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
        build_id: uuid.UUID | str | None = None,
        source_revision_ids: Sequence[uuid.UUID | str] | None = None,
        tags: Sequence[str] | None = None,
    ) -> list[VectorSearchHit]: ...

    async def set_item_payload(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        payload: Mapping[str, Any],
    ) -> None: ...

    async def set_build_points_status(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str,
    ) -> None: ...

    async def count_build_points(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str | None = None,
    ) -> int: ...

    async def retrieve_points_by_ids(
        self,
        *,
        point_ids: Sequence[uuid.UUID | str],
        with_payload: bool = True,
        with_vectors: bool = False,
    ) -> list[VectorSearchHit]: ...

    async def delete_build_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str | None = None,
        build_id: uuid.UUID | str | None = None,
        exclude_build_id: uuid.UUID | str | None = None,
        source_revision_id: uuid.UUID | str | None = None,
    ) -> None: ...


async def _maybe_await(result: Any) -> Any:
    """Support both async and sync Qdrant clients or test doubles uniformly."""
    if inspect.isawaitable(result):
        return await result
    return result


def _require_non_empty_id(value: uuid.UUID | str, field_name: str) -> str:
    text = str(value).strip() if value is not None else ""
    if not text:
        raise ValueError(f"{field_name} must be provided and non-empty.")
    return text


class QdrantVectorStore:
    """Qdrant implementation of VectorIndex with strict 2,048-dim and tenant guards."""

    def __init__(
        self,
        *,
        url: str | None = None,
        api_key: str | None = None,
        collection_name: str | None = None,
        dimension: int | None = None,
        client: Any | None = None,
        upsert_batch_size: int = 100,
    ) -> None:
        raw_url = url if url is not None else os.getenv("QDRANT_URL", "")
        resolved_url = str(raw_url).strip() or "http://qdrant:6333"
        raw_api_key = api_key if api_key is not None else os.getenv("QDRANT_API_KEY")
        resolved_api_key = (
            str(raw_api_key).strip() or None if raw_api_key is not None else None
        )
        resolved_collection = (
            collection_name
            or os.getenv("QDRANT_COLLECTION_NAME")
            or DEFAULT_QDRANT_COLLECTION_NAME
        )
        resolved_dimension = (
            int(dimension)
            if dimension is not None
            else int(os.getenv("EMBEDDING_DIMENSION", str(EMBEDDING_DIMENSION)))
        )
        if resolved_dimension <= 0:
            raise ValueError("EMBEDDING_DIMENSION must be a positive integer.")

        self._collection_name = resolved_collection
        self._dimension = resolved_dimension
        self._upsert_batch_size = max(1, int(upsert_batch_size))
        self._owns_client = client is None
        self._client = (
            client
            if client is not None
            else AsyncQdrantClient(url=resolved_url, api_key=resolved_api_key)
        )

    @property
    def collection_name(self) -> str:
        return self._collection_name

    @property
    def dimension(self) -> int:
        return self._dimension

    async def close(self) -> None:
        """Close the underlying Qdrant client if owned by this instance."""
        if self._owns_client and hasattr(self._client, "close"):
            await _maybe_await(self._client.close())

    def validate_vector_dimension(self, vector: Sequence[float]) -> list[float]:
        """Validate vector length equals configured EMBEDDING_DIMENSION and all items are finite."""
        if vector is None:
            raise ValueError(
                f"Vector dimension mismatch: expected {self._dimension}, got None."
            )
        values: list[float] = []
        for idx, v in enumerate(vector):
            if isinstance(v, bool):
                raise ValueError(  # noqa: TRY004
                    f"Vector element at index {idx} must be numeric, got bool."
                )
            val = float(v)
            if not math.isfinite(val):
                raise ValueError(
                    f"Vector element at index {idx} must be finite, got {val}."
                )
            values.append(val)
        if len(values) != self._dimension:
            raise ValueError(
                f"Vector dimension mismatch: expected {self._dimension}, got {len(values)}."
            )
        return values

    def _validate_existing_collection_params(self, collection_info: Any) -> None:
        """Verify existing Qdrant collection vector size and cosine metric."""
        config = getattr(collection_info, "config", None)
        params = getattr(config, "params", None)
        vectors = getattr(params, "vectors", None)

        if isinstance(vectors, Mapping):
            vector_params = vectors.get("") or next(iter(vectors.values()), None)
        else:
            vector_params = vectors

        if vector_params is None:
            raise ValueError(
                f"Existing Qdrant collection '{self._collection_name}' has no vector config."
            )

        existing_size = getattr(vector_params, "size", None)
        if existing_size != self._dimension:
            raise ValueError(
                f"Qdrant collection '{self._collection_name}' dimension mismatch: "
                f"expected {self._dimension}, found {existing_size}."
            )

        existing_distance = getattr(vector_params, "distance", None)
        distance_value = (
            existing_distance.value
            if hasattr(existing_distance, "value")
            else str(existing_distance)
        )
        if str(distance_value).lower() != "cosine":
            raise ValueError(
                f"Qdrant collection '{self._collection_name}' distance mismatch: "
                f"expected Cosine, found {existing_distance}."
            )

    async def ensure_collection(self) -> None:
        """Idempotently create or validate the 2,048-dim collection and keyword payload indexes."""
        exists = await _maybe_await(
            self._client.collection_exists(self._collection_name)
        )
        if not exists:
            await _maybe_await(
                self._client.create_collection(
                    collection_name=self._collection_name,
                    vectors_config=qmodels.VectorParams(
                        size=self._dimension,
                        distance=qmodels.Distance.COSINE,
                        on_disk=True,
                    ),
                    hnsw_config=qmodels.HnswConfigDiff(
                        m=16,
                        ef_construct=100,
                        full_scan_threshold=1000,
                        on_disk=False,
                    ),
                )
            )
        else:
            info = await _maybe_await(
                self._client.get_collection(self._collection_name)
            )
            self._validate_existing_collection_params(info)

        for field_name in PAYLOAD_INDEX_FIELDS:
            await _maybe_await(
                self._client.create_payload_index(
                    collection_name=self._collection_name,
                    field_name=field_name,
                    field_schema=qmodels.PayloadSchemaType.KEYWORD,
                    wait=True,
                )
            )

    async def upsert_version_points(
        self,
        *,
        points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]:
        """Validate dimensions and tenant payload, then deterministically upsert points."""
        if not points:
            return []

        prepared: list[qmodels.PointStruct] = []
        point_ids: list[uuid.UUID] = []

        for point in points:
            _require_non_empty_id(point.workspace_id, "workspace_id")
            _require_non_empty_id(point.user_id, "user_id")
            _require_non_empty_id(point.item_id, "item_id")
            _require_non_empty_id(point.item_version_id, "item_version_id")
            _require_non_empty_id(point.vector_role, "vector_role")
            _require_non_empty_id(point.status, "status")
            if point.build_id is not None:
                _require_non_empty_id(point.build_id, "build_id")
            if point.source_revision_id is not None:
                _require_non_empty_id(point.source_revision_id, "source_revision_id")

            validated_vec = self.validate_vector_dimension(point.vector)
            pid = point.resolved_point_id()
            point_ids.append(pid)
            prepared.append(
                qmodels.PointStruct(
                    id=str(pid),
                    vector=validated_vec,
                    payload=point.to_payload(),
                )
            )

        for start in range(0, len(prepared), self._upsert_batch_size):
            batch = prepared[start : start + self._upsert_batch_size]
            await _maybe_await(
                self._client.upsert(
                    collection_name=self._collection_name,
                    points=batch,
                    wait=True,
                )
            )

        return point_ids

    def build_tenant_filter(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        status: str = "INDEXED",
        vector_roles: Sequence[str] | None = None,
        item_id: uuid.UUID | str | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
        exclude_item_version_id: uuid.UUID | str | None = None,
        build_id: uuid.UUID | str | None = None,
        source_revision_ids: Sequence[uuid.UUID | str] | None = None,
        tags: Sequence[str] | None = None,
    ) -> qmodels.Filter:
        """Build strict Qdrant filter enforcing workspace_id, user_id, and status."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")
        st = _require_non_empty_id(status, "status") if status else "INDEXED"

        must: list[qmodels.FieldCondition] = [
            qmodels.FieldCondition(
                key="workspace_id",
                match=qmodels.MatchValue(value=ws_id),
            ),
            qmodels.FieldCondition(
                key="user_id",
                match=qmodels.MatchValue(value=uid),
            ),
            qmodels.FieldCondition(
                key="status",
                match=qmodels.MatchValue(value=st),
            ),
        ]

        if item_id is not None:
            must.append(
                qmodels.FieldCondition(
                    key="item_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(item_id, "item_id")
                    ),
                )
            )

        if build_id is not None:
            must.append(
                qmodels.FieldCondition(
                    key="build_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(build_id, "build_id")
                    ),
                )
            )

        if source_revision_ids:
            rev_ids = [
                str(rid).strip()
                for rid in source_revision_ids
                if rid is not None and str(rid).strip()
            ]
            if len(rev_ids) == 1:
                must.append(
                    qmodels.FieldCondition(
                        key="source_revision_id",
                        match=qmodels.MatchValue(value=rev_ids[0]),
                    )
                )
            elif rev_ids:
                must.append(
                    qmodels.FieldCondition(
                        key="source_revision_id",
                        match=qmodels.MatchAny(any=rev_ids),
                    )
                )

        if vector_roles:
            roles = [str(r) for r in vector_roles if str(r).strip()]
            if len(roles) == 1:
                must.append(
                    qmodels.FieldCondition(
                        key="vector_role",
                        match=qmodels.MatchValue(value=roles[0]),
                    )
                )
            elif roles:
                must.append(
                    qmodels.FieldCondition(
                        key="vector_role",
                        match=qmodels.MatchAny(any=roles),
                    )
                )

        # Tag payload is a retrieval hint only; PostgreSQL re-verifies canonical tags.
        for tag in dict.fromkeys(str(t) for t in (tags or ()) if str(t).strip()):
            must.append(
                qmodels.FieldCondition(
                    key="tags",
                    match=qmodels.MatchValue(value=tag),
                )
            )

        must_not: list[qmodels.FieldCondition] = []
        if exclude_item_ids:
            excluded = [str(eid) for eid in exclude_item_ids if str(eid).strip()]
            if excluded:
                must_not.append(
                    qmodels.FieldCondition(
                        key="item_id",
                        match=qmodels.MatchAny(any=excluded),
                    )
                )

        if exclude_item_version_id is not None:
            must_not.append(
                qmodels.FieldCondition(
                    key="item_version_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(
                            exclude_item_version_id, "exclude_item_version_id"
                        )
                    ),
                )
            )

        return qmodels.Filter(
            must=must,
            must_not=must_not or None,
        )

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
        build_id: uuid.UUID | str | None = None,
        source_revision_ids: Sequence[uuid.UUID | str] | None = None,
        tags: Sequence[str] | None = None,
    ) -> list[VectorSearchHit]:
        """Search Qdrant with mandatory 2,048-dim guard and hard tenant/status filters."""
        validated_query = self.validate_vector_dimension(query_vector)
        query_filter = self.build_tenant_filter(
            workspace_id=workspace_id,
            user_id=user_id,
            status=status or "INDEXED",
            vector_roles=vector_roles,
            exclude_item_ids=exclude_item_ids,
            build_id=build_id,
            source_revision_ids=source_revision_ids,
            tags=tags,
        )

        response = await _maybe_await(
            self._client.query_points(
                collection_name=self._collection_name,
                query=validated_query,
                query_filter=query_filter,
                limit=max(1, int(limit)),
                with_payload=True,
                score_threshold=score_threshold,
            )
        )

        raw_points = getattr(response, "points", response) or []
        hits: list[VectorSearchHit] = []
        for item in raw_points:
            hits.append(
                VectorSearchHit(
                    point_id=str(getattr(item, "id", "")),
                    score=float(getattr(item, "score", 0.0)),
                    payload=dict(getattr(item, "payload", None) or {}),
                )
            )
        return hits

    async def swap_item_version(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        new_version_id: uuid.UUID | str,
        new_points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]:
        """Upsert new version vectors first, then purge any stale version vectors for the item."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")
        iid = _require_non_empty_id(item_id, "item_id")
        vid = _require_non_empty_id(new_version_id, "new_version_id")

        for point in new_points:
            if (
                str(point.workspace_id) != ws_id
                or str(point.user_id) != uid
                or str(point.item_id) != iid
                or str(point.item_version_id) != vid
            ):
                raise ValueError(
                    "All new_points in swap_item_version must match workspace_id, "
                    "user_id, item_id, and new_version_id."
                )

        upserted_ids = await self.upsert_version_points(points=new_points)

        stale_filter = qmodels.Filter(
            must=[
                qmodels.FieldCondition(
                    key="workspace_id", match=qmodels.MatchValue(value=ws_id)
                ),
                qmodels.FieldCondition(
                    key="user_id", match=qmodels.MatchValue(value=uid)
                ),
                qmodels.FieldCondition(
                    key="item_id", match=qmodels.MatchValue(value=iid)
                ),
            ],
            must_not=[
                qmodels.FieldCondition(
                    key="item_version_id", match=qmodels.MatchValue(value=vid)
                ),
            ],
        )
        await _maybe_await(
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=qmodels.FilterSelector(filter=stale_filter),
                wait=True,
            )
        )
        return upserted_ids

    async def delete_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str | None = None,
    ) -> None:
        """Delete all vectors belonging to an item (or a specific item_version_id)."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")
        iid = _require_non_empty_id(item_id, "item_id")

        must: list[qmodels.FieldCondition] = [
            qmodels.FieldCondition(
                key="workspace_id", match=qmodels.MatchValue(value=ws_id)
            ),
            qmodels.FieldCondition(
                key="user_id", match=qmodels.MatchValue(value=uid)
            ),
            qmodels.FieldCondition(
                key="item_id", match=qmodels.MatchValue(value=iid)
            ),
        ]
        if item_version_id is not None:
            must.append(
                qmodels.FieldCondition(
                    key="item_version_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(item_version_id, "item_version_id")
                    ),
                )
            )

        await _maybe_await(
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=qmodels.FilterSelector(
                    filter=qmodels.Filter(must=must)
                ),
                wait=True,
            )
        )

    async def reconcile_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        active_version_id: uuid.UUID | str | None,
    ) -> int:
        """Remove orphaned/stale vectors for an item given its authoritative PG active version."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")
        iid = _require_non_empty_id(item_id, "item_id")

        must = [
            qmodels.FieldCondition(
                key="workspace_id", match=qmodels.MatchValue(value=ws_id)
            ),
            qmodels.FieldCondition(
                key="user_id", match=qmodels.MatchValue(value=uid)
            ),
            qmodels.FieldCondition(
                key="item_id", match=qmodels.MatchValue(value=iid)
            ),
        ]
        must_not = None
        if active_version_id is not None:
            must_not = [
                qmodels.FieldCondition(
                    key="item_version_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(
                            active_version_id, "active_version_id"
                        )
                    ),
                )
            ]

        stale_filter = qmodels.Filter(must=must, must_not=must_not)
        stale_ids: list[str] = []
        offset: Any = None
        while True:
            records, next_offset = await _maybe_await(
                self._client.scroll(
                    collection_name=self._collection_name,
                    scroll_filter=stale_filter,
                    limit=256,
                    offset=offset,
                    with_payload=False,
                    with_vectors=False,
                )
            )
            for rec in records:
                stale_ids.append(str(rec.id))
            if next_offset is None or not records:
                break
            offset = next_offset

        if not stale_ids:
            return 0

        await _maybe_await(
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=qmodels.PointIdsList(points=stale_ids),
                wait=True,
            )
        )
        return len(stale_ids)

    async def set_item_payload(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        payload: Mapping[str, Any],
    ) -> None:
        """Patch payload keys on one item's points in one build, hard-scoped by tenant."""
        item_filter = self.build_tenant_filter(
            workspace_id=workspace_id,
            user_id=user_id,
            status="",
            item_id=item_id,
            build_id=build_id,
        )
        # Status is intentionally not constrained: tags must follow every point of the build.
        item_filter.must = [
            c for c in item_filter.must if getattr(c, "key", None) != "status"
        ]
        await _maybe_await(
            self._client.set_payload(
                collection_name=self._collection_name,
                payload=dict(payload),
                points=qmodels.FilterSelector(filter=item_filter),
                wait=True,
            )
        )

    async def set_build_points_status(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str,
    ) -> None:
        """Update the payload status of all tenant-scoped points belonging to a build."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")
        bid = _require_non_empty_id(build_id, "build_id")
        st = _require_non_empty_id(status, "status")

        build_filter = qmodels.Filter(
            must=[
                qmodels.FieldCondition(
                    key="workspace_id", match=qmodels.MatchValue(value=ws_id)
                ),
                qmodels.FieldCondition(
                    key="user_id", match=qmodels.MatchValue(value=uid)
                ),
                qmodels.FieldCondition(
                    key="build_id", match=qmodels.MatchValue(value=bid)
                ),
            ]
        )
        await _maybe_await(
            self._client.set_payload(
                collection_name=self._collection_name,
                payload={"status": st},
                points=qmodels.FilterSelector(filter=build_filter),
                wait=True,
            )
        )

    async def count_build_points(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str | None = None,
    ) -> int:
        """Return exact count of tenant-scoped points belonging to a build."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")
        bid = _require_non_empty_id(build_id, "build_id")

        must: list[qmodels.FieldCondition] = [
            qmodels.FieldCondition(
                key="workspace_id", match=qmodels.MatchValue(value=ws_id)
            ),
            qmodels.FieldCondition(
                key="user_id", match=qmodels.MatchValue(value=uid)
            ),
            qmodels.FieldCondition(
                key="build_id", match=qmodels.MatchValue(value=bid)
            ),
        ]
        if status is not None:
            must.append(
                qmodels.FieldCondition(
                    key="status",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(status, "status")
                    ),
                )
            )

        result = await _maybe_await(
            self._client.count(
                collection_name=self._collection_name,
                count_filter=qmodels.Filter(must=must),
                exact=True,
            )
        )
        return int(getattr(result, "count", result) or 0)

    async def retrieve_points_by_ids(
        self,
        *,
        point_ids: Sequence[uuid.UUID | str],
        with_payload: bool = True,
        with_vectors: bool = False,
    ) -> list[VectorSearchHit]:
        """Retrieve Qdrant points directly by their point IDs."""
        if not point_ids:
            return []

        ids = [_require_non_empty_id(pid, "point_ids[]") for pid in point_ids]
        records = await _maybe_await(
            self._client.retrieve(
                collection_name=self._collection_name,
                ids=ids,
                with_payload=with_payload,
                with_vectors=with_vectors,
            )
        )
        hits: list[VectorSearchHit] = []
        for rec in records or []:
            hits.append(
                VectorSearchHit(
                    point_id=str(getattr(rec, "id", "")),
                    score=float(getattr(rec, "score", 0.0) or 0.0),
                    payload=dict(getattr(rec, "payload", None) or {}),
                )
            )
        return hits

    async def delete_build_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str | None = None,
        build_id: uuid.UUID | str | None = None,
        exclude_build_id: uuid.UUID | str | None = None,
        source_revision_id: uuid.UUID | str | None = None,
    ) -> None:
        """Delete tenant-scoped build vectors requiring at least one item/build/revision selector."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")

        if (
            item_id is None
            and build_id is None
            and exclude_build_id is None
            and source_revision_id is None
        ):
            raise ValueError(
                "delete_build_vectors requires at least one of item_id, build_id, "
                "exclude_build_id, or source_revision_id."
            )

        must: list[qmodels.FieldCondition] = [
            qmodels.FieldCondition(
                key="workspace_id", match=qmodels.MatchValue(value=ws_id)
            ),
            qmodels.FieldCondition(
                key="user_id", match=qmodels.MatchValue(value=uid)
            ),
        ]
        if item_id is not None:
            must.append(
                qmodels.FieldCondition(
                    key="item_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(item_id, "item_id")
                    ),
                )
            )
        if build_id is not None:
            must.append(
                qmodels.FieldCondition(
                    key="build_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(build_id, "build_id")
                    ),
                )
            )
        if source_revision_id is not None:
            must.append(
                qmodels.FieldCondition(
                    key="source_revision_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(
                            source_revision_id, "source_revision_id"
                        )
                    ),
                )
            )

        must_not: list[qmodels.FieldCondition] = []
        if exclude_build_id is not None:
            must_not.append(
                qmodels.FieldCondition(
                    key="build_id",
                    match=qmodels.MatchValue(
                        value=_require_non_empty_id(
                            exclude_build_id, "exclude_build_id"
                        )
                    ),
                )
            )

        await _maybe_await(
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=qmodels.FilterSelector(
                    filter=qmodels.Filter(must=must, must_not=must_not or None)
                ),
                wait=True,
            )
        )

    async def verify_build_vector_parity(
        self,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        expected_point_ids: Sequence[uuid.UUID | str],
        *,
        expected_status: str | None = None,
        expected_section_ids: Mapping[str, str] | Sequence[str] | set[str] | None = None,
    ) -> dict[str, Any]:
        """Verify Qdrant count, point presence, tenant/build payload, status, and section linkage."""
        ws_id = _require_non_empty_id(workspace_id, "workspace_id")
        uid = _require_non_empty_id(user_id, "user_id")
        bid = _require_non_empty_id(build_id, "build_id")
        exp_status = (
            _require_non_empty_id(expected_status, "expected_status")
            if expected_status is not None
            else None
        )

        expected_ids = list(
            dict.fromkeys(_require_non_empty_id(pid, "expected_point_ids[]") for pid in expected_point_ids)
        )
        expected_count = len(expected_ids)
        actual_count = await self.count_build_points(
            workspace_id=ws_id,
            user_id=uid,
            build_id=bid,
            status=exp_status,
        )

        retrieved_by_id: dict[str, VectorSearchHit] = {}
        batch_size = 256
        for start in range(0, len(expected_ids), batch_size):
            batch = expected_ids[start : start + batch_size]
            hits = await self.retrieve_points_by_ids(
                point_ids=batch,
                with_payload=True,
                with_vectors=False,
            )
            for hit in hits:
                retrieved_by_id[str(hit.point_id)] = hit

        missing_ids = [pid for pid in expected_ids if pid not in retrieved_by_id]
        payload_mismatches: list[dict[str, Any]] = []
        seen_section_ids: set[str] = set()

        for pid in expected_ids:
            hit = retrieved_by_id.get(pid)
            if hit is None:
                continue
            payload = hit.payload or {}
            issues: list[str] = []
            if str(payload.get("workspace_id") or "") != ws_id:
                issues.append("workspace_id mismatch")
            if str(payload.get("user_id") or "") != uid:
                issues.append("user_id mismatch")
            if str(payload.get("build_id") or "") != bid:
                issues.append("build_id mismatch")
            if exp_status is not None and str(payload.get("status") or "") != exp_status:
                issues.append(
                    f"status mismatch: expected {exp_status}, got {payload.get('status')}"
                )
            sec_val = payload.get("section_id")
            if sec_val is not None and str(sec_val).strip():
                seen_section_ids.add(str(sec_val).strip())

            if isinstance(expected_section_ids, Mapping) and pid in expected_section_ids:
                want_sec = str(expected_section_ids[pid]).strip()
                got_sec = str(sec_val or "").strip()
                if got_sec != want_sec:
                    issues.append(
                        f"section_id mismatch: expected {want_sec}, got {got_sec or None}"
                    )
            elif (
                expected_section_ids is not None
                and not isinstance(expected_section_ids, Mapping)
                and not (sec_val is not None and str(sec_val).strip())
            ):
                issues.append("missing section_id in payload")

            if issues:
                payload_mismatches.append({"point_id": pid, "issues": issues})

        if expected_section_ids is not None and not isinstance(expected_section_ids, Mapping):
            for want_sec in dict.fromkeys(str(s).strip() for s in expected_section_ids if str(s).strip()):
                if want_sec not in seen_section_ids:
                    payload_mismatches.append(
                        {"point_id": None, "issues": [f"expected section_id absent: {want_sec}"]}
                    )

        ok = (
            actual_count == expected_count
            and not missing_ids
            and not payload_mismatches
        )
        return {
            "ok": ok,
            "expected_count": expected_count,
            "actual_count": actual_count,
            "missing_ids": missing_ids,
            "payload_mismatches": payload_mismatches,
        }
