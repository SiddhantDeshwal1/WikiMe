"""Comprehensive tests for Phase 6 Stage 6.1 v2 build artifact orchestration (`P06.S1.T1`–`T4`)."""

from __future__ import annotations

import math
import sys
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import ValidationError

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _p in (_SERVICE_ROOT, _TESTS_DIR, _WIKIME_DB_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.chunking.contextualizer import ArtifactSourceSpan, ManifestChunkArtifact
from app.publication import (
    BuildValidationError,
    ChunkIdentifierInput,
    EmbeddedBuildVectors,
    V2BuildArtifactBuilder,
    V2BuildStageResult,
    extract_chunk_identifiers,
    make_v2_point_id,
)
from conftest import cosine_similarity
from wikime_db.contracts import ProcessingManifest, compute_source_sha256
from wikime_db.repositories.evidence import (
    BUILD_STATE_TRANSITIONS,
    InvalidBuildTransitionError,
)
from wikime_db.vector_store import (
    WIKIME_POINT_NAMESPACE,
    QdrantVectorStore,
    VectorPoint,
    VectorSearchHit,
)

TEST_DIM = 8


def _make_manifest(
    *,
    source_revision_id: uuid.UUID,
    source_text: str,
    chunker_version: str = "v2_chunker_400_600_50",
    config_checksum: str = "a" * 64,
    embedding_dimension: int = TEST_DIM,
) -> ProcessingManifest:
    return ProcessingManifest(
        schema_version="1.0.0",
        parser_version="lossless_v1",
        tokenizer_version="tiktoken-0.14.0:cl100k_base",
        chunker_version=chunker_version,
        prompt_versions={"contextualizer": "v1"},
        model_versions={"embedding": "nemotron-3.5-embed-1b"},
        embedding_dimension=embedding_dimension,
        source_revision_id=str(source_revision_id),
        source_sha256=compute_source_sha256(source_text),
        config_checksum=config_checksum,
    )


def _make_chunk(
    *,
    manifest: ProcessingManifest,
    source_revision_id: uuid.UUID,
    chunk_index: int,
    exact_text: str,
    contextual_prefix: str = "Section Overview",
) -> ManifestChunkArtifact:
    retrieval_text = (
        f"{contextual_prefix}\n{exact_text}" if contextual_prefix else exact_text
    )
    return ManifestChunkArtifact(
        chunk_id=f"chunk-{chunk_index}",
        manifest_fingerprint=manifest.manifest_fingerprint,
        source_revision_id=str(source_revision_id),
        chunk_index=chunk_index,
        exact_text=exact_text,
        deterministic_prefix=contextual_prefix,
        contextual_prefix=contextual_prefix,
        retrieval_text=retrieval_text,
        exact_token_count=max(1, len(exact_text.split())),
        retrieval_token_count=max(1, len(retrieval_text.split())),
        heading_path=["Overview"],
        parent_block_id=str(uuid.uuid4()),
        source_spans=[
            ArtifactSourceSpan(
                block_id=f"blk-{chunk_index}",
                block_type="paragraph",
                heading_path=["Overview"],
                start=0,
                end=max(1, len(exact_text)),
            )
        ],
        contextualizer_status="deterministic_only",
    )


class DeterministicEmbeddingModel:
    """Test double recording input_type and batch calls and returning deterministic unit vectors."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self.dimension = dimension
        self.calls: list[dict[str, Any]] = []
        self.next_override: list[list[Any]] | None = None
        self.fail_with: Exception | None = None

    def _vector_for_text(self, text: str) -> list[float]:
        vec = [0.0] * self.dimension
        digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
        for i in range(self.dimension):
            vec[i] = ((digest[i % len(digest)] % 200) + 1) / 200.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        self.calls.append(
            {
                "texts": list(texts),
                "input_type": input_type,
                "model": model,
            }
        )
        if self.fail_with is not None:
            raise self.fail_with
        if self.next_override is not None:
            override = self.next_override
            self.next_override = None
            return override  # type: ignore[return-value]
        return [self._vector_for_text(t) for t in texts]


class InMemoryEvidenceBuildRepo:
    """In-memory EvidenceRepository test double enforcing unique constraints & state transitions."""

    def __init__(self) -> None:
        self.builds: dict[uuid.UUID, dict[str, Any]] = {}
        self.chunks: dict[uuid.UUID, dict[str, Any]] = {}
        self.identifiers: list[dict[str, Any]] = []
        self.activate_calls: list[uuid.UUID] = []
        self.fail_on_insert_identifiers: Exception | None = None
        self.fail_on_insert_chunks_after: int | None = None

    async def find_index_build_by_manifest(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest_fingerprint: str,
        states: Sequence[str],
        conn: Any | None = None,
    ) -> dict[str, Any] | None:
        del conn
        iid = uuid.UUID(str(item_id))
        ver_id = uuid.UUID(str(item_version_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        state_set = set(states)
        matches = [
            b
            for b in self.builds.values()
            if b["item_id"] == iid
            and b["item_version_id"] == ver_id
            and b["workspace_id"] == ws_id
            and b["user_id"] == uid
            and b["manifest_fingerprint"] == manifest_fingerprint
            and b["state"] in state_set
        ]
        matches.sort(key=lambda b: b["created_at"], reverse=True)
        return dict(matches[0]) if matches else None

    async def create_index_build(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest_fingerprint: str,
        manifest_json: Mapping[str, Any] | None = None,
        expected_summary_count: int = 0,
        expected_chunk_count: int = 0,
        expected_identifier_count: int = 0,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        del conn
        bid = uuid.uuid4()
        now = datetime.now(UTC)
        row = {
            "id": bid,
            "item_id": uuid.UUID(str(item_id)),
            "item_version_id": uuid.UUID(str(item_version_id)),
            "workspace_id": uuid.UUID(str(workspace_id)),
            "user_id": uuid.UUID(str(user_id)),
            "manifest_fingerprint": manifest_fingerprint,
            "manifest_json": dict(manifest_json or {}),
            "expected_summary_count": int(expected_summary_count),
            "expected_chunk_count": int(expected_chunk_count),
            "expected_identifier_count": int(expected_identifier_count),
            "state": "PENDING",
            "failure_code": None,
            "failure_message": None,
            "created_at": now,
            "validated_at": None,
            "activated_at": None,
            "failed_at": None,
            "updated_at": now,
        }
        self.builds[bid] = row
        return dict(row)

    async def get_index_build(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: Any | None = None,
    ) -> dict[str, Any] | None:
        del conn
        bid = uuid.UUID(str(build_id))
        row = self.builds.get(bid)
        if row is None:
            return None
        if row["workspace_id"] != uuid.UUID(str(workspace_id)) or row["user_id"] != uuid.UUID(str(user_id)):
            return None
        return dict(row)

    async def transition_build_state(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        to_state: str,
        failure_code: str | None = None,
        failure_message: str | None = None,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        del conn
        bid = uuid.UUID(str(build_id))
        row = self.builds.get(bid)
        if row is None or row["workspace_id"] != uuid.UUID(str(workspace_id)) or row["user_id"] != uuid.UUID(str(user_id)):
            raise LookupError(f"Build {bid} not found")
        allowed = BUILD_STATE_TRANSITIONS.get(row["state"], frozenset())
        if to_state not in allowed:
            raise InvalidBuildTransitionError(
                f"Cannot transition build {bid} from {row['state']} to {to_state}."
            )
        now = datetime.now(UTC)
        row["state"] = to_state
        row["updated_at"] = now
        if to_state == "VALIDATED" and row["validated_at"] is None:
            row["validated_at"] = now
        elif to_state == "FAILED":
            row["failed_at"] = now
            row["failure_code"] = failure_code
            row["failure_message"] = failure_message
        return dict(row)

    async def list_build_chunks(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        bid = uuid.UUID(str(build_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        rows = [
            dict(c)
            for c in self.chunks.values()
            if c["build_id"] == bid and c["workspace_id"] == ws_id and c["user_id"] == uid
        ]
        rows.sort(key=lambda c: c["chunk_index"])
        return rows

    async def insert_build_chunks(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunks: Sequence[Mapping[str, Any]],
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        bid = uuid.UUID(str(build_id))
        build = self.builds[bid]
        if build["state"] not in {"PENDING", "BUILDING"}:
            raise InvalidBuildTransitionError(f"Build {bid} in invalid state {build['state']}")
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))

        existing_keys = {
            (c["build_id"], c["source_revision_id"], c["chunk_index"])
            for c in self.chunks.values()
        }
        inserted: list[dict[str, Any]] = []
        for idx, chunk in enumerate(chunks):
            if self.fail_on_insert_chunks_after is not None and idx >= self.fail_on_insert_chunks_after:
                self.fail_on_insert_chunks_after = None
                raise RuntimeError("Simulated crash during insert_build_chunks")
            rev_id = uuid.UUID(str(chunk["source_revision_id"]))
            c_idx = int(chunk["chunk_index"])
            ukey = (bid, rev_id, c_idx)
            if ukey in existing_keys:
                raise RuntimeError(f"Unique constraint violation on uq_knowledge_chunks_build_source_idx: {ukey}")
            existing_keys.add(ukey)
            cid = uuid.uuid4()
            row = {
                "id": cid,
                "build_id": bid,
                "item_id": build["item_id"],
                "item_version_id": build["item_version_id"],
                "source_revision_id": rev_id,
                "workspace_id": ws_id,
                "user_id": uid,
                "parent_block_id": chunk.get("parent_block_id"),
                "section_heading_path": list(chunk.get("section_heading_path", [])),
                "chunk_index": c_idx,
                "exact_text": chunk["exact_text"],
                "contextual_prefix": chunk.get("contextual_prefix", ""),
                "retrieval_text": chunk["retrieval_text"],
                "exact_token_count": int(chunk.get("exact_token_count", 0)),
                "retrieval_token_count": int(chunk.get("retrieval_token_count", 0)),
                "source_spans": list(chunk.get("source_spans", [])),
                "qdrant_point_id": chunk.get("qdrant_point_id"),
                "created_at": datetime.now(UTC),
            }
            self.chunks[cid] = row
            inserted.append(dict(row))
        return inserted

    async def list_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        bid = uuid.UUID(str(build_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        return [
            dict(entry)
            for entry in self.identifiers
            if entry["build_id"] == bid
            and entry["workspace_id"] == ws_id
            and entry["user_id"] == uid
        ]

    async def insert_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        identifiers: Sequence[Mapping[str, Any]],
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        if self.fail_on_insert_identifiers is not None:
            exc = self.fail_on_insert_identifiers
            self.fail_on_insert_identifiers = None
            raise exc
        bid = uuid.UUID(str(build_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        inserted: list[dict[str, Any]] = []
        for entry in identifiers:
            row = {
                "id": uuid.uuid4(),
                "build_id": bid,
                "chunk_id": uuid.UUID(str(entry["chunk_id"])),
                "source_revision_id": uuid.UUID(str(entry["source_revision_id"])),
                "workspace_id": ws_id,
                "user_id": uid,
                "exact_identifier": str(entry["exact_identifier"]),
                "folded_identifier": str(entry["folded_identifier"]),
                "char_start": int(entry["char_start"]),
                "char_end": int(entry["char_end"]),
                "created_at": datetime.now(UTC),
            }
            self.identifiers.append(row)
            inserted.append(dict(row))
        return inserted

    async def activate_build(self, *, build_id: uuid.UUID | str, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        self.activate_calls.append(uuid.UUID(str(build_id)))
        raise AssertionError("Stage 6.1 builder must NEVER call activate_build!")


class InMemoryQdrantBuildStore:
    """In-memory Qdrant store supporting status/build_id filters, counts, and ID retrieval."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self._dimension = dimension
        self.points: dict[str, dict[str, Any]] = {}
        self.partial_upsert_fail_after: int | None = None
        self.fail_on_count: Exception | None = None
        self.corrupt_sample_search_hit: VectorSearchHit | None = None

    @property
    def collection_name(self) -> str:
        return "wikime_memories_test"

    @property
    def dimension(self) -> int:
        return self._dimension

    async def upsert_version_points(self, *, points: Sequence[VectorPoint]) -> list[uuid.UUID]:
        ids: list[uuid.UUID] = []
        for idx, point in enumerate(points):
            if (
                self.partial_upsert_fail_after is not None
                and idx >= self.partial_upsert_fail_after
            ):
                self.partial_upsert_fail_after = None
                raise RuntimeError("Simulated partial Qdrant upsert failure")
            if len(point.vector) != self._dimension:
                raise ValueError(
                    f"Vector dimension mismatch: expected {self._dimension}, got {len(point.vector)}"
                )
            pid = point.resolved_point_id()
            ids.append(pid)
            self.points[str(pid)] = {
                "id": str(pid),
                "vector": [float(v) for v in point.vector],
                "payload": point.to_payload(),
            }
        return ids

    async def count_build_points(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str = "BUILDING",
    ) -> int:
        if self.fail_on_count is not None:
            raise self.fail_on_count
        ws = str(workspace_id)
        uid = str(user_id)
        bid = str(build_id)
        return sum(
            1
            for rec in self.points.values()
            if rec["payload"].get("workspace_id") == ws
            and rec["payload"].get("user_id") == uid
            and rec["payload"].get("build_id") == bid
            and rec["payload"].get("status") == status
        )

    async def retrieve_points_by_ids(
        self,
        *,
        point_ids: Sequence[uuid.UUID | str],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> list[dict[str, Any]]:
        ws = str(workspace_id)
        uid = str(user_id)
        out: list[dict[str, Any]] = []
        for pid in point_ids:
            rec = self.points.get(str(pid))
            if rec is None:
                continue
            payload = rec["payload"]
            if payload.get("workspace_id") == ws and payload.get("user_id") == uid:
                out.append({"id": rec["id"], "payload": dict(payload)})
        return out

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        build_id: uuid.UUID | str | None = None,
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
    ) -> list[VectorSearchHit]:
        if self.corrupt_sample_search_hit is not None and status == "BUILDING":
            return [self.corrupt_sample_search_hit]
        ws = str(workspace_id)
        uid = str(user_id)
        bid = str(build_id) if build_id is not None else None
        roles = set(vector_roles) if vector_roles else None
        excl = {str(x) for x in (exclude_item_ids or ())}

        hits: list[VectorSearchHit] = []
        for rec in self.points.values():
            p = rec["payload"]
            if p.get("workspace_id") != ws or p.get("user_id") != uid:
                continue
            if p.get("status") != status:
                continue
            if bid is not None and p.get("build_id") != bid:
                continue
            if roles is not None and p.get("vector_role") not in roles:
                continue
            if p.get("item_id") in excl:
                continue
            score = cosine_similarity(query_vector, rec["vector"])
            if score_threshold is not None and score < score_threshold:
                continue
            hits.append(VectorSearchHit(point_id=rec["id"], score=score, payload=dict(p)))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]


