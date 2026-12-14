"""Unit and integration tests for v2 build-aware Qdrant vector store primitives."""

from __future__ import annotations

import math
import os
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from qdrant_client.http import models as qmodels

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from wikime_db import (
    EMBEDDING_DIMENSION,
    PAYLOAD_INDEX_FIELDS,
    BuildAwareVectorIndex,
    QdrantVectorStore,
    VectorIndex,
    VectorPoint,
    VectorSearchHit,
    make_point_id,
    make_v2_build_point_id,
)


def _unit_vector(dim: int = EMBEDDING_DIMENSION, hot_index: int = 0) -> list[float]:
    vec = [0.0] * dim
    vec[hot_index] = 1.0
    return vec


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _matches_condition(payload: dict[str, Any], cond: Any) -> bool:
    key = cond.key
    match = cond.match
    val = payload.get(key)
    if isinstance(match, qmodels.MatchValue):
        return val == match.value
    if isinstance(match, qmodels.MatchAny):
        return val in match.any
    return False


def _matches_filter(payload: dict[str, Any], qfilter: qmodels.Filter | None) -> bool:
    if qfilter is None:
        return True
    for cond in qfilter.must or ():
        if not _matches_condition(payload, cond):
            return False
    for cond in qfilter.must_not or ():
        if _matches_condition(payload, cond):
            return False
    return True


