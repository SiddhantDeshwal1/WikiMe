"""Hybrid retriever combining Qdrant dense vectors, PostgreSQL FTS, RRF, reranking, and PG ACL verification."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from wikime_db.vector_store import VectorIndex, VectorSearchHit

from app.chunking.chunker import OfflineTiktokenOrFallback, TokenCounter
from app.nvidia.protocols import EmbeddingModel, RerankModel
from app.nvidia.schemas import NvidiaAuthError, NvidiaRateLimitError

logger = logging.getLogger(__name__)

DEFAULT_VECTOR_LIMIT = 20
DEFAULT_FTS_LIMIT = 20
DEFAULT_RERANK_TOP_N = 20
DEFAULT_MAX_PASSAGES = 8
DEFAULT_MAX_CONTEXT_TOKENS = 8_000
RRF_K = 60


class MemoryRetrievalStore(Protocol):
    """Narrow PostgreSQL repository interface for hybrid FTS, verification, and expansion."""

    async def search_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        ...

    async def verify_indexed_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        item_version_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]:
        ...

    async def fetch_adjacent_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        chunk_indices: Sequence[int],
        window: int = 1,
    ) -> list[dict[str, Any]]:
        ...


@dataclass(slots=True)
class _RrfCandidate:
    item_version_id: str
    chunk_index: int
    chunk_id: str | None = None
    item_id: str | None = None
    is_summary_hit: bool = False
    rrf_score: float = 0.0
    best_rank: int = 10_000


@dataclass(slots=True, frozen=True)
class RetrievedPassage:
    """Authoritative PostgreSQL-verified passage selected for grounded generation."""

    chunk_id: str
    item_id: str
    item_version_id: str
    chunk_index: int
    title: str
    filename: str | None
    page_number: int | None
    section_heading: str | None
    chunk_text: str
    token_count: int
    rerank_score: float
    rrf_score: float
    upload_source_id: str | None = None
    source_url: str | None = None
    is_adjacent: bool = False
    line_start: int | None = None
    line_end: int | None = None

    @property
    def snippet(self) -> str:
        collapsed = " ".join((self.chunk_text or "").split())
        if len(collapsed) <= 280:
            return collapsed
        return collapsed[:277].rstrip() + "..."

    def to_citation_dict(self, label: str) -> dict[str, Any]:
        return {
            "label": label,
            "item_id": self.item_id,
            "version_id": self.item_version_id,
            "chunk_id": self.chunk_id,
            "chunk_index": self.chunk_index,
            "title": self.title,
            "filename": self.filename,
            "page_number": self.page_number,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "snippet": self.snippet,
            "rerank_score": round(self.rerank_score, 4),
            "source_url": self.source_url,
        }


@dataclass(slots=True)
class RetrievalResult:
    """Result of HybridRetriever.retrieve including diagnostic counts."""

    passages: list[RetrievedPassage] = field(default_factory=list)
    dense_hits: int = 0
    fts_hits: int = 0
    fused_candidates: int = 0
    verified_candidates: int = 0
    reranked_survivors: int = 0
    total_tokens: int = 0
    degraded_reason: str | None = None
    fts_fallback_used: bool = False
    stage_diagnostics: dict[str, Any] = field(default_factory=dict)


def _build_source_url(item_id: str, upload_source_id: Any, canonical_url: Any = None) -> str | None:
    if upload_source_id is not None and str(upload_source_id).strip():
        return f"/api/v1/memories/{item_id}/sources/{upload_source_id}"
    if canonical_url is not None and str(canonical_url).strip():
        return str(canonical_url)
    return None


def _passage_from_pg_row(
    row: dict[str, Any],
    *,
    rerank_score: float,
    rrf_score: float,
    tokenizer: TokenCounter,
    fallback_title: str = "",
    is_adjacent: bool = False,
) -> RetrievedPassage:
    item_id = str(row["item_id"])
    chunk_text = str(row.get("chunk_text") or "")
    tok_count = int(row.get("token_count") or 0)
    if tok_count <= 0 and chunk_text:
        tok_count = max(1, tokenizer.count_tokens(chunk_text))

    upload_source_id = (
        str(row["upload_source_id"]) if row.get("upload_source_id") is not None else None
    )
    title = str(row.get("item_title") or row.get("title") or fallback_title or "Untitled Memory")
    return RetrievedPassage(
        chunk_id=str(row["id"]),
        item_id=item_id,
        item_version_id=str(row["item_version_id"]),
        chunk_index=int(row["chunk_index"]),
        title=title,
        filename=row.get("source_filename"),
        page_number=row.get("page_number"),
        section_heading=row.get("section_heading"),
        chunk_text=chunk_text,
        token_count=tok_count,
        rerank_score=float(rerank_score),
        rrf_score=float(rrf_score),
        upload_source_id=upload_source_id,
        source_url=_build_source_url(
            item_id,
            upload_source_id,
            row.get("canonical_url"),
        ),
        is_adjacent=is_adjacent,
        line_start=row.get("line_start"),
        line_end=row.get("line_end"),
    )


async def _safe_prewarm(rerank_model: Any, timeout_seconds: float | None) -> None:
    try:
        coro = rerank_model.prewarm()
        if timeout_seconds is not None and timeout_seconds > 0.0:
            await asyncio.wait_for(coro, timeout=timeout_seconds)
        else:
            await coro
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Reranker prewarm failed (%s).", exc.__class__.__name__)


class HybridRetriever:
    """Parallel Qdrant + PG FTS retrieval with RRF, NVIDIA reranking, and PG ACL verification."""

    def __init__(
        self,
        *,
        embedding_model: EmbeddingModel,
        rerank_model: RerankModel,
        vector_index: VectorIndex,
        memory_store: MemoryRetrievalStore,
        embedding_model_name: str | None = None,
        rerank_model_name: str | None = None,
        relevance_threshold: float = 0.35,
        vector_limit: int = DEFAULT_VECTOR_LIMIT,
        fts_limit: int = DEFAULT_FTS_LIMIT,
        rerank_top_n: int = DEFAULT_RERANK_TOP_N,
        max_passages: int = DEFAULT_MAX_PASSAGES,
        max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
        adjacent_window: int = 1,
        tokenizer: TokenCounter | None = None,
        max_rerank_candidates: int | None = None,
        prewarm_enabled: bool | None = None,
        prewarm_timeout_seconds: float | None = None,
    ) -> None:
        from app.config import settings as _settings

        self._embedding_model = embedding_model
        self._rerank_model = rerank_model
        self._vector_index = vector_index
        self._memory_store = memory_store
        self._embedding_model_name = embedding_model_name
        self._rerank_model_name = rerank_model_name
        self._relevance_threshold = float(relevance_threshold)
        self._vector_limit = max(1, int(vector_limit))
        self._fts_limit = max(1, int(fts_limit))
        resolved_cap = (
            max_rerank_candidates
            if max_rerank_candidates is not None
            else getattr(_settings, "MAX_RERANK_CANDIDATES", 50)
        )
        self._max_rerank_candidates = max(1, int(resolved_cap))
        self._rerank_top_n = min(max(1, int(rerank_top_n)), self._max_rerank_candidates)
        self._max_passages = max(1, int(max_passages))
        self._max_context_tokens = max(1, int(max_context_tokens))
        self._adjacent_window = max(0, int(adjacent_window))
        self._tokenizer: TokenCounter = tokenizer or OfflineTiktokenOrFallback()
        self._prewarm_enabled = (
            bool(prewarm_enabled)
            if prewarm_enabled is not None
            else bool(getattr(_settings, "RERANK_PREWARM_ENABLED", False))
        )
        resolved_prewarm_timeout = (
            prewarm_timeout_seconds
            if prewarm_timeout_seconds is not None
            else getattr(_settings, "RERANK_PREWARM_TIMEOUT_SECONDS", 90.0)
        )
        self._prewarm_timeout_seconds = (
            float(resolved_prewarm_timeout) if resolved_prewarm_timeout is not None else None
        )

    async def _search_dense(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str,
    ) -> list[VectorSearchHit]:
        vectors = await self._embedding_model.embed_texts(
            [query],
            input_type="query",
            model=self._embedding_model_name,
        )
        if not vectors:
            return []
        return await self._vector_index.search(
            query_vector=vectors[0],
            workspace_id=workspace_id,
            user_id=user_id,
            limit=self._vector_limit,
            vector_roles=("chunk",),
            status="INDEXED",
        )

    @staticmethod
    def _fuse_rrf(
        dense_hits: Sequence[VectorSearchHit],
        fts_hits: Sequence[dict[str, Any]],
        *,
        top_n: int,
    ) -> list[_RrfCandidate]:
        candidates: dict[tuple[str, int], _RrfCandidate] = {}

        # Deduplicate Qdrant hits per (item_version_id, chunk_index); summary hits map to chunk 0
        seen_dense: set[tuple[str, int]] = set()
        dense_rank = 0
        for hit in dense_hits:
            payload = hit.payload or {}
            vid = str(payload.get("item_version_id") or "").strip()
            if not vid:
                continue
            role = str(payload.get("vector_role") or "chunk").strip().lower()
            raw_idx = payload.get("chunk_index")
            is_summary = role == "summary" or raw_idx is None
            chunk_idx = 0 if is_summary else int(raw_idx)
            key = (vid, chunk_idx)
            if key in seen_dense:
                continue
            seen_dense.add(key)
            dense_rank += 1

            cand = candidates.get(key)
            if cand is None:
                cand = _RrfCandidate(
                    item_version_id=vid,
                    chunk_index=chunk_idx,
                    chunk_id=str(payload["chunk_id"])
                    if payload.get("chunk_id") is not None
                    else None,
                    item_id=str(payload["item_id"])
                    if payload.get("item_id") is not None
                    else None,
                    is_summary_hit=is_summary,
                )
                candidates[key] = cand
            elif payload.get("chunk_id") and not cand.chunk_id:
                cand.chunk_id = str(payload["chunk_id"])

            cand.rrf_score += 1.0 / (RRF_K + dense_rank)
            cand.best_rank = min(cand.best_rank, dense_rank)

        # Deduplicate PG FTS hits per (item_version_id, chunk_index)
        seen_fts: set[tuple[str, int]] = set()
        fts_rank = 0
        for row in fts_hits:
            vid = str(row.get("item_version_id") or "").strip()
            if not vid or row.get("chunk_index") is None:
                continue
            chunk_idx = int(row["chunk_index"])
            key = (vid, chunk_idx)
            if key in seen_fts:
                continue
            seen_fts.add(key)
            fts_rank += 1

            cand = candidates.get(key)
            if cand is None:
                cand = _RrfCandidate(
                    item_version_id=vid,
                    chunk_index=chunk_idx,
                    chunk_id=str(row["id"]) if row.get("id") is not None else None,
                    item_id=str(row["item_id"]) if row.get("item_id") is not None else None,
                    is_summary_hit=False,
                )
                candidates[key] = cand
            else:
                cand.chunk_id = str(row["id"]) if row.get("id") is not None else cand.chunk_id
                cand.is_summary_hit = False

            cand.rrf_score += 1.0 / (RRF_K + fts_rank)
            cand.best_rank = min(cand.best_rank, fts_rank)

        ordered = sorted(
            candidates.values(),
            key=lambda c: (-c.rrf_score, c.best_rank, c.item_version_id, c.chunk_index),
        )
        return ordered[:top_n]

    async def _build_fts_only_fallback(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        fts_hits: Sequence[dict[str, Any]],
        dense_hit_count: int,
        fused_count: int,
        degraded_reason: str,
    ) -> RetrievalResult:
        """Build a bounded, PG-verified FTS-only result when embedding or reranking fails."""
        if not fts_hits:
            return RetrievalResult(
                passages=[],
                dense_hits=dense_hit_count,
                fts_hits=0,
                fused_candidates=fused_count,
                verified_candidates=0,
                reranked_survivors=0,
                total_tokens=0,
                degraded_reason=degraded_reason,
                fts_fallback_used=True,
            )

        chunk_ids = [
            str(r["id"]) for r in fts_hits if r.get("id") is not None
        ]
        version_ids = list(
            dict.fromkeys(
                str(r["item_version_id"])
                for r in fts_hits
                if r.get("item_version_id") is not None
            )
        )
        verified_rows = await self._memory_store.verify_indexed_chunks(
            workspace_id=workspace_id,
            user_id=user_id,
            chunk_ids=chunk_ids,
            item_version_ids=version_ids,
        )
        verified_by_id = {str(row["id"]): row for row in verified_rows if row.get("id") is not None}

        scored: list[tuple[float, int, dict[str, Any]]] = []
        seen_ids: set[str] = set()
        for row in fts_hits:
            cid = str(row.get("id") or "")
            if not cid or cid in seen_ids or cid not in verified_by_id:
                continue
            seen_ids.add(cid)
            fts_score = float(row.get("fts_score") or 0.0)
            scored.append((fts_score, int(row.get("chunk_index") or 0), verified_by_id[cid]))

        scored.sort(key=lambda item: (-item[0], item[1]))

        selected: list[RetrievedPassage] = []
        used_tokens = 0
        for fts_score, _cidx, vrow in scored:
            if len(selected) >= self._max_passages:
                break
            passage = _passage_from_pg_row(
                vrow,
                rerank_score=0.0,
                rrf_score=fts_score,
                tokenizer=self._tokenizer,
                is_adjacent=False,
            )
            if used_tokens + passage.token_count > self._max_context_tokens:
                if selected:
                    continue
                continue
            selected.append(passage)
            used_tokens += passage.token_count

        return RetrievalResult(
            passages=selected,
            dense_hits=dense_hit_count,
            fts_hits=len(fts_hits),
            fused_candidates=fused_count,
            verified_candidates=len(scored),
            reranked_survivors=0,
            total_tokens=used_tokens,
            degraded_reason=degraded_reason,
            fts_fallback_used=True,
        )

    async def retrieve(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str,
    ) -> RetrievalResult:
        """Run hybrid retrieval, RRF, PG verification, reranking, and bounded expansion."""
        cleaned = (query or "").strip()
        if not cleaned:
            return RetrievalResult()

        # Fire non-blocking reranker prewarm concurrently with embed_texts/dense/FTS search.
        prewarm_task: asyncio.Task[None] | None = None
        if self._prewarm_enabled and callable(getattr(self._rerank_model, "prewarm", None)):
            prewarm_task = asyncio.create_task(
                _safe_prewarm(self._rerank_model, self._prewarm_timeout_seconds)
            )

        try:
            # 1. Parallel Qdrant dense + PostgreSQL weighted FTS (embedding outage must not drop FTS)
            dense_outcome, fts_outcome = await asyncio.gather(
                self._search_dense(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    query=cleaned,
                ),
                self._memory_store.search_chunks_fts(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    query_text=cleaned,
                    limit=self._fts_limit,
                ),
                return_exceptions=True,
            )
            if isinstance(dense_outcome, asyncio.CancelledError):
                raise dense_outcome
            if isinstance(fts_outcome, BaseException):
                raise fts_outcome
            fts_hits: list[dict[str, Any]] = fts_outcome
            if isinstance(dense_outcome, BaseException):
                if isinstance(dense_outcome, (NvidiaAuthError, NvidiaRateLimitError)) and not fts_hits:
                    raise dense_outcome
                logger.warning(
                    "Dense retrieval unavailable (%s); falling back to verified PG FTS only.",
                    type(dense_outcome).__name__,
                )
                return await self._build_fts_only_fallback(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    fts_hits=fts_hits,
                    dense_hit_count=0,
                    fused_count=0,
                    degraded_reason="embedding_unavailable",
                )
            dense_hits: list[VectorSearchHit] = dense_outcome
            source_diagnostics = {
                "dense_candidates": [
                    {
                        "point_id": hit.point_id,
                        "chunk_id": str((hit.payload or {}).get("chunk_id") or ""),
                        "score": round(float(hit.score), 6),
                    }
                    for hit in dense_hits
                ],
                "fts_candidates": [
                    {"chunk_id": str(row["id"]), "score": round(float(row["fts_score"]), 6)}
                    for row in fts_hits
                ],
            }

            # 2. Deduplicate & fuse via RRF (top <= max_rerank_candidates)
            fused = self._fuse_rrf(
                dense_hits,
                fts_hits,
                top_n=min(self._rerank_top_n, self._max_rerank_candidates),
            )
            source_diagnostics["fused_candidate_trace"] = [
                {
                    "chunk_id": cand.chunk_id,
                    "version_id": cand.item_version_id,
                    "chunk_index": cand.chunk_index,
                    "score": round(cand.rrf_score, 6),
                }
                for cand in fused
            ]
            if not fused:
                return RetrievalResult(
                    dense_hits=len(dense_hits),
                    fts_hits=len(fts_hits),
                    fused_candidates=0,
                    stage_diagnostics=source_diagnostics,
                )

            # 3. Authoritative PostgreSQL verification (ownership, workspace, current_version_id, INDEXED)
            chunk_ids: list[str] = []
            version_ids_for_lookup: list[str] = []
            seen_chunk_ids: set[str] = set()
            seen_version_ids: set[str] = set()
            for cand in fused:
                if cand.chunk_id and cand.chunk_id not in seen_chunk_ids:
                    seen_chunk_ids.add(cand.chunk_id)
                    chunk_ids.append(cand.chunk_id)
                if cand.item_version_id not in seen_version_ids:
                    seen_version_ids.add(cand.item_version_id)
                    version_ids_for_lookup.append(cand.item_version_id)

            verified_rows = await self._memory_store.verify_indexed_chunks(
                workspace_id=workspace_id,
                user_id=user_id,
                chunk_ids=chunk_ids,
                item_version_ids=version_ids_for_lookup,
            )
            if not verified_rows:
                return RetrievalResult(
                    dense_hits=len(dense_hits),
                    fts_hits=len(fts_hits),
                    fused_candidates=len(fused),
                    verified_candidates=0,
                    stage_diagnostics=source_diagnostics,
                )

            by_chunk_id: dict[str, dict[str, Any]] = {}
            by_version_chunk: dict[tuple[str, int], dict[str, Any]] = {}
            first_by_version: dict[str, dict[str, Any]] = {}
            for row in verified_rows:
                cid = str(row["id"])
                vid = str(row["item_version_id"])
                cidx = int(row["chunk_index"])
                by_chunk_id[cid] = row
                by_version_chunk[(vid, cidx)] = row
                if vid not in first_by_version or cidx < int(first_by_version[vid]["chunk_index"]):
                    first_by_version[vid] = row

            verified_candidates: list[tuple[_RrfCandidate, dict[str, Any]]] = []
            dedup_verified_keys: set[tuple[str, int]] = set()
            for cand in fused:
                matched_row = None
                if cand.chunk_id and cand.chunk_id in by_chunk_id:
                    matched_row = by_chunk_id[cand.chunk_id]
                elif (cand.item_version_id, cand.chunk_index) in by_version_chunk:
                    matched_row = by_version_chunk[(cand.item_version_id, cand.chunk_index)]
                elif cand.is_summary_hit and cand.item_version_id in first_by_version:
                    matched_row = first_by_version[cand.item_version_id]

                if matched_row is None:
                    continue

                resolved_key = (
                    str(matched_row["item_version_id"]),
                    int(matched_row["chunk_index"]),
                )
                if resolved_key in dedup_verified_keys:
                    continue
                dedup_verified_keys.add(resolved_key)
                verified_candidates.append((cand, matched_row))

            verified_candidates = verified_candidates[: self._max_rerank_candidates]
            if not verified_candidates:
                return RetrievalResult(
                    dense_hits=len(dense_hits),
                    fts_hits=len(fts_hits),
                    fused_candidates=len(fused),
                    verified_candidates=0,
                    stage_diagnostics=source_diagnostics,
                )

            candidate_ids = [str(row["id"]) for _, row in verified_candidates]

            # 4. Rerank verified passages via RERANK_MODEL with title/section header context
            # (fall back to PG FTS-only on outage)
            rerank_texts: list[str] = []
            for _, row in verified_candidates:
                header_parts = [
                    str(part).strip()
                    for part in (row.get("item_title") or row.get("title"), row.get("section_heading"))
                    if part and str(part).strip()
                ]
                body = str(row.get("chunk_text") or "")
                if header_parts and body:
                    rerank_texts.append(f"[{' | '.join(header_parts)}]\n{body[:1400]}")
                else:
                    rerank_texts.append((body or " | ".join(header_parts))[:1400])
            try:
                rerank_results = await self._rerank_model.rerank_passages(
                    cleaned,
                    rerank_texts,
                    model=self._rerank_model_name,
                    top_n=len(rerank_texts),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Reranker unavailable (%s); falling back to verified PG FTS only.",
                    type(exc).__name__,
                )
                return await self._build_fts_only_fallback(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    fts_hits=fts_hits,
                    dense_hit_count=len(dense_hits),
                    fused_count=len(fused),
                    degraded_reason="rerank_unavailable",
                )
        finally:
            if prewarm_task is not None:
                if not prewarm_task.done():
                    prewarm_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await prewarm_task

        # 5. Filter by RERANK_RELEVANCE_THRESHOLD
        rerank_scores = [
            {"chunk_id": candidate_ids[res.index], "score": round(float(res.score), 6)}
            for res in rerank_results
            if 0 <= res.index < len(candidate_ids)
        ]
        surviving: list[RetrievedPassage] = []
        for res in rerank_results:
            if res.index < 0 or res.index >= len(verified_candidates):
                continue
            if res.score < self._relevance_threshold:
                continue
            cand, row = verified_candidates[res.index]
            surviving.append(
                _passage_from_pg_row(
                    row,
                    rerank_score=res.score,
                    rrf_score=cand.rrf_score,
                    tokenizer=self._tokenizer,
                    is_adjacent=False,
                )
            )

        surviving.sort(key=lambda p: (-p.rerank_score, -p.rrf_score, p.chunk_index))
        if not surviving:
            return RetrievalResult(
                dense_hits=len(dense_hits),
                fts_hits=len(fts_hits),
                fused_candidates=len(fused),
                verified_candidates=len(verified_candidates),
                reranked_survivors=0,
                stage_diagnostics={
                    **source_diagnostics,
                    "verified_chunk_ids": candidate_ids,
                    "rerank_scores": rerank_scores,
                    "selected_chunk_ids": [],
                    "relevance_threshold": self._relevance_threshold,
                },
            )

        # 6. Select primary anchors within <= max_passages & <= max_context_tokens
        selected_map: dict[tuple[str, int], RetrievedPassage] = {}
        anchor_rank: dict[str, int] = {}
        anchors: list[RetrievedPassage] = []
        used_tokens = 0

        for idx, passage in enumerate(surviving):
            if len(selected_map) >= self._max_passages:
                break
            key = (passage.item_version_id, passage.chunk_index)
            if key in selected_map:
                continue
            if used_tokens + passage.token_count > self._max_context_tokens:
                if selected_map:
                    continue
                # Never drop the single highest-scoring passage solely because it exceeds budget;
                # bound it to max_context_tokens instead.
                truncated_parts = self._tokenizer.split_text_by_tokens(
                    passage.chunk_text, self._max_context_tokens
                )
                if not truncated_parts:
                    continue
                bounded_text = truncated_parts[0]
                passage = RetrievedPassage(
                    chunk_id=passage.chunk_id,
                    item_id=passage.item_id,
                    item_version_id=passage.item_version_id,
                    chunk_index=passage.chunk_index,
                    title=passage.title,
                    filename=passage.filename,
                    page_number=passage.page_number,
                    section_heading=passage.section_heading,
                    chunk_text=bounded_text,
                    token_count=max(1, self._tokenizer.count_tokens(bounded_text)),
                    rerank_score=passage.rerank_score,
                    rrf_score=passage.rrf_score,
                    upload_source_id=passage.upload_source_id,
                    source_url=passage.source_url,
                    is_adjacent=passage.is_adjacent,
                    line_start=passage.line_start,
                    line_end=passage.line_end,
                )
            selected_map[key] = passage
            anchors.append(passage)
            used_tokens += passage.token_count
            if passage.item_version_id not in anchor_rank:
                anchor_rank[passage.item_version_id] = idx

        # 7. Expand adjacent chunks (+-window) within remaining passage & token budget
        if self._adjacent_window > 0 and anchors:
            for anchor in anchors:
                if len(selected_map) >= self._max_passages or used_tokens >= self._max_context_tokens:
                    break
                adjacent_rows = await self._memory_store.fetch_adjacent_chunks(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_version_id=anchor.item_version_id,
                    chunk_indices=[anchor.chunk_index],
                    window=self._adjacent_window,
                )
                for adj_row in adjacent_rows:
                    if len(selected_map) >= self._max_passages:
                        break
                    adj_key = (
                        str(adj_row["item_version_id"]),
                        int(adj_row["chunk_index"]),
                    )
                    if adj_key in selected_map:
                        continue
                    adj_passage = _passage_from_pg_row(
                        adj_row,
                        rerank_score=anchor.rerank_score,
                        rrf_score=anchor.rrf_score,
                        tokenizer=self._tokenizer,
                        fallback_title=anchor.title,
                        is_adjacent=True,
                    )
                    if used_tokens + adj_passage.token_count > self._max_context_tokens:
                        continue
                    selected_map[adj_key] = adj_passage
                    used_tokens += adj_passage.token_count

        # Order coherently by anchor priority, grouping adjacent chunks in chunk_index order
        final_passages = sorted(
            selected_map.values(),
            key=lambda p: (anchor_rank.get(p.item_version_id, 10_000), p.chunk_index),
        )

        return RetrievalResult(
            passages=final_passages,
            dense_hits=len(dense_hits),
            fts_hits=len(fts_hits),
            fused_candidates=len(fused),
            verified_candidates=len(verified_candidates),
            reranked_survivors=len(surviving),
            total_tokens=used_tokens,
            stage_diagnostics={
                **source_diagnostics,
                "verified_chunk_ids": candidate_ids,
                "rerank_scores": rerank_scores,
                "selected_chunk_ids": [p.chunk_id for p in final_passages],
                "relevance_threshold": self._relevance_threshold,
            },
        )