def _make_context() -> dict[str, Any]:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    rev_id = uuid.uuid4()
    text_0 = "Service uses ERR_POOL_53300 on endpoint https://api.wikime.dev/v2/items at v1.4.0."
    text_1 = "Retry ERR_POOL_53300 with backoff and inspect UserSessionManager before failover."
    full_text = f"{text_0}\n{text_1}"
    manifest = _make_manifest(source_revision_id=rev_id, source_text=full_text)
    chunks = [
        _make_chunk(
            manifest=manifest,
            source_revision_id=rev_id,
            chunk_index=0,
            exact_text=text_0,
            contextual_prefix="Architecture > Error Codes",
        ),
        _make_chunk(
            manifest=manifest,
            source_revision_id=rev_id,
            chunk_index=1,
            exact_text=text_1,
            contextual_prefix="Operations > Retries",
        ),
    ]
    return {
        "workspace_id": ws_id,
        "user_id": uid,
        "item_id": item_id,
        "item_version_id": ver_id,
        "source_revision_id": rev_id,
        "full_text": full_text,
        "manifest": manifest,
        "chunks": chunks,
        "summary_text": "Summary: ERR_POOL_53300 triggers backoff retries in UserSessionManager.",
    }


def test_make_v2_point_id_is_deterministic_and_scoped() -> None:
    b1, b2 = uuid.uuid4(), uuid.uuid4()
    r1, r2 = uuid.uuid4(), uuid.uuid4()

    pid1 = make_v2_point_id(b1, "chunk", r1, 0)
    pid1_again = make_v2_point_id(str(b1), " CHUNK ", str(r1), 0)
    assert pid1 == pid1_again
    assert pid1 == uuid.uuid5(WIKIME_POINT_NAMESPACE, f"build:{b1}:chunk:{r1}:0")

    # Distinct across build, role, source revision, and chunk identity
    assert pid1 != make_v2_point_id(b2, "chunk", r1, 0)
    assert pid1 != make_v2_point_id(b1, "summary", r1, 0)
    assert pid1 != make_v2_point_id(b1, "chunk", r2, 0)
    assert pid1 != make_v2_point_id(b1, "chunk", r1, 1)

    with pytest.raises(ValueError):
        make_v2_point_id("", "chunk", r1, 0)
    with pytest.raises(ValueError):
        make_v2_point_id(b1, "", r1, 0)
    with pytest.raises(ValueError):
        make_v2_point_id(b1, "chunk", r1, -1)
    with pytest.raises((TypeError, ValueError)):
        make_v2_point_id(b1, "chunk", r1, True)