class InMemoryAsyncQdrantClient:
    """In-memory AsyncQdrantClient double supporting Qdrant filters, count, set_payload, and retrieve."""

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, Any]] = {}
        self.points: dict[str, dict[str, dict[str, Any]]] = {}
        self.payload_indexes: dict[str, list[str]] = {}
        self.closed = False

    async def collection_exists(self, collection_name: str) -> bool:
        return collection_name in self.collections

    async def create_collection(
        self,
        *,
        collection_name: str,
        vectors_config: Any,
        hnsw_config: Any = None,
    ) -> bool:
        self.collections[collection_name] = {
            "size": vectors_config.size,
            "distance": vectors_config.distance,
        }
        self.points.setdefault(collection_name, {})
        self.payload_indexes.setdefault(collection_name, [])
        return True

    async def get_collection(self, collection_name: str) -> Any:
        cfg = self.collections[collection_name]
        return SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=SimpleNamespace(
                        size=cfg["size"],
                        distance=cfg["distance"],
                    )
                )
            )
        )

    async def create_payload_index(
        self,
        *,
        collection_name: str,
        field_name: str,
        field_schema: Any,
        wait: bool = True,
    ) -> Any:
        indexes = self.payload_indexes.setdefault(collection_name, [])
        if field_name not in indexes:
            indexes.append(field_name)
        return SimpleNamespace(status="completed")

    async def upsert(
        self,
        *,
        collection_name: str,
        points: list[qmodels.PointStruct],
        wait: bool = True,
    ) -> Any:
        store = self.points.setdefault(collection_name, {})
        for pt in points:
            store[str(pt.id)] = {
                "id": str(pt.id),
                "vector": list(pt.vector),
                "payload": dict(pt.payload or {}),
            }
        return SimpleNamespace(status="completed")

    async def set_payload(
        self,
        *,
        collection_name: str,
        payload: dict[str, Any],
        points: Any,
        wait: bool = True,
    ) -> Any:
        store = self.points.get(collection_name, {})
        if isinstance(points, qmodels.FilterSelector):
            for rec in store.values():
                if _matches_filter(rec["payload"], points.filter):
                    rec["payload"].update(payload)
        elif isinstance(points, qmodels.PointIdsList):
            for pid in points.points:
                rec = store.get(str(pid))
                if rec is not None:
                    rec["payload"].update(payload)
        return SimpleNamespace(status="completed")

    async def count(
        self,
        *,
        collection_name: str,
        count_filter: qmodels.Filter | None = None,
        exact: bool = True,
    ) -> Any:
        store = self.points.get(collection_name, {})
        total = sum(
            1 for rec in store.values() if _matches_filter(rec["payload"], count_filter)
        )
        return SimpleNamespace(count=total)

    async def retrieve(
        self,
        *,
        collection_name: str,
        ids: Sequence[str],
        with_payload: bool = True,
        with_vectors: bool = False,
    ) -> list[Any]:
        store = self.points.get(collection_name, {})
        out: list[Any] = []
        for pid in ids:
            rec = store.get(str(pid))
            if rec is None:
                continue
            out.append(
                SimpleNamespace(
                    id=rec["id"],
                    payload=dict(rec["payload"]) if with_payload else None,
                    vector=list(rec["vector"]) if with_vectors else None,
                )
            )
        return out

    async def query_points(
        self,
        *,
        collection_name: str,
        query: list[float],
        query_filter: qmodels.Filter | None = None,
        limit: int = 10,
        with_payload: bool = True,
        score_threshold: float | None = None,
    ) -> Any:
        store = self.points.get(collection_name, {})
        scored: list[Any] = []
        for rec in store.values():
            if not _matches_filter(rec["payload"], query_filter):
                continue
            score = _cosine_similarity(query, rec["vector"])
            if score_threshold is not None and score < score_threshold:
                continue
            scored.append(
                SimpleNamespace(
                    id=rec["id"],
                    score=score,
                    payload=dict(rec["payload"]) if with_payload else None,
                )
            )
        scored.sort(key=lambda item: item.score, reverse=True)
        return SimpleNamespace(points=scored[:limit])

    async def delete(
        self,
        *,
        collection_name: str,
        points_selector: Any,
        wait: bool = True,
    ) -> Any:
        store = self.points.get(collection_name, {})
        if isinstance(points_selector, qmodels.FilterSelector):
            to_delete = [
                pid
                for pid, rec in store.items()
                if _matches_filter(rec["payload"], points_selector.filter)
            ]
            for pid in to_delete:
                del store[pid]
        elif isinstance(points_selector, qmodels.PointIdsList):
            for pid in points_selector.points:
                store.pop(str(pid), None)
        return SimpleNamespace(status="completed")

    async def scroll(
        self,
        *,
        collection_name: str,
        scroll_filter: qmodels.Filter | None = None,
        limit: int = 10,
        offset: Any = None,
        with_payload: bool = False,
        with_vectors: bool = False,
    ) -> tuple[list[Any], Any]:
        store = self.points.get(collection_name, {})
        matched = [
            SimpleNamespace(
                id=rec["id"],
                payload=dict(rec["payload"]) if with_payload else None,
                vector=list(rec["vector"]) if with_vectors else None,
            )
            for rec in store.values()
            if _matches_filter(rec["payload"], scroll_filter)
        ]
        return matched[:limit], None

    async def close(self) -> None:
        self.closed = True


class _MinimalV1VectorIndex:
    """Minimal v1 VectorIndex double verifying backwards-compatibility of VectorIndex."""

    @property
    def collection_name(self) -> str:
        return "v1"

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIMENSION

    async def ensure_collection(self) -> None:
        return None

    async def upsert_version_points(self, *, points: Sequence[VectorPoint]) -> list[uuid.UUID]:
        return []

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
    ) -> list[VectorSearchHit]:
        return []

    async def swap_item_version(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        new_version_id: uuid.UUID | str,
        new_points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]:
        return []

    async def delete_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str | None = None,
    ) -> None:
        return None

    async def reconcile_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        active_version_id: uuid.UUID | str | None,
    ) -> int:
        return 0


@pytest_asyncio.fixture
async def build_vector_store() -> tuple[QdrantVectorStore, bool]:
    """Provide QdrantVectorStore backed by real Qdrant when QDRANT_URL is set, else in-memory fake."""
    qdrant_url = os.getenv("QDRANT_URL", "").strip()
    collection_name = f"wikime_test_p6_builds_{uuid.uuid4().hex[:12]}"
    if qdrant_url:
        store = QdrantVectorStore(url=qdrant_url, collection_name=collection_name)
        await store.ensure_collection()
        try:
            yield store, True
        finally:
            try:
                await store._client.delete_collection(collection_name=collection_name)
            finally:
                await store.close()
    else:
        fake_client = InMemoryAsyncQdrantClient()
        store = QdrantVectorStore(client=fake_client, collection_name=collection_name)
        await store.ensure_collection()
        try:
            yield store, False
        finally:
            await store.close()


