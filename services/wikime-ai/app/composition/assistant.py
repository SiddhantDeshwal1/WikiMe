"""Task-isolated assistant contextvars and KnowledgeAssistantPipeline composition."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hmac
import inspect
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from wikime_db import QdrantVectorStore, close_pool, create_pool
from wikime_db.repositories import (
    GenerationRouteSnapshot,
    KnowledgeEvidenceRepository,
    KnowledgeGenerationsRepository,
    KnowledgeSectionsRepository,
    KnowledgeUnitsRepository,
    MemoryRepository,
)

from app.config import Settings, embedding_fingerprint_from_settings, get_settings
from app.conflicts import ConflictEvaluator, MergeDraftResult
from app.nvidia.schemas import (
    AudioTranscriptionResult,
    NvidiaAuthError,
    NvidiaProviderError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
)
from app.providers import build_model_provider
from app.rag import (
    ChatDispatcher,
    EvidenceSufficiencyAssessor,
    HybridRetriever,
    PgV2PreReleaseRecheckStore,
    QueryCondenser,
    QueryPlanner,
    RagPipeline,
    V2AnswerComposer,
    V2AnswerVerificationGate,
    V2EvidencePackBuilder,
    V2HybridRetriever,
    V2RagPipeline,
    V2Reranker,
    load_calibrated_rerank_threshold,
    normalize_effort,
    normalize_model_profile,
)
from app.rag.answerability_assessor import assess_answerability
from app.rag.assistant_pipeline import (
    AssistantRequest,
    KnowledgeAssistantPipeline,
)
from app.rag.evidence_assembler import CorrectiveRoundBudget, EvidenceAssembler
from app.rag.grounded_answerer import GroundedAnswerer
from app.rag.model_routing import (
    invoke_stream_chat_with_routing,
    resolve_answer_model_params,
)
from app.rag.question_planner import ConditionalQueryPlanner
from app.rag.source_retriever import (
    AuthoritativeSection,
    CandidateHit,
    EmbeddingCompatibilityError,
    SourceRetriever,
)
from app.rag.verification_gate import VerificationGate

logger = logging.getLogger("app.main")

# Task-isolated tenant user_id, generation route, and model routing propagated across async callbacks.
_ACTIVE_ASSISTANT_USER_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "wikime_active_assistant_user_id",
    default=None,
)
_ACTIVE_ASSISTANT_ROUTE: contextvars.ContextVar[GenerationRouteSnapshot | None] = (
    contextvars.ContextVar(
        "wikime_active_assistant_route",
        default=None,
    )
)
_ACTIVE_ASSISTANT_MODEL_CTX: contextvars.ContextVar[dict[str, Any] | None] = (
    contextvars.ContextVar(
        "wikime_active_assistant_model_ctx",
        default=None,
    )
)

def _decode_json_int_list(raw: Any) -> tuple[int, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return ()
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[int] = []
    for item in raw:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return tuple(out)


def _format_heading_path(heading_path: Any) -> str:
    if isinstance(heading_path, (list, tuple)):
        return " > ".join(str(part) for part in heading_path if part)
    return str(heading_path or "")


class _TenantScopedAssistantPipeline(KnowledgeAssistantPipeline):
    """Binds request.user_id, generation route, and model routing via ContextVars."""

    def __init__(
        self,
        *args: Any,
        cfg: Settings | None = None,
        pg_pool: Any | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._cfg = cfg
        self._pg_pool = pg_pool

    async def stream(self, request: AssistantRequest) -> AsyncIterator[Any]:
        user_token = _ACTIVE_ASSISTANT_USER_ID.set((request.user_id or "").strip() or None)
        model_token: contextvars.Token[dict[str, Any] | None] | None = None
        route_token: contextvars.Token[GenerationRouteSnapshot | None] | None = None
        try:
            if self._cfg is not None:
                effective_model, chat_kwargs = resolve_answer_model_params(
                    request.model_profile,
                    request.effort,
                    request.think_mode,
                    everyday_model=self._cfg.EVERYDAY_MODEL,
                    reasoning_model=self._cfg.REASONING_MODEL,
                )
                model_token = _ACTIVE_ASSISTANT_MODEL_CTX.set(
                    {
                        "model_profile": request.model_profile,
                        "effort": request.effort,
                        "think_mode": request.think_mode,
                        "effective_answer_model": effective_model,
                        "chat_kwargs": chat_kwargs,
                    }
                )
            else:
                model_token = _ACTIVE_ASSISTANT_MODEL_CTX.set(None)

            route_snapshot: GenerationRouteSnapshot | None = None
            if self._pg_pool is not None and request.workspace_id:
                generations_repo = KnowledgeGenerationsRepository(self._pg_pool)
                try:
                    route_snapshot = await generations_repo.get_workspace_route_snapshot(
                        request.workspace_id
                    )
                except Exception as exc:
                    if (
                        getattr(exc, "sqlstate", None) == "42P01"
                        or type(exc).__name__ == "UndefinedTableError"
                    ):
                        logger.debug(
                            "workspace_generation_routes unavailable; using legacy active route (%s)",
                            type(exc).__name__,
                        )
                        route_snapshot = None
                    else:
                        raise
            route_token = _ACTIVE_ASSISTANT_ROUTE.set(route_snapshot)

            async for event in super().stream(request):
                yield event
        finally:
            if route_token is not None:
                _ACTIVE_ASSISTANT_ROUTE.reset(route_token)
            if model_token is not None:
                _ACTIVE_ASSISTANT_MODEL_CTX.reset(model_token)
            _ACTIVE_ASSISTANT_USER_ID.reset(user_token)


def build_assistant_pipeline(
    *,
    cfg: Settings,
    pg_pool: Any,
    vector_store: Any,
    model_provider: Any,
) -> KnowledgeAssistantPipeline:
    """Wire the live V1_053 KnowledgeAssistantPipeline over PG16, Qdrant, and model adapters."""
    if pg_pool is None:
        raise ValueError("build_assistant_pipeline requires an initialized pg_pool.")
    if vector_store is None:
        raise ValueError("build_assistant_pipeline requires an initialized vector_store.")
    if model_provider is None:
        raise ValueError("build_assistant_pipeline requires an initialized model_provider.")

    sections_repo = KnowledgeSectionsRepository(pg_pool)
    units_repo = KnowledgeUnitsRepository(pg_pool)
    evidence_repo = KnowledgeEvidenceRepository(pg_pool)

    default_collection_name = str(
        getattr(vector_store, "collection_name", None) or cfg.QDRANT_COLLECTION_NAME
    )
    vector_store_cache: dict[str, Any] = {default_collection_name: vector_store}

    def _active_generation_id() -> str | None:
        snapshot = _ACTIVE_ASSISTANT_ROUTE.get()
        return str(snapshot.generation_id) if snapshot is not None else None

    def _validate_route_embedding_dimension(snapshot: GenerationRouteSnapshot | None) -> None:
        if snapshot is None:
            return
        if int(snapshot.embedding_dimension) != int(cfg.EMBEDDING_DIMENSION):
            raise EmbeddingCompatibilityError(
                f"Route generation {snapshot.generation_label!r} embedding dimension mismatch: "
                f"expected {cfg.EMBEDDING_DIMENSION}, got {snapshot.embedding_dimension}.",
                details={
                    "generation_id": str(snapshot.generation_id),
                    "collection_name": snapshot.collection_name,
                    "expected_dimension": int(cfg.EMBEDDING_DIMENSION),
                    "actual_dimension": int(snapshot.embedding_dimension),
                },
            )
        expected_fp = embedding_fingerprint_from_settings(cfg)
        route_provider = str(getattr(snapshot, "embedding_provider", "") or "").strip()
        route_model = str(getattr(snapshot, "embedding_model", "") or "").strip()
        route_fp = str(getattr(snapshot, "embedding_fingerprint", "") or "").strip()
        if route_provider and route_provider != expected_fp.provider:
            raise EmbeddingCompatibilityError(
                f"Route generation {snapshot.generation_label!r} embedding provider mismatch: "
                f"expected {expected_fp.provider!r}, got {route_provider!r}.",
                details={
                    "generation_id": str(snapshot.generation_id),
                    "expected_provider": expected_fp.provider,
                    "actual_provider": route_provider,
                },
            )
        if route_model and route_model != expected_fp.model:
            raise EmbeddingCompatibilityError(
                f"Route generation {snapshot.generation_label!r} embedding model mismatch: "
                f"expected {expected_fp.model!r}, got {route_model!r}.",
                details={
                    "generation_id": str(snapshot.generation_id),
                    "expected_model": expected_fp.model,
                    "actual_model": route_model,
                },
            )
        if route_fp and route_fp != expected_fp.generation_fingerprint:
            raise EmbeddingCompatibilityError(
                f"Route generation {snapshot.generation_label!r} embedding fingerprint mismatch.",
                details={
                    "generation_id": str(snapshot.generation_id),
                    "expected_fingerprint": expected_fp.generation_fingerprint,
                    "actual_fingerprint": route_fp,
                },
            )

    def _get_vector_store_for_route() -> Any:
        snapshot = _ACTIVE_ASSISTANT_ROUTE.get()
        _validate_route_embedding_dimension(snapshot)
        if snapshot is None:
            return vector_store
        col_name = str(snapshot.collection_name or "").strip()
        if not col_name or col_name == default_collection_name:
            return vector_store
        cached = vector_store_cache.get(col_name)
        if cached is not None:
            return cached
        existing_client = getattr(vector_store, "_client", None)
        if existing_client is not None:
            routed_store = QdrantVectorStore(
                client=existing_client,
                collection_name=col_name,
                dimension=cfg.EMBEDDING_DIMENSION,
            )
        else:
            routed_store = QdrantVectorStore(
                url=cfg.QDRANT_URL,
                api_key=cfg.QDRANT_API_KEY or None,
                collection_name=col_name,
                dimension=cfg.EMBEDDING_DIMENSION,
            )
        vector_store_cache[col_name] = routed_store
        return routed_store

    def _require_user_id(explicit: str | None = None) -> str:
        resolved = (explicit or _ACTIVE_ASSISTANT_USER_ID.get() or "").strip()
        if not resolved:
            raise ValueError("user_id is required for tenant-scoped knowledge retrieval.")
        return resolved

    async def _call_chat_model(
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.0,
    ) -> str:
        chunks: list[str] = []
        stream = model_provider.stream_chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            model=model_name,
            temperature=temperature,
            enable_thinking=False,
        )
        async for piece in stream:
            if piece:
                chunks.append(str(piece))
        return "".join(chunks)

    async def _query_model(system_prompt: str, user_prompt: str) -> str:
        return await _call_chat_model(
            cfg.resolved_query_model,
            system_prompt,
            user_prompt,
            temperature=0.0,
        )

    async def _answer_model(system_prompt: str, user_prompt: str) -> str:
        model_ctx = _ACTIVE_ASSISTANT_MODEL_CTX.get() or {}
        effective_model = str(model_ctx.get("effective_answer_model") or cfg.ANSWER_MODEL)
        chat_kwargs = model_ctx.get("chat_kwargs")
        if not isinstance(chat_kwargs, dict):
            chat_kwargs = {"enable_thinking": False}
        chunks: list[str] = []
        stream = invoke_stream_chat_with_routing(
            model_provider,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            model=effective_model,
            temperature=0.1,
            chat_kwargs=chat_kwargs,
        )
        async for piece in stream:
            if piece:
                chunks.append(str(piece))
        return "".join(chunks)

    async def _verify_model(system_prompt: str, user_prompt: str) -> str:
        return await _call_chat_model(
            cfg.resolved_verify_model,
            system_prompt,
            user_prompt,
            temperature=0.0,
        )

    async def _assess_answerability(
        original_query: str,
        part: Any,
        citations: Sequence[Any],
    ) -> dict[str, Any] | None:
        return await assess_answerability(
            original_query,
            part,
            citations,
            query_model=_query_model,
        )

    async def _exact_identifier_search(
        workspace_id: str,
        terms: Sequence[str],
        limit: int,
    ) -> list[CandidateHit]:
        user_id = _require_user_id()
        rows = await evidence_repo.search_exact_identifiers(
            workspace_id=workspace_id,
            user_id=user_id,
            terms=terms,
            limit=limit,
            generation_id=_active_generation_id(),
        )
        hits: list[CandidateHit] = []
        for row in rows:
            sec_id = row.get("section_id")
            if not sec_id:
                continue
            score = float(row.get("exact_match_count", 0)) * 2.0 + float(
                row.get("folded_match_count", 0)
            )
            hits.append(
                CandidateHit(
                    section_id=str(sec_id),
                    item_id=str(row.get("item_id") or ""),
                    score=score,
                    route="exact",
                    chunk_id=(str(row["id"]) if row.get("id") is not None else None),
                    text=str(row.get("exact_text") or ""),
                    heading_display=_format_heading_path(row.get("section_heading_path")),
                    metadata={
                        "matched_identifiers": list(row.get("matched_identifiers") or ()),
                    },
                )
            )
        return hits

    async def _heading_fts_search(
        workspace_id: str,
        query_text: str,
        limit: int,
    ) -> list[CandidateHit]:
        user_id = _require_user_id()
        rows = await sections_repo.search_active_sections_by_heading_fts(
            workspace_id,
            user_id,
            query_text,
            limit=limit,
            generation_id=_active_generation_id(),
        )
        hits: list[CandidateHit] = []
        for row in rows:
            sec_id = row.get("id")
            if not sec_id:
                continue
            hits.append(
                CandidateHit(
                    section_id=str(sec_id),
                    item_id=str(row.get("item_id") or ""),
                    score=float(row.get("fts_score") or 0.0),
                    route="heading",
                    chunk_id=None,
                    text=str(row.get("exact_text") or ""),
                    heading_display=str(row.get("heading_display") or ""),
                )
            )
        return hits

    async def _chunk_fts_search(
        workspace_id: str,
        query_text: str,
        limit: int,
    ) -> list[CandidateHit]:
        user_id = _require_user_id()
        rows = await evidence_repo.search_active_chunks_fts(
            workspace_id=workspace_id,
            user_id=user_id,
            query_text=query_text,
            limit=limit,
            generation_id=_active_generation_id(),
        )
        hits: list[CandidateHit] = []
        for row in rows:
            sec_id = row.get("section_id")
            if not sec_id:
                continue
            hits.append(
                CandidateHit(
                    section_id=str(sec_id),
                    item_id=str(row.get("item_id") or ""),
                    score=float(row.get("fts_score") or 0.0),
                    route="fts",
                    chunk_id=(str(row["id"]) if row.get("id") is not None else None),
                    text=str(row.get("exact_text") or ""),
                    heading_display=_format_heading_path(row.get("section_heading_path")),
                )
            )
        return hits

    async def _units_fts_search(
        workspace_id: str,
        user_id: str,
        query_text: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        resolved_uid = _require_user_id(user_id)
        return await units_repo.search_active_units_fts(
            workspace_id,
            resolved_uid,
            query_text,
            limit=limit,
            generation_id=_active_generation_id(),
        )

    async def _summary_fts_search(
        workspace_id: str,
        query_text: str,
        limit: int,
    ) -> list[CandidateHit]:
        user_id = _require_user_id()
        rows = await sections_repo.search_section_summaries_fts(
            workspace_id,
            user_id,
            query_text,
            limit=limit,
            generation_id=_active_generation_id(),
        )
        hits: list[CandidateHit] = []
        for row in rows:
            sec_id = row.get("section_id")
            if not sec_id:
                continue
            hits.append(
                CandidateHit(
                    section_id=str(sec_id),
                    item_id=str(row.get("item_id") or ""),
                    score=float(row.get("fts_score") or 0.0),
                    route="summary",
                    chunk_id=None,
                    text="",  # Retrieval hint only — never expose summary text as evidence.
                    heading_display="",
                )
            )
        return hits

    async def _fetch_chunks_by_ids(
        workspace_id: str,
        chunk_ids: list[str],
    ) -> dict[str, dict[str, Any]]:
        if not chunk_ids:
            return {}
        user_id = _require_user_id()
        rows = await evidence_repo.fetch_chunks_by_ids(
            workspace_id=workspace_id,
            user_id=user_id,
            chunk_ids=chunk_ids,
            generation_id=_active_generation_id(),
        )
        return {str(row["id"]): row for row in rows if row.get("id") is not None}

    async def _embed_query(query_text: str) -> list[float]:
        _validate_route_embedding_dimension(_ACTIVE_ASSISTANT_ROUTE.get())
        vectors = await model_provider.embed_texts(
            [query_text],
            input_type="query",
            model=cfg.EMBEDDING_MODEL,
        )
        if not vectors:
            raise RuntimeError("Embedding provider returned empty vector list.")
        vec = vectors[0]
        if len(vec) != cfg.EMBEDDING_DIMENSION:
            raise EmbeddingCompatibilityError(
                f"Query embedding dimension mismatch: expected {cfg.EMBEDDING_DIMENSION}, got {len(vec)}."
            )
        return list(vec)

    async def _qdrant_search(
        workspace_id: str,
        vector: Sequence[float],
        limit: int,
    ) -> list[CandidateHit]:
        user_id = _require_user_id()
        active_store = _get_vector_store_for_route()
        raw_hits = await active_store.search(
            query_vector=vector,
            workspace_id=workspace_id,
            user_id=user_id,
            limit=limit,
            vector_roles=("chunk",),
            status="INDEXED",
        )
        hits: list[CandidateHit] = []
        for hit in raw_hits or ():
            payload = hit.payload or {}
            sec_id = payload.get("section_id")
            if not sec_id:
                continue
            hits.append(
                CandidateHit(
                    section_id=str(sec_id),
                    item_id=str(payload.get("item_id") or ""),
                    score=float(hit.score),
                    route="dense",
                    chunk_id=(
                        str(payload["chunk_id"])
                        if payload.get("chunk_id") is not None
                        else None
                    ),
                    heading_display=_format_heading_path(
                        payload.get("section_heading_path")
                    ),
                    metadata=dict(payload),
                )
            )
        return hits

    async def _rerank(
        query_text: str,
        candidates: list[CandidateHit],
    ) -> list[tuple[int, float]]:
        passages: list[str] = []
        for cand in candidates:
            if cand.text:
                composed = f"{cand.heading_display}\n{cand.text}".strip()
            else:
                composed = cand.heading_display.strip()
            # Bound passage length for cross-encoder 512-token window; never pass raw section UUID.
            passages.append(composed[:1800])
        results = await model_provider.rerank_passages(
            query_text,
            passages,
            model=cfg.RERANK_MODEL,
            top_n=len(passages),
        )
        return [(int(res.index), float(res.score)) for res in (results or ())]

    async def _fetch_active_sections_by_ids(
        workspace_id: str,
        section_ids: list[str],
    ) -> list[AuthoritativeSection]:
        if not section_ids:
            return []
        user_id = _require_user_id()
        rows = await sections_repo.fetch_active_sections_by_ids(
            workspace_id,
            user_id,
            section_ids,
            generation_id=_active_generation_id(),
        )
        if not rows:
            return []

        # Single batched enrichment query for source-revision partial/unreadable metadata & canonical URL.
        pair_set: list[tuple[uuid.UUID, uuid.UUID]] = list(
            dict.fromkeys(
                (
                    uuid.UUID(str(row["source_revision_id"])),
                    uuid.UUID(str(row["item_id"])),
                )
                for row in rows
            )
        )
        rev_meta: dict[str, dict[str, Any]] = {}
        async with pg_pool.acquire() as conn:
            meta_rows = await conn.fetch(
                """
                SELECT
                    ksr.id AS source_revision_id,
                    ksr.is_partial_source,
                    ksr.unreadable_pages,
                    COALESCE(
                        NULLIF(ksr.metadata->>'canonical_url', ''),
                        NULLIF(ksr.metadata->>'source_url', ''),
                        i.canonical_url
                    ) AS source_url
                FROM unnest($3::uuid[], $4::uuid[]) AS req(source_revision_id, item_id)
                JOIN knowledge_source_revisions ksr
                  ON ksr.id = req.source_revision_id
                 AND ksr.workspace_id = $1
                 AND ksr.user_id = $2
                 AND ksr.deleted_at IS NULL
                LEFT JOIN items i
                  ON i.id = req.item_id
                 AND i.workspace_id = $1
                 AND i.user_id = $2
                 AND i.deleted_at IS NULL;
                """,
                uuid.UUID(str(workspace_id)),
                uuid.UUID(str(user_id)),
                [p[0] for p in pair_set],
                [p[1] for p in pair_set],
            )
        for mrow in meta_rows:
            rev_meta[str(mrow["source_revision_id"])] = {
                "is_partial_source": bool(mrow["is_partial_source"]),
                "unreadable_pages": _decode_json_int_list(mrow["unreadable_pages"]),
                "source_url": (str(mrow["source_url"]) if mrow["source_url"] else None),
            }

        sections: list[AuthoritativeSection] = []
        for row in rows:
            srid = str(row["source_revision_id"])
            rm = rev_meta.get(srid, {})
            unreadable = tuple(rm.get("unreadable_pages") or ())
            is_partial = bool(rm.get("is_partial_source", False) or unreadable)
            exact_text = str(row.get("exact_text") or "")
            sections.append(
                AuthoritativeSection(
                    section_id=str(row["id"]),
                    item_id=str(row["item_id"]),
                    item_version_id=str(row["item_version_id"]),
                    source_revision_id=srid,
                    heading_display=str(row.get("heading_display") or ""),
                    exact_text=exact_text,
                    line_start=int(row.get("line_start") or 1),
                    line_end=int(row.get("line_end") or 1),
                    char_start=int(row.get("char_start") or 0),
                    char_end=int(row.get("char_end") or len(exact_text)),
                    document_title=str(row.get("item_title") or ""),
                    source_url=rm.get("source_url"),
                    unreadable_pages=unreadable,
                    is_partial_source=is_partial,
                    metadata={
                        "is_partial_source": is_partial,
                        "is_link_only": bool(row.get("is_link_only", False)),
                        "heading_path": list(row.get("heading_path") or ()),
                        "sibling_headings": list(row.get("sibling_headings") or ()),
                        "links_json": list(row.get("links_json") or ()),
                        "strikethrough_json": list(row.get("strikethrough_json") or ()),
                        "empty_slots_json": list(row.get("empty_slots_json") or ()),
                        "list_items_json": list(row.get("list_items_json") or ()),
                        "source_kind": row.get("source_kind"),
                    },
                )
            )
        return sections

    async def _recheck_revisions(
        workspace_id: str,
        refs: dict[str, dict[str, str]],
    ) -> dict[str, Any]:
        user_id = _require_user_id()
        evidence_refs = [
            {
                "item_id": ref["item_id"],
                "item_version_id": ref["item_version_id"],
                "source_revision_id": ref["source_revision_id"],
            }
            for ref in refs.values()
        ]
        res = await evidence_repo.recheck_evidence_revisions(
            workspace_id=workspace_id,
            user_id=user_id,
            evidence_refs=evidence_refs,
            generation_id=_active_generation_id(),
        )
        valid = bool(res.get("valid", False))
        stale_reasons = list(res.get("stale_reasons") or ())
        return {
            "ok": valid and not stale_reasons,
            "changed_section_ids": ([] if valid else list(refs.keys())),
            "stale_reasons": stale_reasons,
        }

    def _trace_context() -> dict[str, Any]:
        model_ctx = _ACTIVE_ASSISTANT_MODEL_CTX.get() or {}
        snapshot = _ACTIVE_ASSISTANT_ROUTE.get()
        return {
            "effective_answer_model": model_ctx.get("effective_answer_model") or cfg.ANSWER_MODEL,
            "query_model": cfg.resolved_query_model,
            "verify_model": cfg.resolved_verify_model,
            "generation_id": (str(snapshot.generation_id) if snapshot is not None else None),
            "route_version": (int(snapshot.route_version) if snapshot is not None else None),
            "collection_name": (snapshot.collection_name if snapshot is not None else None),
        }

    planner = ConditionalQueryPlanner(
        query_model=_query_model,
        planner_mode=cfg.QUERY_PLANNER_MODE,
        max_json_repairs=cfg.MAX_JSON_FORMAT_REPAIRS,
    )
    retriever = SourceRetriever(
        fetch_active_sections_by_ids=_fetch_active_sections_by_ids,
        fetch_chunks_by_ids=_fetch_chunks_by_ids,
        exact_identifier_search=_exact_identifier_search,
        heading_fts_search=_heading_fts_search,
        chunk_fts_search=_chunk_fts_search,
        search_units_fts=_units_fts_search,
        summary_fts_search=(
            _summary_fts_search if getattr(cfg, "ENABLE_SECTION_SUMMARIES", False) else None
        ),
        embed_query=_embed_query,
        qdrant_search=_qdrant_search,
        rerank=_rerank,
        rerank_relevance_threshold=cfg.RERANK_RELEVANCE_THRESHOLD,
        rrf_k=cfg.RRF_K,
        rerank_candidate_pool_size=cfg.RERANK_CANDIDATE_POOL_SIZE,
        max_evidence_tokens=cfg.MAX_EVIDENCE_TOKENS,
        max_evidence_sections=cfg.MAX_EVIDENCE_SECTIONS,
    )
    assembler = EvidenceAssembler(
        corrective_budget=CorrectiveRoundBudget(
            max_rounds=cfg.MAX_CORRECTIVE_ROUNDS,
            max_queries=cfg.MAX_CORRECTIVE_QUERIES,
        ),
        max_sections=cfg.MAX_EVIDENCE_SECTIONS,
        assess_answerability=_assess_answerability,
    )
    answerer = GroundedAnswerer(answer_model=_answer_model)
    verifier = VerificationGate(
        recheck_revisions=_recheck_revisions,
        verify_model=_verify_model,
        max_repairs=cfg.MAX_ANSWER_SEMANTIC_REPAIRS,
    )
    return _TenantScopedAssistantPipeline(
        planner=planner,
        retriever=retriever,
        assembler=assembler,
        answerer=answerer,
        verifier=verifier,
        general_answer_model=_answer_model,
        trace_context=_trace_context,
        cfg=cfg,
        pg_pool=pg_pool,
    )