def test_extract_chunk_identifiers_exact_offsets_and_dedup() -> None:
    ctx = _make_context()
    # Add a chunk with a repeated identifier and overlapping longer/shorter tokens
    repeated_text = "Call v1.4.0 then v1.4.0 and v1.4.0-rc1 via ERR_POOL_53300."
    chunk = _make_chunk(
        manifest=ctx["manifest"],
        source_revision_id=ctx["source_revision_id"],
        chunk_index=2,
        exact_text=repeated_text,
    )
    extracted = extract_chunk_identifiers([chunk])
    assert len(extracted) >= 4
    seen_keys: set[tuple[str, int, int]] = set()
    for entry in extracted:
        assert entry.char_start < entry.char_end
        assert repeated_text[entry.char_start : entry.char_end] == entry.exact_identifier
        assert entry.folded_identifier == entry.exact_identifier.casefold()
        key = (entry.exact_identifier, entry.char_start, entry.char_end)
        assert key not in seen_keys
        seen_keys.add(key)

    exact_set = {entry.exact_identifier for entry in extracted}
    assert "v1.4.0" in exact_set
    assert "v1.4.0-rc1" in exact_set
    assert "ERR_POOL_53300" in exact_set


def test_strict_contract_models_and_builder_validation() -> None:
    with pytest.raises(ValidationError):
        ChunkIdentifierInput(
            chunk_index=0,
            source_revision_id=str(uuid.uuid4()),
            exact_identifier="ERR_500",
            folded_identifier="err_500",
            char_start=5,
            char_end=5,
        )

    with pytest.raises(ValidationError):
        EmbeddedBuildVectors(
            chunk_vectors=[[1.0] * TEST_DIM],
            chunk_point_ids=[],
            expected_dimension=TEST_DIM,
        )

    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()

    with pytest.raises(ValueError):
        V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM, embed_batch_size=0)
    with pytest.raises(ValueError):
        V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM, embed_batch_size=33)