def test_make_v2_build_point_id_determinism_and_isolation() -> None:
    """make_v2_build_point_id is deterministic across retries and isolated across all dimensions."""
    build_a = uuid.UUID("11111111-1111-4111-8111-111111111111")
    build_b = uuid.UUID("22222222-2222-4222-8222-222222222222")
    rev_a = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    rev_b = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")

    pid_retry_1 = make_v2_build_point_id(build_a, "CHUNK", rev_a, 0)
    pid_retry_2 = make_v2_build_point_id(f" {build_a} ", " chunk ", str(rev_a), 0)
    assert pid_retry_1 == pid_retry_2
    assert pid_retry_1.version == 5

    pid_diff_build = make_v2_build_point_id(build_b, "chunk", rev_a, 0)
    pid_diff_role = make_v2_build_point_id(build_a, "summary", rev_a, 0)
    pid_diff_rev = make_v2_build_point_id(build_a, "chunk", rev_b, 0)
    pid_diff_chunk_int = make_v2_build_point_id(build_a, "chunk", rev_a, 1)
    pid_diff_chunk_str = make_v2_build_point_id(build_a, "chunk", rev_a, "block-0")

    all_distinct = {
        pid_retry_1,
        pid_diff_build,
        pid_diff_role,
        pid_diff_rev,
        pid_diff_chunk_int,
        pid_diff_chunk_str,
    }
    assert len(all_distinct) == 6

    with pytest.raises(ValueError):
        make_v2_build_point_id("", "chunk", rev_a, 0)
    with pytest.raises(ValueError):
        make_v2_build_point_id(build_a, "   ", rev_a, 0)
    with pytest.raises(ValueError):
        make_v2_build_point_id(build_a, "chunk", "", 0)
    with pytest.raises(ValueError):
        make_v2_build_point_id(build_a, "chunk", rev_a, -1)
    with pytest.raises(ValueError):
        make_v2_build_point_id(build_a, "chunk", rev_a, "   ")
    with pytest.raises(ValueError):
        make_v2_build_point_id(build_a, "chunk", rev_a, True)


def test_vector_point_resolution_and_protocol_compatibility() -> None:
    """VectorPoint supports v2 build identity additively while preserving v1 VectorIndex compat."""
    v1_double = _MinimalV1VectorIndex()
    assert isinstance(v1_double, VectorIndex)
    assert not isinstance(v1_double, BuildAwareVectorIndex)

    fake_store = QdrantVectorStore(client=InMemoryAsyncQdrantClient())
    assert isinstance(fake_store, VectorIndex)
    assert isinstance(fake_store, BuildAwareVectorIndex)
    assert "build_id" in PAYLOAD_INDEX_FIELDS
    assert "source_revision_id" in PAYLOAD_INDEX_FIELDS

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    build_id = uuid.uuid4()
    rev_id = uuid.uuid4()
    vec = _unit_vector()

    v1_point = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        vector_role="chunk",
        chunk_index=2,
        vector=vec,
    )
    assert v1_point.resolved_point_id() == make_point_id(ver_id, "chunk", 2)
    v1_payload = v1_point.to_payload()
    assert "build_id" not in v1_payload
    assert "source_revision_id" not in v1_payload

    v2_point = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        vector_role="chunk",
        chunk_index=2,
        vector=vec,
        status="BUILDING",
        build_id=build_id,
        source_revision_id=rev_id,
    )
    assert v2_point.resolved_point_id() == make_v2_build_point_id(
        build_id, "chunk", rev_id, 2
    )
    v2_payload = v2_point.to_payload()
    assert v2_payload["build_id"] == str(build_id)
    assert v2_payload["source_revision_id"] == str(rev_id)
    assert v2_payload["status"] == "BUILDING"

    explicit_id = uuid.uuid4()
    explicit_point = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        vector_role="summary",
        vector=vec,
        point_id=explicit_id,
        build_id=build_id,
        source_revision_id=rev_id,
    )
    assert explicit_point.resolved_point_id() == explicit_id


