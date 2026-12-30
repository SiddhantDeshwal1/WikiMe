"""Service runtime component builder and FastAPI lifespan factory."""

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

from app.composition.assistant import build_assistant_pipeline

logger = logging.getLogger("app.main")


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
        active_score_format = str(
            getattr(model_provider, "score_format", cfg.RERANK_SCORE_FORMAT)
        )
        calibrated_threshold, threshold_source = load_calibrated_rerank_threshold(
            expected_model_id=cfg.RERANK_MODEL,
            expected_score_format=active_score_format,
        )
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
    assistant_pipeline: KnowledgeAssistantPipeline | None = None
    if (
        cfg.ASSISTANT_PIPELINE_ENABLED
        and pg_pool is not None
        and vector_store is not None
        and model_provider is not None
    ):
        assistant_pipeline = build_assistant_pipeline(
            cfg=cfg,
            pg_pool=pg_pool,
            vector_store=vector_store,
            model_provider=model_provider,
        )
    return {
        "memory_repo": memory_repo,
        "evidence_repo": evidence_repo,
        "rag_pipeline": rag_pipeline,
        "v2_pipeline": v2_pipeline,
        "knowledge_first_retriever": knowledge_first_retriever,
        "conflict_evaluator": conflict_evaluator,
        "assistant_pipeline": assistant_pipeline,
    }


def _create_lifespan(
    cfg_override: Settings | None = None,
    *,
    pool_creator: Callable[..., Any] | None = None,
    pool_closer: Callable[..., Any] | None = None,
):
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
                pg_pool = await (pool_creator or create_pool)(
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
        if getattr(fastapi_app.state, "assistant_pipeline", None) is None:
            fastapi_app.state.assistant_pipeline = components["assistant_pipeline"]

        try:
            yield
        finally:
            if owns_provider and model_provider is not None:
                await model_provider.aclose()
            if owns_vector_store and vector_store is not None and hasattr(vector_store, "close"):
                await vector_store.close()
            if owns_pool and pg_pool is not None:
                await (pool_closer or close_pool)(pg_pool)

    return lifespan