@pytest.mark.asyncio
async def test_retry_same_manifest_idempotent_and_new_manifest_creates_new_build() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    # First run
    result_1 = await builder.run_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    assert isinstance(result_1, V2BuildStageResult)
    assert result_1.state == "VALIDATED"
    assert result_1.inserted_chunk_count == 2
    assert result_1.inserted_identifier_count >= 4
    assert result_1.validated_point_count == 3
    assert result_1.validation_errors == []
    assert len(repo.builds) == 1
    assert repo.activate_calls == []

    # Retry with the exact same manifest -> reuses same build_id & deterministic point IDs
    build_retry, created = await builder.get_or_create_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    assert created is False
    assert build_retry["id"] == result_1.build_id

    calls_before_retry = len(emb.calls)
    result_retry = await builder.run_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    assert result_retry.build_id == result_1.build_id
    assert result_retry.upserted_point_ids == result_1.upserted_point_ids
    assert result_retry.state == "VALIDATED"
    assert len(emb.calls) == calls_before_retry
    assert len(repo.builds) == 1

    # Bump manifest_fingerprint -> new build_id and distinct UUIDv5 point IDs
    manifest_v2 = _make_manifest(
        source_revision_id=ctx["source_revision_id"],
        source_text=ctx["full_text"],
        chunker_version="v2_chunker_400_600_50_rev2",
    )
    chunks_v2 = [
        _make_chunk(
            manifest=manifest_v2,
            source_revision_id=ctx["source_revision_id"],
            chunk_index=c.chunk_index,
            exact_text=c.exact_text,
            contextual_prefix=c.contextual_prefix,
        )
        for c in ctx["chunks"]
    ]
    result_v2 = await builder.run_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=manifest_v2,
        chunks=chunks_v2,
        summary_text=ctx["summary_text"],
    )
    assert result_v2.build_id != result_1.build_id
    assert result_v2.manifest_fingerprint == manifest_v2.manifest_fingerprint
    assert set(result_v2.upserted_point_ids).isdisjoint(set(result_1.upserted_point_ids))
    assert len(repo.builds) == 2