@pytest.mark.asyncio
async def test_finite_and_dimension_guards_before_upsert_and_search() -> None:
    """NaN, +Inf, -Inf, bool, and wrong-dimension vectors are rejected before touching Qdrant."""
    client = InMemoryAsyncQdrantClient()
    store = QdrantVectorStore(client=client, collection_name="guard_test")

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    ver_id = uuid.uuid4()

    bad_vectors: list[tuple[Sequence[float], str]] = [
        ([math.nan] + [0.0] * (EMBEDDING_DIMENSION - 1), "finite"),
        ([math.inf] + [0.0] * (EMBEDDING_DIMENSION - 1), "finite"),
        ([-math.inf] + [0.0] * (EMBEDDING_DIMENSION - 1), "finite"),
        ([True] + [0.0] * (EMBEDDING_DIMENSION - 1), "bool"),  # type: ignore[list-item]
        ([0.1] * 128, "expected 2048, got 128"),
    ]

    for bad_vec, expected_msg in bad_vectors:
        with pytest.raises(ValueError, match=expected_msg):
            await store.upsert_version_points(
                points=[
                    VectorPoint(
                        item_id=item_id,
                        item_version_id=ver_id,
                        workspace_id=ws_id,
                        user_id=uid,
                        vector_role="summary",
                        vector=bad_vec,
                    )
                ]
            )
        with pytest.raises(ValueError, match=expected_msg):
            await store.search(
                query_vector=bad_vec,
                workspace_id=ws_id,
                user_id=uid,
            )

    assert client.points == {}

    with pytest.raises(ValueError, match="at least one"):
        await store.delete_build_vectors(workspace_id=ws_id, user_id=uid)


