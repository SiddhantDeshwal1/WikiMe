"""Unit tests for Stage 8.1 (`P08.S1.T1`–`P08.S1.T5`) V2HybridRetriever."""

from __future__ import annotations

import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from wikime_db.contracts import QueryPlan
from wikime_db.vector_store import VectorSearchHit

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.rag.v2_retriever import (
    ROUTE_DENSE_CHUNK,
    ROUTE_EXACT_IDENTIFIER,
    ROUTE_FTS,
    ROUTE_SUMMARY_CHILD_DENSE,
    ROUTE_SUMMARY_CHILD_LEXICAL,
    V2HybridRetriever,
    _is_historical_time_scope,
)

WS_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
OTHER_WS_ID = "99999999-9999-4999-8999-999999999999"
OTHER_USER_ID = "88888888-8888-4888-8888-888888888888"


def _uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, seed))


def _make_pg_chunk(
    *,
    seed: str,
    build_seed: str | None = None,
    rev_seed: str | None = None,
    item_seed: str | None = None,
    version_seed: str | None = None,
    chunk_index: int = 0,
    retrieval_text: str = "Authoritative PG chunk text",
    exact_text: str | None = None,
    contextual_prefix: str = "",
    title: str = "Test Memory",
    workspace_id: str = WS_ID,
    user_id: str = USER_ID,
    build_state: str = "ACTIVE",
    deleted_at: Any = None,
    section_heading_path: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "id": _uid(f"chunk:{seed}"),
        "build_id": _uid(f"build:{build_seed or seed}"),
        "item_id": _uid(f"item:{item_seed or seed}"),
        "item_version_id": _uid(f"ver:{version_seed or seed}"),
        "source_revision_id": _uid(f"rev:{rev_seed or seed}"),
        "workspace_id": workspace_id,
        "user_id": user_id,
        "chunk_index": chunk_index,
        "exact_text": exact_text if exact_text is not None else retrieval_text,
        "contextual_prefix": contextual_prefix,
        "retrieval_text": retrieval_text,
        "exact_token_count": 12,
        "retrieval_token_count": 15,
        "section_heading_path": list(section_heading_path),
        "source_spans": [],
        "item_title": title,
        "build_state": build_state,
        "deleted_at": deleted_at,
    }


def _make_vector_hit(
    *,
    seed: str,
    score: float = 0.9,
    vector_role: str = "chunk",
    chunk_index: int | None = 0,
    build_seed: str | None = None,
    rev_seed: str | None = None,
    item_seed: str | None = None,
    version_seed: str | None = None,
    include_chunk_id: bool = True,
    workspace_id: str = WS_ID,
    user_id: str = USER_ID,
    status: str = "INDEXED",
    extra_payload: dict[str, Any] | None = None,
) -> VectorSearchHit:
    payload: dict[str, Any] = {
        "workspace_id": workspace_id,
        "user_id": user_id,
        "item_id": _uid(f"item:{item_seed or seed}"),
        "item_version_id": _uid(f"ver:{version_seed or seed}"),
        "build_id": _uid(f"build:{build_seed or seed}"),
        "source_revision_id": _uid(f"rev:{rev_seed or seed}"),
        "vector_role": vector_role,
        "status": status,
    }
    if chunk_index is not None:
        payload["chunk_index"] = chunk_index
    if include_chunk_id and vector_role == "chunk":
        payload["chunk_id"] = _uid(f"chunk:{seed}")
    if extra_payload:
        payload.update(extra_payload)
    return VectorSearchHit(
        point_id=_uid(f"point:{seed}:{vector_role}:{chunk_index}"),
        score=score,
        payload=payload,
    )


class FakeEmbeddingModel:
    """In-memory deterministic query embedder recording batch calls."""

    def __init__(self, *, vector_map: dict[str, list[float]] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._vector_map = vector_map or {}

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: str,
        model: str | None = None,
    ) -> list[list[float]]:
        self.calls.append(
            {
                "texts": list(texts),
                "input_type": input_type,
                "model": model,
            }
        )
        out: list[list[float]] = []
        for idx, text in enumerate(texts):
            if text in self._vector_map:
                out.append(self._vector_map[text])
            else:
                out.append([float(idx + 1), 0.5, 0.25])
        return out