@pytest.mark.asyncio
async def test_contextual_retrieval_text_and_summary_embedded_separately_and_batched() -> None:
    ctx = _make_context()
    rev_id = ctx["source_revision_id"]
    manifest = ctx["manifest"]
    many_chunks = [
        _make_chunk(
            manifest=manifest,
            source_revision_id=rev_id,
            chunk_index=i,
            exact_text=f"Exact body {i} for token ERR_{i:03d}.",
            contextual_prefix=f"Contextual header #{i}",
        )
        for i in range(70)
    ]

    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(
        repo,
        emb,
        qdrant,
        expected_dimension=TEST_DIM,
        embed_batch_size=32,
    )

    build, created = await builder.get_or_create_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=manifest,
        chunks=many_chunks,
        summary_text=ctx["summary_text"],
    )
    assert created is True

    embedded = await builder.embed_build_texts(
        build_id=build["id"],
        chunks=many_chunks,
        summary_text=ctx["summary_text"],
        source_revision_id=rev_id,
    )
    # 70 chunks => batches of [32, 32, 6], plus 1 separate call for summary
    assert len(emb.calls) == 4
    assert [len(c["texts"]) for c in emb.calls] == [32, 32, 6, 1]
    assert all(c["input_type"] == "passage" for c in emb.calls)
    assert emb.calls[0]["texts"][0] == many_chunks[0].retrieval_text
    assert emb.calls[0]["texts"][0] != many_chunks[0].exact_text
    assert emb.calls[-1]["texts"] == [ctx["summary_text"]]
    assert len(embedded.chunk_vectors) == 70
    assert embedded.summary_vector is not None
    assert embedded.summary_point_id is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bad_vectors", "expected_code"),
    [
        ([[0.5] * TEST_DIM], "VECTOR_CARDINALITY_MISMATCH"),  # silent truncation (1 instead of 2)
        ([[0.5] * TEST_DIM] * 3, "VECTOR_CARDINALITY_MISMATCH"),  # extra vectors
        ([[0.5] * (TEST_DIM - 1), [0.5] * TEST_DIM], "VECTOR_DIMENSION_MISMATCH"),
        ([[float("nan")] * TEST_DIM, [0.5] * TEST_DIM], "VECTOR_NON_FINITE"),
        ([[float("inf")] * TEST_DIM, [0.5] * TEST_DIM], "VECTOR_NON_FINITE"),
        ([[float("-inf")] * TEST_DIM, [0.5] * TEST_DIM], "VECTOR_NON_FINITE"),
        ([[True] * TEST_DIM, [0.5] * TEST_DIM], "VECTOR_NON_FINITE"),
    ],
)
async def test_bad_vectors_blocked_before_pg_or_qdrant_writes(
    bad_vectors: list[list[Any]],
    expected_code: str,
) -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    emb.next_override = bad_vectors
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    with pytest.raises(BuildValidationError) as exc_info:
        await builder.run_build(
            item_id=ctx["item_id"],
            item_version_id=ctx["item_version_id"],
            workspace_id=ctx["workspace_id"],
            user_id=ctx["user_id"],
            manifest=ctx["manifest"],
            chunks=ctx["chunks"],
            summary_text=ctx["summary_text"],
        )

    assert exc_info.value.code == expected_code
    assert len(repo.chunks) == 0
    assert len(repo.identifiers) == 0
    assert len(qdrant.points) == 0
    assert len(repo.builds) == 1
    build = next(iter(repo.builds.values()))
    assert build["state"] == "FAILED"
    assert build["failure_code"] == expected_code