@pytest.mark.asyncio
async def test_build_lifecycle_isolation_promotion_and_cleanup(
    build_vector_store: tuple[QdrantVectorStore, bool],
) -> None:
    """BUILDING points are hidden from default INDEXED search until promoted, and scoped deletes work."""
    store, _is_real_qdrant = build_vector_store

    ws_id = uuid.uuid4()
    other_ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    build_1 = uuid.uuid4()
    build_2 = uuid.uuid4()
    rev_1 = uuid.uuid4()
    rev_2 = uuid.uuid4()
    rev_other_tenant = uuid.uuid4()

    v_summary = _unit_vector(hot_index=0)
    v_chunk_0 = _unit_vector(hot_index=1)
    v_chunk_1 = _unit_vector(hot_index=2)

    p_b1_r1_sum = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        vector_role="summary",
        vector=v_summary,
        status="BUILDING",
        build_id=build_1,
        source_revision_id=rev_1,
        payload={"tag": "b1-r1-summary"},
    )
    p_b1_r1_c0 = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        vector_role="chunk",
        chunk_index=0,
        vector=v_chunk_0,
        status="BUILDING",
        build_id=build_1,
        source_revision_id=rev_1,
        payload={"tag": "b1-r1-chunk0"},
    )
    p_b1_r2_c0 = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        vector_role="chunk",
        chunk_index=0,
        vector=v_chunk_1,
        status="BUILDING",
        build_id=build_1,
        source_revision_id=rev_2,
        payload={"tag": "b1-r2-chunk0"},
    )
    p_other_tenant = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=other_ws_id,
        user_id=uid,
        vector_role="summary",
        vector=v_summary,
        status="INDEXED",
        build_id=build_1,
        source_revision_id=rev_other_tenant,
        payload={"tag": "other-tenant"},
    )

    b1_ids = await store.upsert_version_points(
        points=[p_b1_r1_sum, p_b1_r1_c0, p_b1_r2_c0]
    )
    await store.upsert_version_points(points=[p_other_tenant])

    assert len(b1_ids) == 3
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_1
    ) == 3
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_1, status="BUILDING"
    ) == 3
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_1, status="INDEXED"
    ) == 0

    # Inactive BUILDING points must NEVER appear in default INDEXED search
    default_hits_before = await store.search(
        query_vector=v_summary,
        workspace_id=ws_id,
        user_id=uid,
        limit=10,
    )
    assert default_hits_before == []

    # Explicit status="BUILDING" + build_id search can inspect staged points
    building_hits = await store.search(
        query_vector=v_summary,
        workspace_id=ws_id,
        user_id=uid,
        limit=10,
        status="BUILDING",
        build_id=build_1,
        source_revision_ids=[rev_1],
    )
    assert {h.payload["tag"] for h in building_hits} == {
        "b1-r1-summary",
        "b1-r1-chunk0",
    }

    # Direct point retrieval verifies persistence before promotion
    retrieved = await store.retrieve_points_by_ids(point_ids=b1_ids, with_payload=True)
    assert {h.point_id for h in retrieved} == {str(pid) for pid in b1_ids}
    assert all(h.payload["status"] == "BUILDING" for h in retrieved)

    # Promote build_1 to INDEXED
    await store.set_build_points_status(
        workspace_id=ws_id,
        user_id=uid,
        build_id=build_1,
        status="INDEXED",
    )
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_1, status="INDEXED"
    ) == 3
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_1, status="BUILDING"
    ) == 0

    # Promoted points appear in default INDEXED search, strictly isolated to tenant
    promoted_hits = await store.search(
        query_vector=v_summary,
        workspace_id=ws_id,
        user_id=uid,
        limit=10,
    )
    assert {h.payload["tag"] for h in promoted_hits} == {
        "b1-r1-summary",
        "b1-r1-chunk0",
        "b1-r2-chunk0",
    }

    # source_revision_ids supports single (MatchValue) and multi (MatchAny)
    rev1_hits = await store.search(
        query_vector=v_chunk_0,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_ids=[rev_1],
    )
    assert {h.payload["tag"] for h in rev1_hits} == {
        "b1-r1-summary",
        "b1-r1-chunk0",
    }
    multi_rev_hits = await store.search(
        query_vector=v_chunk_0,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_ids=[rev_1, rev_2],
    )
    assert {h.payload["tag"] for h in multi_rev_hits} == {
        "b1-r1-summary",
        "b1-r1-chunk0",
        "b1-r2-chunk0",
    }

    # Upsert a second build for rev_1 and prune old build points for rev_1 using exclude_build_id
    p_b2_r1_sum = VectorPoint(
        item_id=item_id,
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        vector_role="summary",
        vector=v_summary,
        status="INDEXED",
        build_id=build_2,
        source_revision_id=rev_1,
        payload={"tag": "b2-r1-summary"},
    )
    await store.upsert_version_points(points=[p_b2_r1_sum])

    await store.delete_build_vectors(
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        exclude_build_id=build_2,
        source_revision_id=rev_1,
    )

    # build_1 points for rev_1 are gone; build_1 point for rev_2 and build_2 point for rev_1 remain
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_1
    ) == 1
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_2
    ) == 1
    remaining_hits = await store.search(
        query_vector=v_summary,
        workspace_id=ws_id,
        user_id=uid,
        limit=10,
    )
    assert {h.payload["tag"] for h in remaining_hits} == {
        "b1-r2-chunk0",
        "b2-r1-summary",
    }

    # Deleting build_2 by build_id removes only build_2 in this tenant
    await store.delete_build_vectors(
        workspace_id=ws_id,
        user_id=uid,
        build_id=build_2,
    )
    assert await store.count_build_points(
        workspace_id=ws_id, user_id=uid, build_id=build_2
    ) == 0
    assert await store.count_build_points(
        workspace_id=other_ws_id, user_id=uid, build_id=build_1
    ) == 1