class FakeBuildAwareVectorIndex:
    """In-memory BuildAwareVectorIndex test double capturing every search parameter."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.chunk_hits: list[VectorSearchHit] = []
        self.summary_hits: list[VectorSearchHit] = []
        self.child_hits_by_doc: dict[str, list[VectorSearchHit]] = {}
        self.on_chunk_search: Any = None

    @property
    def collection_name(self) -> str:
        return "test_collection"

    @property
    def dimension(self) -> int:
        return 2048

    async def ensure_collection(self) -> None:
        return None

    async def upsert_version_points(self, *, points: Sequence[Any]) -> list[uuid.UUID]:
        return []

    async def swap_item_version(self, **kwargs: Any) -> list[uuid.UUID]:
        return []

    async def delete_item_vectors(self, **kwargs: Any) -> None:
        return None

    async def reconcile_item_vectors(self, **kwargs: Any) -> int:
        return 0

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
    ) -> list[VectorSearchHit]:
        call = {
            "query_vector": list(query_vector),
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "limit": limit,
            "vector_roles": list(vector_roles) if vector_roles is not None else None,
            "status": status,
            "exclude_item_ids": [str(x) for x in exclude_item_ids]
            if exclude_item_ids
            else None,
            "build_id": str(build_id) if build_id is not None else None,
            "source_revision_ids": [str(x) for x in source_revision_ids]
            if source_revision_ids
            else None,
        }
        self.calls.append(call)

        roles = set(vector_roles or [])
        if roles == {"summary"}:
            return list(self.summary_hits)[:limit]

        if build_id is not None or source_revision_ids is not None:
            key = str(build_id or (source_revision_ids[0] if source_revision_ids else ""))
            hits = list(self.child_hits_by_doc.get(key, []))
            return hits[:limit]

        if self.on_chunk_search is not None:
            return list(self.on_chunk_search(call))[:limit]

        excluded = set(call["exclude_item_ids"] or [])
        filtered = [
            h
            for h in self.chunk_hits
            if str((h.payload or {}).get("item_id") or "") not in excluded
        ]
        return filtered[:limit]


class FakeBaseVectorIndex:
    """Minimal base VectorIndex without build_id / source_revision_ids kwargs."""

    def __init__(
        self,
        *,
        chunk_hits: Sequence[VectorSearchHit] = (),
        summary_hits: Sequence[VectorSearchHit] = (),
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._chunk_hits = list(chunk_hits)
        self._summary_hits = list(summary_hits)

    @property
    def collection_name(self) -> str:
        return "base_collection"

    @property
    def dimension(self) -> int:
        return 2048

    async def ensure_collection(self) -> None:
        return None

    async def upsert_version_points(self, *, points: Sequence[Any]) -> list[uuid.UUID]:
        return []

    async def swap_item_version(self, **kwargs: Any) -> list[uuid.UUID]:
        return []

    async def delete_item_vectors(self, **kwargs: Any) -> None:
        return None

    async def reconcile_item_vectors(self, **kwargs: Any) -> int:
        return 0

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
        self.calls.append(
            {
                "limit": limit,
                "vector_roles": list(vector_roles or []),
                "status": status,
            }
        )
        if set(vector_roles or []) == {"summary"}:
            return self._summary_hits[:limit]
        return self._chunk_hits[:limit]


class FakeV2EvidenceStore:
    """In-memory V2EvidenceRetrievalStore recording route calls and verifying active chunks."""

    def __init__(self) -> None:
        self.fts_calls: list[dict[str, Any]] = []
        self.identifier_calls: list[dict[str, Any]] = []
        self.child_calls: list[dict[str, Any]] = []
        self.verify_calls: list[dict[str, Any]] = []
        self.historical_calls: list[dict[str, Any]] = []

        self.fts_rows_by_query: dict[str, list[dict[str, Any]]] = {}
        self.default_fts_rows: list[dict[str, Any]] = []
        self.identifier_rows: list[dict[str, Any]] = []
        self.identifier_matcher: Any = None
        self.child_rows: list[dict[str, Any]] = []
        self.active_chunks: dict[str, dict[str, Any]] = {}
        self.historical_rows: list[dict[str, Any]] = []

    def add_active_chunk(self, row: dict[str, Any]) -> None:
        self.active_chunks[str(row["id"])] = row

    async def search_active_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        self.fts_calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "query_text": query_text,
                "limit": limit,
            }
        )
        rows = self.fts_rows_by_query.get(query_text, self.default_fts_rows)
        return list(rows)[:limit]

    async def search_exact_identifiers(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        terms: Sequence[str],
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        self.identifier_calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "terms": list(terms),
                "limit": limit,
            }
        )
        if self.identifier_matcher is not None:
            return list(self.identifier_matcher(list(terms)))[:limit]
        return list(self.identifier_rows)[:limit]

    async def search_child_chunks_for_versions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        query_text: str = "",
        per_document_limit: int = 8,
        build_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]:
        self.child_calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "item_version_ids": [str(x) for x in item_version_ids],
                "query_text": query_text,
                "per_document_limit": per_document_limit,
                "build_ids": [str(x) for x in build_ids],
            }
        )
        vid_set = {str(x) for x in item_version_ids}
        per_doc_counts: dict[str, int] = {}
        out: list[dict[str, Any]] = []
        for row in self.child_rows:
            vid = str(row["item_version_id"])
            if vid_set and vid not in vid_set:
                continue
            cnt = per_doc_counts.get(vid, 0)
            if cnt >= per_document_limit:
                continue
            per_doc_counts[vid] = cnt + 1
            out.append(row)
        return out

    async def verify_v2_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        chunk_keys: Sequence[tuple[uuid.UUID | str, uuid.UUID | str, int]] = (),
    ) -> list[dict[str, Any]]:
        self.verify_calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "chunk_ids": [str(x) for x in chunk_ids],
                "chunk_keys": [(str(b), str(r), int(i)) for b, r, i in chunk_keys],
            }
        )
        ws = str(workspace_id)
        uid = str(user_id)
        cid_set = {str(x) for x in chunk_ids}
        key_set = {(str(b), str(r), int(i)) for b, r, i in chunk_keys}

        matched: list[dict[str, Any]] = []
        for row in self.active_chunks.values():
            if str(row.get("workspace_id")) != ws or str(row.get("user_id")) != uid:
                continue
            if row.get("deleted_at") is not None or row.get("build_state") != "ACTIVE":
                continue
            row_key = (
                str(row.get("build_id")),
                str(row.get("source_revision_id")),
                int(row.get("chunk_index")),
            )
            if str(row["id"]) in cid_set or row_key in key_set:
                matched.append(row)
        return matched

    async def search_historical_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        terms: Sequence[str] = (),
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        self.historical_calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "query_text": query_text,
                "terms": list(terms),
                "limit": limit,
            }
        )
        return list(self.historical_rows)[:limit]


# ---------------------------------------------------------------------------
# 1. Bounded limits (40 dense, 40 FTS, 20 identifier, 5 summaries, 8 children, RRF k=60)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bounded_limits_and_single_batch_embedding() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    # Populate 8 summaries in Qdrant and 12 child chunks per summary doc to verify defensive caps.
    for i in range(8):
        s_seed = f"doc{i}"
        vindex.summary_hits.append(
            _make_vector_hit(
                seed=s_seed,
                vector_role="summary",
                chunk_index=None,
                score=0.95 - i * 0.01,
            )
        )
        b_id = _uid(f"build:{s_seed}")
        children = []
        for c_idx in range(12):
            c_seed = f"{s_seed}_c{c_idx}"
            row = _make_pg_chunk(
                seed=c_seed,
                build_seed=s_seed,
                rev_seed=s_seed,
                item_seed=s_seed,
                version_seed=s_seed,
                chunk_index=c_idx,
                retrieval_text=f"Doc {i} chunk {c_idx}",
            )
            store.add_active_chunk(row)
            children.append(
                _make_vector_hit(
                    seed=c_seed,
                    build_seed=s_seed,
                    rev_seed=s_seed,
                    item_seed=s_seed,
                    version_seed=s_seed,
                    chunk_index=c_idx,
                    score=0.8 - c_idx * 0.01,
                )
            )
        vindex.child_hits_by_doc[b_id] = children

    # Also add one dense + FTS + identifier chunk at rank 1 for exact RRF k=60 verification.
    top_row = _make_pg_chunk(
        seed="top1",
        chunk_index=0,
        retrieval_text="ERR_404 deployment architecture overview",
    )
    store.add_active_chunk(top_row)
    vindex.chunk_hits.append(_make_vector_hit(seed="top1", chunk_index=0, score=0.99))
    store.default_fts_rows.append({"id": top_row["id"], "item_version_id": top_row["item_version_id"], "chunk_index": 0})
    store.identifier_rows.append({"id": top_row["id"], "item_version_id": top_row["item_version_id"], "chunk_index": 0})

    plan = QueryPlan(
        original_query="ERR_404 deployment architecture?",
        standalone_query="ERR_404 deployment architecture?",
        intent="lookup",
        exact_terms=["ERR_404"],
        time_scope="current",
        subquestions=["q1", "q2", "q3"],
        retrieval_variants=[
            "ERR_404 deployment architecture?",
            "ERR_404 architecture variant 2",
            "ERR_404 architecture variant 3",
            "ERR_404 architecture variant 4",
        ],
    )

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
        # Intentionally pass oversized values to verify hard budget caps.
        dense_limit=99,
        lexical_limit=99,
        identifier_limit=99,
        summary_limit=99,
        child_limit_per_summary=99,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        plan=plan,
    )

    # Single bounded embedding batch for 4 variants.
    assert len(embedder.calls) == 1
    assert embedder.calls[0]["input_type"] == "query"
    assert len(embedder.calls[0]["texts"]) == 4

    # Verify exact route limits passed to vector index and evidence store.
    dense_calls = [
        c for c in vindex.calls
        if c["vector_roles"] == ["chunk"] and c["build_id"] is None
    ]
    summary_calls = [c for c in vindex.calls if c["vector_roles"] == ["summary"]]
    child_dense_calls = [
        c for c in vindex.calls
        if c["vector_roles"] == ["chunk"] and c["build_id"] is not None
    ]

    assert len(dense_calls) == 4
    assert all(c["limit"] == 40 for c in dense_calls)
    assert len(summary_calls) == 4
    assert all(c["limit"] == 5 for c in summary_calls)
    assert len(child_dense_calls) == 4 * 5  # <= 5 summaries per variant
    assert all(c["limit"] == 8 for c in child_dense_calls)

    assert len(store.fts_calls) == 4
    assert all(c["limit"] == 40 for c in store.fts_calls)

    assert len(store.identifier_calls) == 4
    assert all(c["limit"] == 20 for c in store.identifier_calls)

    assert len(store.child_calls) == 4
    assert all(c["per_document_limit"] == 8 for c in store.child_calls)
    assert all(len(c["item_version_ids"]) <= 5 for c in store.child_calls)

    # Check diagnostics routing metadata & RRF k=60 exact score (rank 1 on 3 routes = 3/61).
    assert len(result.diagnostics.summary_routing_doc_ids) == 5
    top_candidate = result.candidates[0]
    assert top_candidate.chunk_id == str(top_row["id"])
    assert top_candidate.route_ranks == {
        ROUTE_DENSE_CHUNK: 1,
        ROUTE_EXACT_IDENTIFIER: 1,
        ROUTE_FTS: 1,
    }
    assert top_candidate.rrf_score == pytest.approx(3.0 / 61.0)


# ---------------------------------------------------------------------------
# 2. Summary-to-child routing without mapping summary to chunk 0
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_summary_to_child_routing_finds_final_section_without_chunk_zero() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    doc_seed = "long_policy_doc"
    doc_build_id = _uid(f"build:{doc_seed}")
    doc_rev_id = _uid(f"rev:{doc_seed}")
    doc_ver_id = _uid(f"ver:{doc_seed}")

    # Chunk 0 exists in PG (intro) and chunk 12 exists in PG (final section with target fact).
    chunk_0 = _make_pg_chunk(
        seed=f"{doc_seed}_0",
        build_seed=doc_seed,
        rev_seed=doc_seed,
        item_seed=doc_seed,
        version_seed=doc_seed,
        chunk_index=0,
        retrieval_text="Introduction table of contents",
    )
    chunk_12 = _make_pg_chunk(
        seed=f"{doc_seed}_12",
        build_seed=doc_seed,
        rev_seed=doc_seed,
        item_seed=doc_seed,
        version_seed=doc_seed,
        chunk_index=12,
        retrieval_text="Final section: retention window is 90 days.",
        section_heading_path=["Retention Appendix"],
    )
    store.add_active_chunk(chunk_0)
    store.add_active_chunk(chunk_12)

    # Summary vector matches strongly (even with malicious payload chunk_index=0 & summary text).
    vindex.summary_hits.append(
        _make_vector_hit(
            seed=doc_seed,
            vector_role="summary",
            chunk_index=0,  # attempt to trick naive chunk_index=0 mapping
            score=0.98,
            extra_payload={"summary": "SUMMARY_TEXT_MUST_NEVER_BE_CHUNK_EVIDENCE"},
        )
    )
    # Child dense search within nominated build returns chunk 12.
    vindex.child_hits_by_doc[doc_build_id] = [
        _make_vector_hit(
            seed=f"{doc_seed}_12",
            build_seed=doc_seed,
            rev_seed=doc_seed,
            item_seed=doc_seed,
            version_seed=doc_seed,
            chunk_index=12,
            score=0.91,
        )
    ]
    # Child lexical search also returns chunk 12.
    store.child_rows.append(
        {
            "id": chunk_12["id"],
            "build_id": doc_build_id,
            "source_revision_id": doc_rev_id,
            "item_id": chunk_12["item_id"],
            "item_version_id": doc_ver_id,
            "chunk_index": 12,
        }
    )

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="What is the retention window?",
        enable_dense=False,
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=True,
    )

    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.chunk_index == 12
    assert cand.chunk_id == str(chunk_12["id"])
    assert cand.retrieval_text == "Final section: retention window is 90 days."
    assert "SUMMARY_TEXT_MUST_NEVER_BE_CHUNK_EVIDENCE" not in cand.retrieval_text
    assert cand.matched_routes == [
        ROUTE_SUMMARY_CHILD_DENSE,
        ROUTE_SUMMARY_CHILD_LEXICAL,
    ]
    assert cand.route_ranks == {
        ROUTE_SUMMARY_CHILD_DENSE: 1,
        ROUTE_SUMMARY_CHILD_LEXICAL: 1,
    }
    # Chunk 0 was NEVER synthesized or returned from the summary vector.
    assert all(c.chunk_index != 0 for c in result.candidates)
    assert result.diagnostics.summary_routing_doc_ids == [doc_ver_id]
    assert result.diagnostics.summary_hits == 1
    assert result.diagnostics.summary_child_dense_hits == 1
    assert result.diagnostics.summary_child_lexical_hits == 1


@pytest.mark.asyncio
async def test_summary_routing_works_with_base_vector_index_protocol() -> None:
    embedder = FakeEmbeddingModel()
    chunk_12 = _make_pg_chunk(
        seed="base_doc_12",
        build_seed="base_doc",
        rev_seed="base_doc",
        item_seed="base_doc",
        version_seed="base_doc",
        chunk_index=12,
        retrieval_text="Chunk 12 via base VectorIndex",
    )
    store = FakeV2EvidenceStore()
    store.add_active_chunk(chunk_12)

    base_index = FakeBaseVectorIndex(
        summary_hits=[
            _make_vector_hit(
                seed="base_doc",
                vector_role="summary",
                chunk_index=None,
                score=0.95,
            )
        ],
        chunk_hits=[
            _make_vector_hit(
                seed="base_doc_12",
                build_seed="base_doc",
                rev_seed="base_doc",
                item_seed="base_doc",
                version_seed="base_doc",
                chunk_index=12,
                score=0.89,
            )
        ],
    )

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=base_index,
        evidence_store=store,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="base doc section",
        enable_dense=False,
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=True,
    )
    assert len(result.candidates) == 1
    assert result.candidates[0].chunk_index == 12


# ---------------------------------------------------------------------------
# 3. Exact vs case-insensitive identifier routing + punctuation + Hinglish
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_identifier_routing_punctuation_case_folding_and_hinglish() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    target_row = _make_pg_chunk(
        seed="ident_doc",
        chunk_index=3,
        retrieval_text="Service v2.1-alpha calls getUser_id and throws ERR_404 when missing.",
    )
    store.add_active_chunk(target_row)

    def _match_identifiers(terms: list[str]) -> list[dict[str, Any]]:
        folded = {t.casefold() for t in terms}
        # Simulate exact_identifier or folded_identifier hit in knowledge_chunk_identifiers.
        if {"err_404", "v2.1-alpha", "getuser_id"} & folded:
            return [
                {
                    "id": target_row["id"],
                    "build_id": target_row["build_id"],
                    "source_revision_id": target_row["source_revision_id"],
                    "item_version_id": target_row["item_version_id"],
                    "chunk_index": 3,
                }
            ]
        return []

    store.identifier_matcher = _match_identifiers

    plan = QueryPlan(
        original_query="v2.1-alpha me getuser_id pe ERR_404 kyu aata hai?",
        standalone_query="Why does ERR_404 happen for getuser_id in v2.1-alpha?",
        intent="debug",
        exact_terms=["ERR_404"],
        retrieval_variants=[
            "v2.1-alpha me getuser_id pe ERR_404 kyu aata hai?",
            "Why does ERR_404 happen for getUser_id in v2.1-alpha?",
        ],
    )

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        plan=plan,
    )

    assert len(store.identifier_calls) == 2
    all_queried_terms = [t for call in store.identifier_calls for t in call["terms"]]
    assert "ERR_404" in all_queried_terms
    assert "v2.1-alpha" in all_queried_terms
    assert "getUser_id" in all_queried_terms
    assert "getuser_id" in all_queried_terms

    assert len(result.candidates) == 1
    assert result.candidates[0].chunk_id == str(target_row["id"])
    assert ROUTE_EXACT_IDENTIFIER in result.candidates[0].matched_routes
    assert len(result.candidates[0].covered_variants) == 2


@pytest.mark.asyncio
async def test_identifier_route_skipped_when_no_exact_terms_extracted() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
    )
    await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="how does onboarding work generally",
    )

    assert store.identifier_calls == []


# ---------------------------------------------------------------------------
# 4. Deterministic RRF fusion, deduplication (zero inflation), subquestion alignment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rrf_deterministic_tie_breaking_dedup_and_subquestions() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    # Create two distinct chunks with identical RRF scores to verify deterministic tie-break.
    row_a = _make_pg_chunk(
        seed="tie_a",
        build_seed="b_111",
        rev_seed="r_111",
        chunk_index=2,
        retrieval_text="ERR_404 retry policy uses exponential backoff.",
    )
    row_b = _make_pg_chunk(
        seed="tie_b",
        build_seed="b_222",
        rev_seed="r_222",
        chunk_index=1,
        retrieval_text="SLA timeout threshold is 30 seconds.",
    )
    store.add_active_chunk(row_a)
    store.add_active_chunk(row_b)

    # Duplicate dense + identifier hits for row_a (must NOT inflate row_a's RRF score!).
    hit_a = _make_vector_hit(
        seed="tie_a",
        build_seed="b_111",
        rev_seed="r_111",
        chunk_index=2,
        score=0.95,
    )
    hit_a_dup_partial = _make_vector_hit(
        seed="tie_a",
        build_seed="b_111",
        rev_seed="r_111",
        chunk_index=2,
        include_chunk_id=False,  # tests canonical (build_id, source_revision_id, chunk_index) merge
        score=0.94,
    )
    hit_b = _make_vector_hit(
        seed="tie_b",
        build_seed="b_222",
        rev_seed="r_222",
        chunk_index=1,
        score=0.90,
    )
    vindex.chunk_hits = [hit_a, hit_a_dup_partial, hit_b]

    # Exact identifier returns row_a TWICE (e.g. two matched identifiers in same chunk).
    store.identifier_rows = [
        {"id": row_a["id"], "chunk_index": 2},
        {"id": row_a["id"], "chunk_index": 2},
    ]
    # FTS returns row_b at rank 1.
    store.default_fts_rows = [
        {"id": row_b["id"], "build_id": row_b["build_id"], "source_revision_id": row_b["source_revision_id"], "chunk_index": 1},
    ]

    plan = QueryPlan(
        original_query="What is the ERR_404 retry policy and SLA timeout?",
        standalone_query="What is the ERR_404 retry policy and SLA timeout?",
        intent="multi_part",
        exact_terms=["ERR_404"],
        subquestions=[
            "What is the ERR_404 retry policy?",
            "What is the SLA timeout threshold?",
        ],
        retrieval_variants=[
            "What is the ERR_404 retry policy and SLA timeout?",
            "ERR_404 retry policy",
        ],
    )

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        plan=plan,
    )

    assert len(result.candidates) == 2
    by_id = {c.chunk_id: c for c in result.candidates}
    cand_a = by_id[str(row_a["id"])]
    cand_b = by_id[str(row_b["id"])]

    # Zero inflation across duplicate hits within a route AND across variants on same route.
    assert cand_a.route_ranks == {
        ROUTE_DENSE_CHUNK: 1,
        ROUTE_EXACT_IDENTIFIER: 1,
    }
    assert cand_a.rrf_score == pytest.approx(2.0 / 61.0)
    assert cand_b.route_ranks == {
        ROUTE_DENSE_CHUNK: 2,
        ROUTE_FTS: 1,
    }
    assert cand_b.rrf_score == pytest.approx(1.0 / 62.0 + 1.0 / 61.0)

    # Subquestion coverage alignment.
    assert cand_a.covered_subquestions == ["What is the ERR_404 retry policy?"]
    assert cand_b.covered_subquestions == ["What is the SLA timeout threshold?"]

    # Now test exact tie-breaker: same RRF score and same best_rank -> ordered by (build_id, source_revision_id, chunk_index).
    vindex2 = FakeBuildAwareVectorIndex()
    store2 = FakeV2EvidenceStore()
    row_1 = _make_pg_chunk(seed="t1", build_seed="b_1", rev_seed="r_1", chunk_index=5, retrieval_text="One")
    row_2 = _make_pg_chunk(seed="t2", build_seed="b_2", rev_seed="r_2", chunk_index=0, retrieval_text="Two")
    store2.add_active_chunk(row_1)
    store2.add_active_chunk(row_2)
    # Give row_1 dense rank 1 and fts rank 2; give row_2 dense rank 2 and fts rank 1 -> identical RRF score & best_rank!
    vindex2.chunk_hits = [
        _make_vector_hit(seed="t1", build_seed="b_1", rev_seed="r_1", chunk_index=5, score=0.9),
        _make_vector_hit(seed="t2", build_seed="b_2", rev_seed="r_2", chunk_index=0, score=0.8),
    ]
    store2.default_fts_rows = [
        {"id": row_2["id"], "build_id": row_2["build_id"], "source_revision_id": row_2["source_revision_id"], "chunk_index": 0},
        {"id": row_1["id"], "build_id": row_1["build_id"], "source_revision_id": row_1["source_revision_id"], "chunk_index": 5},
    ]

    retriever2 = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex2,
        evidence_store=store2,
    )
    res2 = await retriever2.retrieve(workspace_id=WS_ID, user_id=USER_ID, query="tie check")
    expected_order = sorted(
        [row_1, row_2],
        key=lambda r: (str(r["build_id"]), str(r["source_revision_id"]), int(r["chunk_index"])),
    )
    assert [c.chunk_id for c in res2.candidates] == [str(r["id"]) for r in expected_order]


# ---------------------------------------------------------------------------
# 5. Stale / cross-tenant rejection BEFORE exposing text + overfetch recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stale_and_cross_tenant_rejected_never_exposes_qdrant_payload_text() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    active_row = _make_pg_chunk(
        seed="active_1",
        chunk_index=0,
        retrieval_text="AUTHORITATIVE_PG_TEXT",
        exact_text="AUTHORITATIVE_EXACT_TEXT",
    )
    store.add_active_chunk(active_row)

    # Stale build row (not ACTIVE) + cross-tenant row + deleted source row.
    stale_row = _make_pg_chunk(
        seed="stale_1",
        chunk_index=0,
        retrieval_text="STALE_PG_TEXT",
        build_state="FAILED",
    )
    cross_tenant_row = _make_pg_chunk(
        seed="other_tenant",
        chunk_index=0,
        retrieval_text="SECRET_OTHER_TENANT_TEXT",
        workspace_id=OTHER_WS_ID,
        user_id=OTHER_USER_ID,
    )
    deleted_row = _make_pg_chunk(
        seed="deleted_1",
        chunk_index=0,
        retrieval_text="DELETED_SOURCE_TEXT",
        deleted_at=datetime.now(UTC),
    )
    store.add_active_chunk(stale_row)
    store.add_active_chunk(cross_tenant_row)
    store.add_active_chunk(deleted_row)

    # Qdrant returns poisoned payload text even on the active point!
    vindex.chunk_hits = [
        _make_vector_hit(
            seed="stale_1",
            score=0.99,
            extra_payload={"chunk_text": "POISONED_STALE_QDRANT_TEXT"},
        ),
        _make_vector_hit(
            seed="other_tenant",
            score=0.98,
            workspace_id=OTHER_WS_ID,
            user_id=OTHER_USER_ID,
            extra_payload={"chunk_text": "POISONED_CROSS_TENANT_QDRANT_TEXT"},
        ),
        _make_vector_hit(
            seed="deleted_1",
            score=0.97,
            extra_payload={"chunk_text": "POISONED_DELETED_QDRANT_TEXT"},
        ),
        _make_vector_hit(
            seed="active_1",
            score=0.90,
            extra_payload={"chunk_text": "POISONED_ACTIVE_QDRANT_TEXT"},
        ),
    ]

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
        overfetch_on_stale=False,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="authoritative check",
    )

    assert len(store.verify_calls) == 1
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.chunk_id == str(active_row["id"])
    assert cand.retrieval_text == "AUTHORITATIVE_PG_TEXT"
    assert cand.exact_text == "AUTHORITATIVE_EXACT_TEXT"
    assert "POISONED" not in cand.retrieval_text
    assert result.diagnostics.stale_rejected_count == 3


@pytest.mark.asyncio
async def test_overfetch_recovery_when_stale_vectors_crowd_top_slots() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    # Case A: dense_limit=3 (crowded by 3 stale hits from old build of same item), valid chunks at ranks 4-6.
    for idx in range(3):
        vindex.chunk_hits.append(
            _make_vector_hit(
                seed=f"stale_{idx}",
                item_seed="shared_item",
                build_seed="old_build",
                version_seed="old_ver",
                chunk_index=idx,
                score=0.99 - idx * 0.01,
            )
        )
    for idx in range(3):
        valid = _make_pg_chunk(
            seed=f"valid_{idx}",
            item_seed="shared_item",
            build_seed="new_build",
            version_seed="new_ver",
            chunk_index=idx,
            retrieval_text=f"Recovered active chunk {idx}",
        )
        store.add_active_chunk(valid)
        vindex.chunk_hits.append(
            _make_vector_hit(
                seed=f"valid_{idx}",
                item_seed="shared_item",
                build_seed="new_build",
                version_seed="new_ver",
                chunk_index=idx,
                score=0.80 - idx * 0.01,
            )
        )

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
        dense_limit=3,
        min_verified_target=3,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="recover active chunks",
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=False,
    )

    assert result.diagnostics.overfetch_attempted is True
    assert result.diagnostics.overfetch_recovered_count == 3
    assert result.diagnostics.stale_rejected_count == 3
    assert len(result.candidates) == 3
    # Embedding model still only called ONCE (reuses variant vector during overfetch).
    assert len(embedder.calls) == 1
    # Exactly 2 dense chunk calls (initial + 1 bounded overfetch pass).
    dense_calls = [c for c in vindex.calls if c["vector_roles"] == ["chunk"]]
    assert len(dense_calls) == 2
    assert dense_calls[0]["limit"] == 3
    assert 6 <= dense_calls[1]["limit"] <= 40


@pytest.mark.asyncio
async def test_overfetch_recovery_at_full_dense_limit_excludes_stale_items() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    # 40 stale Qdrant hits from stale items crowd top 40 slots; 2 valid hits sit behind them.
    for i in range(40):
        vindex.chunk_hits.append(
            _make_vector_hit(
                seed=f"crowded_stale_{i}",
                chunk_index=0,
                score=0.99 - i * 0.001,
            )
        )
    for i in range(2):
        valid = _make_pg_chunk(
            seed=f"crowded_valid_{i}",
            chunk_index=i,
            retrieval_text=f"Valid chunk {i} beyond stale crowd",
        )
        store.add_active_chunk(valid)
        vindex.chunk_hits.append(
            _make_vector_hit(
                seed=f"crowded_valid_{i}",
                chunk_index=i,
                score=0.50 - i * 0.01,
            )
        )

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
        dense_limit=40,
        min_verified_target=2,
    )
    result = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="crowded top slots",
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=False,
    )

    assert result.diagnostics.overfetch_attempted is True
    assert result.diagnostics.overfetch_recovered_count == 2
    assert len(result.candidates) == 2
    dense_calls = [c for c in vindex.calls if c["vector_roles"] == ["chunk"]]
    assert len(dense_calls) == 2
    assert dense_calls[1]["limit"] == 40
    assert len(dense_calls[1]["exclude_item_ids"]) == 40


# ---------------------------------------------------------------------------
# 6. Historical time_scope gating
# ---------------------------------------------------------------------------


def test_is_historical_time_scope_helper() -> None:
    assert _is_historical_time_scope(None) is False
    assert _is_historical_time_scope("") is False
    assert _is_historical_time_scope("current") is False
    assert _is_historical_time_scope("active") is False
    assert _is_historical_time_scope("latest") is False

    assert _is_historical_time_scope("historical") is True
    assert _is_historical_time_scope("past") is True
    assert _is_historical_time_scope("previous") is True
    assert _is_historical_time_scope("history") is True
    assert _is_historical_time_scope("past_versions") is True
    assert _is_historical_time_scope("2022-2023") is True
    assert _is_historical_time_scope("2023") is True


@pytest.mark.asyncio
async def test_historical_route_only_runs_when_time_scope_is_explicitly_historical() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    active_row = _make_pg_chunk(
        seed="curr_1",
        chunk_index=0,
        retrieval_text="Current DB is PostgreSQL 16.",
    )
    store.add_active_chunk(active_row)
    vindex.chunk_hits = [_make_vector_hit(seed="curr_1", chunk_index=0, score=0.9)]

    t_created = datetime(2023, 1, 10, tzinfo=UTC)
    t_superseded = datetime(2024, 6, 1, tzinfo=UTC)
    store.historical_rows = [
        {
            "id": _uid("assert_hist_1"),
            "source_revision_id": _uid("rev:hist_1"),
            "item_id": _uid("item:curr_1"),
            "item_version_id": _uid("ver:old_1"),
            "workspace_id": WS_ID,
            "user_id": USER_ID,
            "assertion_kind": "fact",
            "assertion_text": "Database previously used MySQL 5.7.",
            "subject": "Database",
            "relation": "used",
            "value": "MySQL 5.7",
            "polarity": "affirmative",
            "explicit_time": "2023",
            "inclusion_status": "SUPERSEDED",
            "created_at": t_created,
            "updated_at": t_superseded,
            "effective_from": t_created,
            "effective_to": t_superseded,
            "superseded_by_assertion_id": _uid("assert_curr_1"),
            "item_title": "Database Architecture",
        }
    ]

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
    )

    # 1. Default "current" scope MUST NOT invoke historical assertions.
    current_plan = QueryPlan(
        original_query="What database do we use?",
        standalone_query="What database do we use?",
        intent="lookup",
        time_scope="current",
        retrieval_variants=["What database do we use?"],
    )
    current_res = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        plan=current_plan,
    )
    assert current_res.diagnostics.historical_route_executed is False
    assert current_res.historical_assertions == []
    assert store.historical_calls == []

    # 2. Explicit historical scope keeps vector routes INDEXED and ALSO fetches historical assertions.
    hist_plan = QueryPlan(
        original_query="What database did we use in 2023?",
        standalone_query="What database did we use in 2023?",
        intent="historical_lookup",
        time_scope="historical (2023)",
        exact_terms=["2023"],
        retrieval_variants=["What database did we use in 2023?"],
    )
    hist_res = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        plan=hist_plan,
    )

    assert hist_res.diagnostics.historical_route_executed is True
    assert len(store.historical_calls) == 1
    assert all(c["status"] == "INDEXED" for c in vindex.calls)
    assert len(hist_res.candidates) == 1
    assert len(hist_res.historical_assertions) == 1
    ha = hist_res.historical_assertions[0]
    assert ha.is_historical is True
    assert ha.assertion_status == "SUPERSEDED"
    assert ha.created_at == t_created
    assert ha.updated_at == t_superseded
    assert ha.effective_from == t_created
    assert ha.effective_to == t_superseded
    assert ha.assertion_text == "Database previously used MySQL 5.7."


# ---------------------------------------------------------------------------
# 7. Ablation toggles
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ablation_toggles_control_routes_deterministically() -> None:
    embedder = FakeEmbeddingModel()
    vindex = FakeBuildAwareVectorIndex()
    store = FakeV2EvidenceStore()

    row = _make_pg_chunk(
        seed="ablation_1",
        chunk_index=0,
        retrieval_text="ERR_404 fallback routing behavior",
    )
    store.add_active_chunk(row)
    vindex.chunk_hits = [_make_vector_hit(seed="ablation_1", chunk_index=0, score=0.9)]
    vindex.summary_hits = [
        _make_vector_hit(seed="ablation_1", vector_role="summary", chunk_index=None, score=0.9)
    ]
    vindex.child_hits_by_doc[str(row["build_id"])] = [
        _make_vector_hit(seed="ablation_1", chunk_index=0, score=0.88)
    ]
    store.default_fts_rows = [{"id": row["id"], "chunk_index": 0}]
    store.identifier_rows = [{"id": row["id"], "chunk_index": 0}]
    store.child_rows = [
        {
            "id": row["id"],
            "build_id": row["build_id"],
            "source_revision_id": row["source_revision_id"],
            "item_version_id": row["item_version_id"],
            "chunk_index": 0,
        }
    ]

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vindex,
        evidence_store=store,
    )

    # Lexical + identifier only (no dense, no summary routing -> zero embedding calls).
    res_lex_only = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="ERR_404 fallback",
        enable_dense=False,
        enable_lexical=True,
        enable_identifier=True,
        enable_summary_routing=False,
    )
    assert embedder.calls == []
    assert vindex.calls == []
    assert len(res_lex_only.candidates) == 1
    assert res_lex_only.candidates[0].matched_routes == [
        ROUTE_EXACT_IDENTIFIER,
        ROUTE_FTS,
    ]
    assert res_lex_only.diagnostics.enabled_routes == {
        ROUTE_DENSE_CHUNK: False,
        ROUTE_FTS: True,
        ROUTE_EXACT_IDENTIFIER: True,
        "summary_routing": False,
    }

    # Dense only.
    res_dense_only = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="ERR_404 fallback",
        enable_dense=True,
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=False,
    )
    assert len(embedder.calls) == 1
    assert len(res_dense_only.candidates) == 1
    assert res_dense_only.candidates[0].matched_routes == [ROUTE_DENSE_CHUNK]

    # All disabled returns empty cleanly.
    res_none = await retriever.retrieve(
        workspace_id=WS_ID,
        user_id=USER_ID,
        query="ERR_404 fallback",
        enable_dense=False,
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=False,
    )
    assert res_none.candidates == []
    assert res_none.diagnostics.fused_candidates_count == 0
