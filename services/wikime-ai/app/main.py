"""Internal FastAPI service for WikiMe RAG streaming, conflict recheck, merge, and semantic search."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import inspect
import logging
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from wikime_db import QdrantVectorStore, close_pool, create_pool
from wikime_db.repositories import KnowledgeEvidenceRepository, MemoryRepository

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

logger = logging.getLogger(__name__)


class HistoryTurn(BaseModel):
    """Single conversation turn passed into RAG stream."""

    model_config = ConfigDict(extra="ignore")

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1)
    retrieval_metadata: dict[str, Any] | None = None
    interaction_kind: str | None = None


class RagStreamRequest(BaseModel):
    """Request body for POST /internal/v1/rag/stream."""

    workspace_id: uuid.UUID
    user_id: uuid.UUID
    query: str = Field(..., min_length=1, max_length=4000)
    history: list[HistoryTurn] = Field(default_factory=list)
    think_mode: bool = False
    model_profile: Literal["everyday", "reasoning"] = "everyday"
    effort: Literal["low", "medium", "high"] | None = None
    allow_general_knowledge: bool = False
    request_id: str | None = None
    conversation_id: str | None = None


class IngestRecheckRequest(BaseModel):
    """Request body for POST /internal/v1/ingest/recheck."""

    workspace_id: uuid.UUID
    user_id: uuid.UUID
    ingest_id: uuid.UUID | None = None
    title: str = Field(..., min_length=1, max_length=255)
    summary: str = Field(..., min_length=1)
    claims: list[str] = Field(default_factory=list)
    normalized_content_hash: str | None = None
    analyzed_at: datetime | None = None
    existing_item_id: uuid.UUID | None = None


class IngestRecheckResponse(BaseModel):
    """Response body for POST /internal/v1/ingest/recheck."""

    warnings: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    summary_embedding: list[float] = Field(default_factory=list)


class MergeDraftRequest(BaseModel):
    """Request body for POST /internal/v1/conflicts/merge-draft."""

    existing_version: dict[str, Any]
    incoming_draft: dict[str, Any]


class SemanticSearchRequest(BaseModel):
    """Request body for POST /internal/v1/search/semantic."""

    workspace_id: uuid.UUID
    user_id: uuid.UUID
    query: str = Field(..., min_length=1, max_length=1000)
    limit: int = Field(default=20, ge=1, le=50)


class SemanticSearchHitDTO(BaseModel):
    """Single verified semantic hit returned by /internal/v1/search/semantic."""

    item_id: str
    item_version_id: str | None = None
    chunk_id: str | None = None
    chunk_index: int | None = None
    title: str = ""
    snippet: str = ""
    score: float


class SemanticSearchResponse(BaseModel):
    """Response body for POST /internal/v1/search/semantic."""

    hits: list[SemanticSearchHitDTO] = Field(default_factory=list)


def _is_production_env() -> bool:
    env = (os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()
    return env in {"prod", "production"}


def _detect_audio_content_type(data: bytes) -> str | None:
    """Validate audio container magic bytes and return canonical MIME type, or None."""
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm"
    if data.startswith(b"OggS"):
        return "audio/ogg"
    if data.startswith(b"ID3"):
        return "audio/mpeg"
    if (
        len(data) >= 2
        and data[0] == 0xFF
        and (data[1] & 0xE0) == 0xE0
        and (data[1] & 0x18) != 0x08
        and (data[1] & 0x06) != 0x00
    ):
        return "audio/mpeg"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "audio/mp4"
    if data.startswith(b"fLaC"):
        return "audio/flac"
    return None


def _build_runtime_components(
    cfg: Settings,
    *,
    pg_pool: Any | None,
    vector_store: Any | None,
    model_provider: Any | None,
) -> dict[str, Any]:
    memory_repo = MemoryRepository(pg_pool) if pg_pool is not None else None
    evidence_repo = KnowledgeEvidenceRepository(pg_pool) if pg_pool is not None else None
    condenser = QueryCondenser(
        model_provider,
        model=cfg.ANSWER_MODEL,
    )
    query_planner = QueryPlanner(
        model_provider,
        model=cfg.resolved_query_model,
    )
    retriever = (
        HybridRetriever(
            embedding_model=model_provider,
            rerank_model=model_provider,
            vector_index=vector_store,
            memory_store=memory_repo,
            embedding_model_name=cfg.EMBEDDING_MODEL,
            rerank_model_name=cfg.RERANK_MODEL,
            relevance_threshold=cfg.RERANK_RELEVANCE_THRESHOLD,
        )
        if vector_store is not None and memory_repo is not None
        else None
    )
    v2_pipeline: V2RagPipeline | None = None
    if evidence_repo is not None and vector_store is not None and model_provider is not None:
        calibrated_threshold, threshold_source = load_calibrated_rerank_threshold()
        v2_retriever = V2HybridRetriever(
            embedding_model=model_provider,
            vector_index=vector_store,
            evidence_store=evidence_repo,
            embedding_model_name=cfg.EMBEDDING_MODEL,
            expected_embedding_fingerprint=embedding_fingerprint_from_settings(cfg),
            max_retrieval_variants=cfg.MAX_RETRIEVAL_VARIANTS,
            max_subquestions=cfg.MAX_SUBQUESTIONS,
            dense_limit=cfg.DENSE_CANDIDATES_PER_VARIANT,
            lexical_limit=cfg.LEXICAL_CANDIDATES_PER_VARIANT,
            identifier_limit=cfg.IDENTIFIER_CANDIDATES_PER_VARIANT,
            summary_limit=cfg.SUMMARY_CANDIDATES_PER_VARIANT,
            child_limit_per_summary=cfg.CHILD_CANDIDATES_PER_SUMMARY,
            rrf_k=cfg.RRF_K,
            max_candidates=cfg.MAX_RERANK_CANDIDATES,
        )
        v2_reranker = V2Reranker(
            rerank_model=model_provider,
            model=cfg.RERANK_MODEL,
            max_candidates=cfg.MAX_RERANK_CANDIDATES,
            relevance_threshold=calibrated_threshold,
            threshold_source=threshold_source,
        )
        v2_evidence_pack_builder = V2EvidencePackBuilder(
            expansion_store=evidence_repo,
            max_passages=cfg.MAX_EVIDENCE_PASSAGES,
            max_tokens=cfg.MAX_EVIDENCE_TOKENS,
        )
        v2_sufficiency_assessor = EvidenceSufficiencyAssessor(
            chat_model=model_provider,
            model=cfg.resolved_verify_model,
            timeout_seconds=cfg.NVIDIA_REQUEST_TIMEOUT_SECONDS,
            max_repairs=cfg.MAX_JSON_FORMAT_REPAIRS,
            max_corrective_rounds=cfg.MAX_CORRECTIVE_ROUNDS,
            max_corrective_queries=cfg.MAX_CORRECTIVE_QUERIES,
            max_evidence_passages=cfg.MAX_EVIDENCE_PASSAGES,
            max_evidence_tokens=cfg.MAX_EVIDENCE_TOKENS,
        )
        v2_answer_composer = V2AnswerComposer(
            chat_model=model_provider,
            model=cfg.ANSWER_MODEL,
            timeout_seconds=cfg.NVIDIA_REQUEST_TIMEOUT_SECONDS,
            max_repairs=cfg.MAX_JSON_FORMAT_REPAIRS,
        )
        v2_verification_gate = V2AnswerVerificationGate(
            verify_model=model_provider,
            model=cfg.resolved_verify_model,
            timeout_seconds=cfg.NVIDIA_REQUEST_TIMEOUT_SECONDS,
            max_repairs=cfg.MAX_ANSWER_SEMANTIC_REPAIRS,
        )
        v2_recheck_store = PgV2PreReleaseRecheckStore(
            evidence_repo,
            pg_pool=pg_pool,
        )
        v2_pipeline = V2RagPipeline(
            query_planner=query_planner,
            retriever=v2_retriever,
            reranker=v2_reranker,
            evidence_pack_builder=v2_evidence_pack_builder,
            sufficiency_assessor=v2_sufficiency_assessor,
            answer_composer=v2_answer_composer,
            verification_gate=v2_verification_gate,
            recheck_store=v2_recheck_store,
            exhaustive_scan_store=evidence_repo,
        )
    rag_pipeline = (
        RagPipeline(
            condenser=condenser,
            retriever=retriever,
            chat_model=model_provider,
            answer_model=cfg.ANSWER_MODEL,
            query_planner=query_planner,
            v2_enabled=cfg.KNOWLEDGE_ACCURACY_V2_ENABLED,
            v2_pipeline=v2_pipeline,
        )
        if retriever is not None
        else None
    )
    conflict_evaluator = (
        ConflictEvaluator(
            model_provider=model_provider,
            vector_index=vector_store,
            memory_reader=memory_repo,
            conflict_model=cfg.CONFLICT_MODEL,
            embedding_model=cfg.EMBEDDING_MODEL,
        )
        if vector_store is not None
        else None
    )
    from app.rag.knowledge_first_retriever import KnowledgeFirstRetriever

    knowledge_first_retriever = (
        KnowledgeFirstRetriever(
            embedding_model=model_provider,
            rerank_model=model_provider,
            vector_index=vector_store,
            memory_store=memory_repo,
            evidence_store=evidence_repo,
            embedding_model_name=cfg.EMBEDDING_MODEL,
            rerank_model_name=cfg.RERANK_MODEL,
            relevance_threshold=cfg.RERANK_RELEVANCE_THRESHOLD,
        )
        if (memory_repo is not None or evidence_repo is not None)
        else None
    )
    return {
        "memory_repo": memory_repo,
        "evidence_repo": evidence_repo,
        "rag_pipeline": rag_pipeline,
        "v2_pipeline": v2_pipeline,
        "knowledge_first_retriever": knowledge_first_retriever,
        "conflict_evaluator": conflict_evaluator,
    }


def _create_lifespan(cfg_override: Settings | None = None):
    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        cfg = cfg_override or get_settings()
        fastapi_app.state.settings = cfg

        owns_pool = False
        owns_vector_store = False
        owns_provider = False

        pg_pool = getattr(fastapi_app.state, "pg_pool", None)
        if pg_pool is None and cfg.POSTGRES_URL:
            try:
                pg_pool = await create_pool(
                    cfg.POSTGRES_URL,
                    min_size=0,
                    max_size=10,
                    max_inactive_connection_lifetime=60.0,
                )
                owns_pool = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("PostgreSQL pool init failed (%s)", exc.__class__.__name__)
                pg_pool = None
        fastapi_app.state.pg_pool = pg_pool

        vector_store = getattr(fastapi_app.state, "vector_store", None)
        if vector_store is None and cfg.QDRANT_ENABLED:
            vector_store = QdrantVectorStore(
                url=cfg.QDRANT_URL,
                api_key=cfg.QDRANT_API_KEY or None,
                collection_name=cfg.QDRANT_COLLECTION_NAME,
                dimension=cfg.EMBEDDING_DIMENSION,
            )
            owns_vector_store = True
        fastapi_app.state.vector_store = vector_store

        model_provider = getattr(fastapi_app.state, "model_provider", None)
        if model_provider is None:
            model_provider = build_model_provider(cfg)
            await model_provider.__aenter__()
            owns_provider = True
        fastapi_app.state.model_provider = model_provider

        components = _build_runtime_components(
            cfg,
            pg_pool=pg_pool,
            vector_store=vector_store,
            model_provider=model_provider,
        )
        if getattr(fastapi_app.state, "memory_repo", None) is None:
            fastapi_app.state.memory_repo = components["memory_repo"]
        if getattr(fastapi_app.state, "rag_pipeline", None) is None:
            fastapi_app.state.rag_pipeline = components["rag_pipeline"]
        if getattr(fastapi_app.state, "v2_pipeline", None) is None:
            fastapi_app.state.v2_pipeline = components["v2_pipeline"]
        if getattr(fastapi_app.state, "knowledge_first_retriever", None) is None:
            fastapi_app.state.knowledge_first_retriever = components["knowledge_first_retriever"]
        if getattr(fastapi_app.state, "conflict_evaluator", None) is None:
            fastapi_app.state.conflict_evaluator = components["conflict_evaluator"]

        try:
            yield
        finally:
            if owns_provider and model_provider is not None:
                await model_provider.aclose()
            if owns_vector_store and vector_store is not None and hasattr(vector_store, "close"):
                await vector_store.close()
            if owns_pool and pg_pool is not None:
                await close_pool(pg_pool)

    return lifespan


def verify_internal_service_token(
    request: Request,
    x_internal_service_token: str | None = Header(default=None, alias="X-Internal-Service-Token"),
) -> None:
    """Enforce constant-time X-Internal-Service-Token check on /internal/v1/* routes."""
    cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
    expected = (cfg.AI_INTERNAL_TOKEN or "").strip()

    if not expected:
        if _is_production_env():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Internal service authentication is not configured.",
            )
        return

    provided = (x_internal_service_token or "").strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing internal service token.",
        )


def create_app(
    *,
    cfg: Settings | None = None,
    pg_pool: Any | None = None,
    vector_store: Any | None = None,
    model_provider: Any | None = None,
    memory_repo: Any | None = None,
    rag_pipeline: Any | None = None,
    conflict_evaluator: Any | None = None,
) -> FastAPI:
    """Create configured WikiMe AI FastAPI application (supports test double injection)."""
    fastapi_app = FastAPI(
        title="WikiMe AI Service",
        version="1.0.0",
        description="Internal AI service for hybrid RAG streaming, conflict evaluation, and semantic search",
        lifespan=_create_lifespan(cfg),
    )

    if cfg is not None:
        fastapi_app.state.settings = cfg
    if pg_pool is not None:
        fastapi_app.state.pg_pool = pg_pool
    if vector_store is not None:
        fastapi_app.state.vector_store = vector_store
    if model_provider is not None:
        fastapi_app.state.model_provider = model_provider
    if memory_repo is not None:
        fastapi_app.state.memory_repo = memory_repo
    if rag_pipeline is not None:
        fastapi_app.state.rag_pipeline = rag_pipeline
    if conflict_evaluator is not None:
        fastapi_app.state.conflict_evaluator = conflict_evaluator

    @fastapi_app.get("/", tags=["Metadata"])
    def get_metadata(request: Request) -> dict[str, Any]:
        active_cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
        return {
            "service": "wikime-ai",
            "version": "1.0.0",
            "status": "online",
            "ai_enabled": active_cfg.AI_ENABLED,
            "qdrant_collection": active_cfg.QDRANT_COLLECTION_NAME,
            "embedding_dimension": active_cfg.EMBEDDING_DIMENSION,
            "embedding_provider": active_cfg.EMBEDDING_PROVIDER,
            "rerank_provider": active_cfg.RERANK_PROVIDER,
            "models": {
                "structure": active_cfg.STRUCTURE_MODEL,
                "conflict": active_cfg.CONFLICT_MODEL,
                "answer": active_cfg.ANSWER_MODEL,
                "embedding": active_cfg.EMBEDDING_MODEL,
                "rerank": active_cfg.RERANK_MODEL,
            },
        }

    @fastapi_app.get("/healthz", tags=["Health"])
    async def healthcheck(request: Request) -> dict[str, Any]:
        """Strictly DB-free and external-network-free process liveness probe."""
        active_cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
        return {
            "status": "healthy",
            "service": "wikime-ai",
            "ai_enabled": active_cfg.AI_ENABLED,
            "timestamp": datetime.now(UTC).isoformat(),
        }

    @fastapi_app.get("/readyz", tags=["Health"])
    async def readiness_check(request: Request) -> JSONResponse:
        """Bounded dependency readiness probe checking PostgreSQL (and Qdrant when enabled)."""
        active_cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()

        pg_status = "unavailable"
        pool = getattr(request.app.state, "pg_pool", None)
        if pool is not None:
            try:
                async with asyncio.timeout(1.5):
                    async with pool.acquire() as conn:
                        await conn.fetchval("SELECT 1;")
                pg_status = "ok"
            except Exception:  # noqa: BLE001
                pg_status = "unavailable"

        qdrant_status = "disabled"
        if active_cfg.QDRANT_ENABLED:
            vs = getattr(request.app.state, "vector_store", None)
            if vs is None:
                qdrant_status = "uninitialized"
            else:
                client = getattr(vs, "_client", None)
                if client is not None and hasattr(client, "collection_exists"):
                    try:
                        maybe_coro = client.collection_exists(vs.collection_name)
                        exists = (
                            await asyncio.wait_for(maybe_coro, timeout=1.5)
                            if inspect.isawaitable(maybe_coro)
                            else bool(maybe_coro)
                        )
                        qdrant_status = "ok" if exists else "collection_missing"
                    except Exception:  # noqa: BLE001
                        qdrant_status = "unavailable"
                else:
                    qdrant_status = "ok"

        pg_ready = pg_status == "ok"
        qdrant_ready = (not active_cfg.QDRANT_ENABLED) or (qdrant_status == "ok")
        is_ready = pg_ready and qdrant_ready

        return JSONResponse(
            status_code=(
                status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE
            ),
            content={
                "status": "ready" if is_ready else "not_ready",
                "service": "wikime-ai",
                "ai_enabled": active_cfg.AI_ENABLED,
                "postgres": pg_status,
                "qdrant": qdrant_status,
                "qdrant_collection": active_cfg.QDRANT_COLLECTION_NAME,
                "embedding_provider": active_cfg.EMBEDDING_PROVIDER,
                "rerank_provider": active_cfg.RERANK_PROVIDER,
                "embedding_dimension": active_cfg.EMBEDDING_DIMENSION,
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )

    @fastapi_app.post(
        "/internal/v1/rag/stream",
        dependencies=[Depends(verify_internal_service_token)],
        tags=["Internal RAG"],
    )
    async def rag_stream(request: Request, body: RagStreamRequest) -> StreamingResponse:
        active_cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
        pipeline: RagPipeline | None = getattr(request.app.state, "rag_pipeline", None)
        v2_pipeline: V2RagPipeline | None = getattr(request.app.state, "v2_pipeline", None) or (
            getattr(pipeline, "_v2_pipeline", None) if pipeline is not None else None
        )
        chat_model = getattr(request.app.state, "model_provider", None) or (
            getattr(pipeline, "_chat_model", None) if pipeline is not None else None
        )

        if not active_cfg.AI_ENABLED:
            async def _disabled_stream() -> AsyncIterator[str]:
                from app.rag.events import RagEvent

                yield RagEvent(
                    "error",
                    {
                        "code": "AI_DISABLED",
                        "message": "AI service is currently disabled.",
                        "retryable": False,
                    },
                ).to_sse()

            return StreamingResponse(
                _disabled_stream(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        assistant_pipeline = getattr(request.app.state, "assistant_pipeline", None)
        resolved_request_id = (
            (body.request_id or "").strip()
            or (request.headers.get("x-request-id") or "").strip()
            or str(uuid.uuid4())
        )
        history_dicts = [t.model_dump() for t in body.history]
        normalized_effort = normalize_effort(body.effort, body.think_mode)
        resolved_model_profile = normalize_model_profile(body.model_profile)

        # Single-entry-point KnowledgeAssistantPipeline (fail-loud; zero silent fallthrough!)
        if active_cfg.ASSISTANT_PIPELINE_ENABLED or assistant_pipeline is not None:
            if assistant_pipeline is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="KNOWLEDGE_RUNTIME_UNAVAILABLE: KnowledgeAssistantPipeline is not initialized.",
                )
            from app.rag.assistant_pipeline import KnowledgeRuntimeUnavailableError
            from app.rag.events import RagEvent as CanonicalRagEvent

            async def _assistant_event_generator() -> AsyncIterator[str]:
                try:
                    stream_iter = assistant_pipeline.stream(
                        workspace_id=body.workspace_id,
                        user_id=body.user_id,
                        query=body.query,
                        history=history_dicts,
                        request_id=resolved_request_id,
                        model_profile=resolved_model_profile,
                        effort=normalized_effort,
                    )
                    try:
                        async for event in stream_iter:
                            if await request.is_disconnected():
                                logger.info(
                                    "Client disconnected during assistant stream; cancelling."
                                )
                                break
                            yield event.to_sse_frame()
                    finally:
                        aclose = getattr(stream_iter, "aclose", None)
                        if callable(aclose):
                            with contextlib.suppress(Exception):
                                await aclose()
                except KnowledgeRuntimeUnavailableError as exc:
                    yield CanonicalRagEvent(
                        "error",
                        {
                            "code": exc.code,
                            "message": str(exc),
                            "retryable": False,
                            "request_id": resolved_request_id,
                        },
                    ).to_sse_frame()
                except asyncio.CancelledError:
                    logger.info("Assistant SSE stream cancelled cleanly.")
                    raise

            return StreamingResponse(
                _assistant_event_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                    "X-Request-Id": resolved_request_id,
                },
            )

        if pipeline is None and chat_model is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="RAG pipeline dependencies (PostgreSQL/Qdrant) are not initialized.",
            )
        if active_cfg.KNOWLEDGE_ACCURACY_V2_ENABLED:
            v2_enabled_for_req = active_cfg.is_accuracy_v2_enabled_for_workspace(
                body.workspace_id
            )
        else:
            v2_enabled_for_req = (
                bool(getattr(pipeline, "_v2_enabled", False))
                if pipeline is not None
                else False
            )

        kf_retriever = getattr(request.app.state, "knowledge_first_retriever", None)
        dispatcher = ChatDispatcher(
            chat_model=chat_model,
            rag_pipeline=pipeline,
            v2_pipeline=v2_pipeline,
            knowledge_first_retriever=kf_retriever,
            cfg=active_cfg,
        )

        async def _event_generator() -> AsyncIterator[str]:
            stream_iter = dispatcher.stream(
                workspace_id=body.workspace_id,
                user_id=body.user_id,
                query=body.query,
                history=history_dicts,
                think_mode=body.think_mode,
                model_profile=resolved_model_profile,
                effort=normalized_effort,
                request_id=resolved_request_id,
                v2_enabled=v2_enabled_for_req,
                allow_general_knowledge=body.allow_general_knowledge,
            )
            try:
                async for event in stream_iter:
                    if await request.is_disconnected():
                        logger.info("Client disconnected during RAG stream; cancelling.")
                        break
                    yield event.to_sse()
            except asyncio.CancelledError:
                logger.info("RAG SSE stream cancelled cleanly.")
                raise
            finally:
                aclose = getattr(stream_iter, "aclose", None)
                if callable(aclose):
                    with contextlib.suppress(Exception):
                        await aclose()

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @fastapi_app.post(
        "/internal/v1/ingest/recheck",
        response_model=IngestRecheckResponse,
        dependencies=[Depends(verify_internal_service_token)],
        tags=["Internal Ingestion"],
    )
    async def ingest_recheck(
        request: Request,
        body: IngestRecheckRequest,
    ) -> IngestRecheckResponse:
        evaluator: ConflictEvaluator | None = getattr(
            request.app.state, "conflict_evaluator", None
        )
        if evaluator is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Conflict evaluator is not initialized.",
            )

        try:
            result = await evaluator.evaluate_candidate(
                workspace_id=body.workspace_id,
                user_id=body.user_id,
                title=body.title,
                summary=body.summary,
                claims=body.claims,
                normalized_content_hash=body.normalized_content_hash,
                exclude_item_ids=[body.existing_item_id] if body.existing_item_id else (),
                since=body.analyzed_at,
            )
        except NvidiaProviderError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=exc.message,
            ) from exc

        return IngestRecheckResponse(
            warnings=result.warnings,
            conflicts=result.conflicts,
            summary_embedding=result.summary_embedding,
        )

    @fastapi_app.post(
        "/internal/v1/conflicts/merge-draft",
        response_model=MergeDraftResult,
        dependencies=[Depends(verify_internal_service_token)],
        tags=["Internal Conflicts"],
    )
    async def conflicts_merge_draft(
        request: Request,
        body: MergeDraftRequest,
    ) -> MergeDraftResult:
        evaluator: ConflictEvaluator | None = getattr(
            request.app.state, "conflict_evaluator", None
        )
        if evaluator is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Conflict evaluator is not initialized.",
            )

        try:
            return await evaluator.generate_merge_draft(
                existing_version=body.existing_version,
                incoming_draft=body.incoming_draft,
            )
        except NvidiaProviderError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=exc.message,
            ) from exc

    @fastapi_app.post(
        "/internal/v1/search/semantic",
        response_model=SemanticSearchResponse,
        dependencies=[Depends(verify_internal_service_token)],
        tags=["Internal Search"],
    )
    async def semantic_search(
        request: Request,
        body: SemanticSearchRequest,
    ) -> SemanticSearchResponse:
        active_cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
        provider = getattr(request.app.state, "model_provider", None)
        vector_store = getattr(request.app.state, "vector_store", None)
        memory_repo = getattr(request.app.state, "memory_repo", None)

        if provider is None or vector_store is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Semantic search dependencies are not initialized.",
            )

        try:
            vectors = await provider.embed_texts(
                [body.query.strip()],
                input_type="query",
                model=active_cfg.EMBEDDING_MODEL,
            )
        except NvidiaProviderError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=exc.message,
            ) from exc

        if not vectors:
            return SemanticSearchResponse(hits=[])

        raw_hits = await vector_store.search(
            query_vector=vectors[0],
            workspace_id=body.workspace_id,
            user_id=body.user_id,
            limit=body.limit,
            status="INDEXED",
        )
        if not raw_hits:
            return SemanticSearchResponse(hits=[])

        # Verify against authoritative PG state if memory_repo is configured
        verified_by_chunk_id: dict[str, dict[str, Any]] = {}
        verified_by_ver_chunk: dict[tuple[str, int], dict[str, Any]] = {}
        verified_first_by_ver: dict[str, dict[str, Any]] = {}

        if memory_repo is not None:
            chunk_ids = [
                str(h.payload["chunk_id"])
                for h in raw_hits
                if h.payload.get("chunk_id") is not None
            ]
            version_ids = list(
                dict.fromkeys(
                    str(h.payload["item_version_id"])
                    for h in raw_hits
                    if h.payload.get("item_version_id") is not None
                )
            )
            verified_rows = await memory_repo.verify_indexed_chunks(
                workspace_id=body.workspace_id,
                user_id=body.user_id,
                chunk_ids=chunk_ids,
                item_version_ids=version_ids,
            )
            for row in verified_rows:
                cid = str(row["id"])
                vid = str(row["item_version_id"])
                cidx = int(row["chunk_index"])
                verified_by_chunk_id[cid] = row
                verified_by_ver_chunk[(vid, cidx)] = row
                if vid not in verified_first_by_ver or cidx < int(
                    verified_first_by_ver[vid]["chunk_index"]
                ):
                    verified_first_by_ver[vid] = row

        hits: list[SemanticSearchHitDTO] = []
        seen_items: set[tuple[str, int | None]] = set()
        for h in raw_hits:
            payload = h.payload or {}
            item_id = str(payload.get("item_id") or "")
            vid = str(payload.get("item_version_id") or "")
            cid = str(payload["chunk_id"]) if payload.get("chunk_id") is not None else None
            cidx = int(payload["chunk_index"]) if payload.get("chunk_index") is not None else None

            if memory_repo is not None:
                row = None
                if cid and cid in verified_by_chunk_id:
                    row = verified_by_chunk_id[cid]
                elif vid and cidx is not None and (vid, cidx) in verified_by_ver_chunk:
                    row = verified_by_ver_chunk[(vid, cidx)]
                elif vid and vid in verified_first_by_ver:
                    row = verified_first_by_ver[vid]
                if row is None:
                    continue
                dedup_key = (str(row["item_id"]), int(row["chunk_index"]))
                if dedup_key in seen_items:
                    continue
                seen_items.add(dedup_key)
                text = " ".join(str(row.get("chunk_text") or "").split())
                hits.append(
                    SemanticSearchHitDTO(
                        item_id=str(row["item_id"]),
                        item_version_id=str(row["item_version_id"]),
                        chunk_id=str(row["id"]),
                        chunk_index=int(row["chunk_index"]),
                        title=str(row.get("item_title") or payload.get("title") or ""),
                        snippet=text[:240],
                        score=round(float(h.score), 4),
                    )
                )
            else:
                dedup_key = (item_id, cidx)
                if dedup_key in seen_items:
                    continue
                seen_items.add(dedup_key)
                hits.append(
                    SemanticSearchHitDTO(
                        item_id=item_id,
                        item_version_id=vid or None,
                        chunk_id=cid,
                        chunk_index=cidx,
                        title=str(payload.get("title") or ""),
                        snippet=str(payload.get("summary") or "")[:240],
                        score=round(float(h.score), 4),
                    )
                )

        return SemanticSearchResponse(hits=hits)

    @fastapi_app.post(
        "/internal/v1/audio/transcribe",
        response_model=AudioTranscriptionResult,
        dependencies=[Depends(verify_internal_service_token)],
        tags=["Internal Audio"],
    )
    async def transcribe_audio(
        request: Request,
        file: UploadFile = File(...),
        language: str | None = Form(default=None),
        prompt: str | None = Form(default=None),
    ) -> AudioTranscriptionResult:
        active_cfg: Settings = getattr(request.app.state, "settings", None) or get_settings()
        if not active_cfg.AI_ENABLED:
            await file.close()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="AI service is currently disabled.",
            )

        provider = getattr(request.app.state, "model_provider", None)
        if provider is None or not hasattr(provider, "transcribe_audio"):
            await file.close()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Speech transcription provider is not initialized.",
            )

        max_bytes = active_cfg.MAX_AUDIO_UPLOAD_BYTES
        chunks: list[bytes] = []
        total_read = 0
        try:
            while total_read <= max_bytes:
                chunk = await file.read(min(64 * 1024, max_bytes + 1 - total_read))
                if not chunk:
                    break
                chunks.append(chunk)
                total_read += len(chunk)
        finally:
            await file.close()

        if total_read > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Audio upload exceeds maximum allowed size of {max_bytes} bytes.",
            )

        audio_bytes = b"".join(chunks)
        if not audio_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded audio file is empty.",
            )

        detected_mime = _detect_audio_content_type(audio_bytes)
        if detected_mime is None:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="Unsupported audio format.",
            )

        raw_content_type = (file.content_type or "").strip()
        resolved_content_type = (
            detected_mime
            if not raw_content_type or raw_content_type == "application/octet-stream"
            else raw_content_type
        )
        resolved_filename = (file.filename or "").strip() or "audio"

        try:
            result = await provider.transcribe_audio(
                audio_bytes,
                filename=resolved_filename,
                content_type=resolved_content_type,
                language=language,
                prompt=prompt,
                model=active_cfg.ASR_MODEL,
            )
        except NvidiaAuthError as exc:
            logger.warning(
                "ASR transcription authentication failure (%s, status=%s)",
                type(exc).__name__,
                exc.status_code,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Speech transcription provider is unavailable.",
            ) from exc
        except NvidiaRateLimitError as exc:
            logger.warning("ASR transcription rate limited (status=%s)", exc.status_code)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Speech transcription rate limit exceeded.",
            ) from exc
        except NvidiaUpstreamError as exc:
            logger.warning(
                "ASR transcription upstream error (%s, status=%s)",
                type(exc).__name__,
                exc.status_code,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Speech transcription upstream request failed.",
            ) from exc
        except NvidiaProviderError as exc:
            logger.warning(
                "ASR transcription provider error (%s, status=%s)",
                type(exc).__name__,
                exc.status_code,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Speech transcription failed.",
            ) from exc

        return AudioTranscriptionResult(
            text=result.text,
            language=result.language,
            model=result.model,
            duration_seconds=result.duration_seconds,
        )

    return fastapi_app


app = create_app()