@pytest.mark.asyncio
async def test_inactive_building_points_never_leak_into_indexed_queries() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    build, _ = await builder.get_or_create_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    embedded = await builder.embed_build_texts(
        build_id=build["id"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        source_revision_id=ctx["source_revision_id"],
    )
    await builder.stage_build_artifacts(
        build=build,
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        identifiers=None,
        embedded=embedded,
    )

    # Default public query (status="INDEXED") must return zero hits for BUILDING points
    public_hits = await qdrant.search(
        query_vector=embedded.chunk_vectors[0],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        status="INDEXED",
    )
    assert public_hits == []

    # Scoped BUILDING query finds the exact staged point with full metadata
    building_hits = await qdrant.search(
        query_vector=embedded.chunk_vectors[0],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        status="BUILDING",
        build_id=build["id"],
    )
    assert len(building_hits) == 3
    assert building_hits[0].point_id == str(embedded.chunk_point_ids[0])
    assert building_hits[0].payload["status"] == "BUILDING"
    assert building_hits[0].payload["build_id"] == str(build["id"])


@pytest.mark.asyncio
async def test_interrupted_write_after_chunks_and_partial_qdrant_recovers_idempotently() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    # Attempt 1: crash after inserting chunk 0..1 (during insert_chunk_identifiers)
    repo.fail_on_insert_identifiers = RuntimeError("Simulated crash before identifiers")
    with pytest.raises(RuntimeError, match="Simulated crash before identifiers"):
        await builder.run_build(
            item_id=ctx["item_id"],
            item_version_id=ctx["item_version_id"],
            workspace_id=ctx["workspace_id"],
            user_id=ctx["user_id"],
            manifest=ctx["manifest"],
            chunks=ctx["chunks"],
            summary_text=ctx["summary_text"],
        )

    assert len(repo.builds) == 1
    build_after_crash_1 = next(iter(repo.builds.values()))
    assert build_after_crash_1["state"] == "BUILDING"
    assert len(repo.chunks) == 2
    assert len(repo.identifiers) == 0
    assert len(qdrant.points) == 0

    # Attempt 2: identifiers succeed, but Qdrant crashes after partial upsert (1 of 3 points)
    qdrant.partial_upsert_fail_after = 1
    with pytest.raises(RuntimeError, match="Simulated partial Qdrant upsert failure"):
        await builder.run_build(
            item_id=ctx["item_id"],
            item_version_id=ctx["item_version_id"],
            workspace_id=ctx["workspace_id"],
            user_id=ctx["user_id"],
            manifest=ctx["manifest"],
            chunks=ctx["chunks"],
            summary_text=ctx["summary_text"],
        )

    assert len(repo.builds) == 1
    assert build_after_crash_1["state"] == "BUILDING"
    assert len(repo.chunks) == 2
    ident_count_after_attempt_2 = len(repo.identifiers)
    assert ident_count_after_attempt_2 >= 4
    assert len(qdrant.points) == 1

    # Attempt 3: completes cleanly on the exact same build_id without unique constraint errors
    final_result = await builder.run_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    assert final_result.build_id == build_after_crash_1["id"]
    assert final_result.state == "VALIDATED"
    assert final_result.inserted_chunk_count == 2
    assert final_result.inserted_identifier_count == ident_count_after_attempt_2
    assert final_result.validated_point_count == 3
    assert len(qdrant.points) == 3
    assert repo.activate_calls == []


@pytest.mark.asyncio
async def test_validation_fails_on_missing_qdrant_point() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    build, _ = await builder.get_or_create_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    embedded = await builder.embed_build_texts(
        build_id=build["id"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        source_revision_id=ctx["source_revision_id"],
    )
    await builder.stage_build_artifacts(
        build=build,
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        identifiers=None,
        embedded=embedded,
    )

    # Delete summary point before validation
    del qdrant.points[str(embedded.summary_point_id)]

    result = await builder.validate_and_finalize_build(
        build_id=build["id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        embedded=embedded,
    )
    assert result.state == "FAILED"
    assert result.validation_errors
    assert repo.builds[build["id"]]["state"] == "FAILED"
    assert repo.activate_calls == []


@pytest.mark.asyncio
async def test_validation_fails_on_corrupted_qdrant_metadata_and_sample_mismatch() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    build, _ = await builder.get_or_create_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    embedded = await builder.embed_build_texts(
        build_id=build["id"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        source_revision_id=ctx["source_revision_id"],
    )
    await builder.stage_build_artifacts(
        build=build,
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        identifiers=None,
        embedded=embedded,
    )

    # Corrupt payload item_version_id on chunk 1 and force sample search mismatch
    pid_1 = str(embedded.chunk_point_ids[1])
    qdrant.points[pid_1]["payload"]["item_version_id"] = str(uuid.uuid4())
    qdrant.corrupt_sample_search_hit = VectorSearchHit(
        point_id=str(uuid.uuid4()),
        score=0.99,
        payload={"build_id": str(uuid.uuid4()), "status": "BUILDING"},
    )

    result = await builder.validate_and_finalize_build(
        build_id=build["id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        embedded=embedded,
    )
    assert result.state == "FAILED"
    assert any("item_version_id" in err for err in result.validation_errors)
    assert any("Sample Qdrant query" in err for err in result.validation_errors)
    assert repo.builds[build["id"]]["state"] == "FAILED"
    assert repo.activate_calls == []


@pytest.mark.asyncio
async def test_validation_fails_when_qdrant_provider_errors() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    build, _ = await builder.get_or_create_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=None,
    )
    embedded = await builder.embed_build_texts(
        build_id=build["id"],
        chunks=ctx["chunks"],
        summary_text=None,
        source_revision_id=ctx["source_revision_id"],
    )
    await builder.stage_build_artifacts(
        build=build,
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=None,
        identifiers=None,
        embedded=embedded,
    )

    qdrant.fail_on_count = RuntimeError("Qdrant unavailable")
    result = await builder.validate_and_finalize_build(
        build_id=build["id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        embedded=embedded,
    )
    assert result.state == "FAILED"
    assert repo.builds[build["id"]]["state"] == "FAILED"
    assert repo.builds[build["id"]]["failure_code"] == "QDRANT_PROVIDER_ERROR"
    assert repo.activate_calls == []


@pytest.mark.asyncio
async def test_validation_fails_on_pg_chunk_or_identifier_mismatch() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    build, _ = await builder.get_or_create_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    embedded = await builder.embed_build_texts(
        build_id=build["id"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        source_revision_id=ctx["source_revision_id"],
    )
    await builder.stage_build_artifacts(
        build=build,
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
        identifiers=None,
        embedded=embedded,
    )

    # Corrupt PG chunk's qdrant_point_id and drop an identifier
    first_chunk_id = next(iter(repo.chunks))
    repo.chunks[first_chunk_id]["qdrant_point_id"] = uuid.uuid4()
    repo.identifiers.pop()

    result = await builder.validate_and_finalize_build(
        build_id=build["id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        embedded=embedded,
    )
    assert result.state == "FAILED"
    assert any("qdrant_point_id" in err for err in result.validation_errors)
    assert any("knowledge_chunk_identifiers" in err for err in result.validation_errors)
    assert repo.builds[build["id"]]["state"] == "FAILED"
    assert repo.activate_calls == []


@pytest.mark.asyncio
async def test_summary_only_build_validates_with_summary_sample_query() -> None:
    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant = InMemoryQdrantBuildStore()
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)

    result = await builder.run_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=[],
        summary_text=ctx["summary_text"],
    )
    assert result.state == "VALIDATED"
    assert result.inserted_chunk_count == 0
    assert result.inserted_identifier_count == 0
    assert result.validated_point_count == 1
    assert len(result.upserted_point_ids) == 1


@pytest.mark.asyncio
async def test_integration_with_qdrant_vector_store_wrapper() -> None:
    """Verify V2BuildArtifactBuilder works directly with wikime_db.QdrantVectorStore."""
    from types import SimpleNamespace

    class _FakeQdrantClient:
        def __init__(self) -> None:
            self.records: dict[str, dict[str, Any]] = {}

        async def upsert(self, *, collection_name: str, points: Sequence[Any], wait: bool = True) -> None:
            del collection_name, wait
            for pt in points:
                self.records[str(pt.id)] = {
                    "id": str(pt.id),
                    "vector": list(pt.vector),
                    "payload": dict(pt.payload or {}),
                }

        @staticmethod
        def _matches(payload: Mapping[str, Any], flt: Any) -> bool:
            for cond in getattr(flt, "must", None) or []:
                val = payload.get(cond.key)
                if hasattr(cond.match, "value") and val != cond.match.value:
                    return False
                if hasattr(cond.match, "any") and val not in cond.match.any:
                    return False
            for cond in getattr(flt, "must_not", None) or []:
                val = payload.get(cond.key)
                if hasattr(cond.match, "value") and val == cond.match.value:
                    return False
                if hasattr(cond.match, "any") and val in cond.match.any:
                    return False
            return True

        async def count(self, *, collection_name: str, count_filter: Any, exact: bool = True) -> Any:
            del collection_name, exact
            total = sum(
                1 for rec in self.records.values() if self._matches(rec["payload"], count_filter)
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
            del collection_name, with_payload, with_vectors
            return [
                SimpleNamespace(id=rec["id"], score=0.0, payload=dict(rec["payload"]))
                for pid in ids
                if (rec := self.records.get(str(pid))) is not None
            ]

        async def query_points(
            self,
            *,
            collection_name: str,
            query: Sequence[float],
            query_filter: Any,
            limit: int = 10,
            with_payload: bool = True,
            score_threshold: float | None = None,
        ) -> Any:
            del collection_name, with_payload, score_threshold
            scored = []
            for rec in self.records.values():
                if not self._matches(rec["payload"], query_filter):
                    continue
                scored.append(
                    SimpleNamespace(
                        id=rec["id"],
                        score=cosine_similarity(query, rec["vector"]),
                        payload=dict(rec["payload"]),
                    )
                )
            scored.sort(key=lambda r: r.score, reverse=True)
            return SimpleNamespace(points=scored[:limit])

    ctx = _make_context()
    repo = InMemoryEvidenceBuildRepo()
    emb = DeterministicEmbeddingModel()
    qdrant_store = QdrantVectorStore(dimension=TEST_DIM, client=_FakeQdrantClient())
    builder = V2BuildArtifactBuilder(repo, emb, qdrant_store, expected_dimension=TEST_DIM)

    result = await builder.run_build(
        item_id=ctx["item_id"],
        item_version_id=ctx["item_version_id"],
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        manifest=ctx["manifest"],
        chunks=ctx["chunks"],
        summary_text=ctx["summary_text"],
    )
    assert result.state == "VALIDATED"
    assert result.validated_point_count == 3
    assert await qdrant_store.search(
        query_vector=[1.0] + [0.0] * (TEST_DIM - 1),
        workspace_id=ctx["workspace_id"],
        user_id=ctx["user_id"],
        status="INDEXED",
    ) == []


