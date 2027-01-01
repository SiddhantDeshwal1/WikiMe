"""FastAPI application for Qwen3-Reranker-4B inference and pre-warming."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Callable, Union

from fastapi import Depends, FastAPI, HTTPException, Request, status

from api.auth import make_bearer_auth_dependency, resolve_request_id
from api.schemas import (
    HealthResponse,
    RerankDocument,
    RerankRequest,
    RerankResponse,
    RerankResultItem,
    TokenUsage,
    WarmResponse,
)
from config import InferenceSettings
from inference.model_loader import (
    LazyBundleHolder,
    RerankModelBundle,
    clear_cuda_cache,
    get_vram_allocated_mb,
    is_oom_error,
    load_rerank_bundle,
    read_model_version,
)
from inference.rerank import RerankOutput, run_rerank_inference

logger = logging.getLogger("wikime_inference.rerank")


def _log_request(
    *,
    request_id: str,
    endpoint: str,
    batch_size: int,
    token_count: int,
    latency_ms: float,
    peak_vram_mb: float,
    http_status: int,
) -> None:
    logger.info(
        json.dumps(
            {
                "request_id": request_id,
                "endpoint": endpoint,
                "batch_size": batch_size,
                "token_count": token_count,
                "latency_ms": round(latency_ms, 2),
                "peak_vram_mb": round(peak_vram_mb, 2),
                "status": http_status,
            },
            sort_keys=True,
        )
    )


def _as_holder(
    cfg: InferenceSettings,
    bundle_or_holder: Union[LazyBundleHolder[RerankModelBundle], RerankModelBundle, None],
    loader_fn: Callable[[], RerankModelBundle] | None,
) -> LazyBundleHolder[RerankModelBundle]:
    if isinstance(bundle_or_holder, LazyBundleHolder):
        return bundle_or_holder
    if bundle_or_holder is not None:
        return LazyBundleHolder(initial_bundle=bundle_or_holder)
    return LazyBundleHolder(loader=loader_fn or (lambda: load_rerank_bundle(cfg)))


def create_rerank_app(
    cfg: InferenceSettings,
    bundle_or_holder: Union[
        LazyBundleHolder[RerankModelBundle], RerankModelBundle, None
    ] = None,
    *,
    rerank_fn: Callable[..., RerankOutput] | None = None,
    loader_fn: Callable[[], RerankModelBundle] | None = None,
    vram_fn: Callable[[], float] | None = None,
) -> FastAPI:
    """Create the FastAPI app serving /healthz, /warm, and /v1/rerank."""
    require_auth = make_bearer_auth_dependency(
        cfg.RERANK_API_KEY,
        min_length=cfg.MIN_API_KEY_LENGTH,
        env_name="RERANK_API_KEY",
    )
    holder = _as_holder(cfg, bundle_or_holder, loader_fn)
    infer_fn = rerank_fn or run_rerank_inference
    read_vram = vram_fn or get_vram_allocated_mb
    infer_lock = asyncio.Lock()

    app = FastAPI(title="wikime-inference-rerank", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request_id = resolve_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        bundle = holder.peek()
        version = (
            bundle.model_version
            if bundle is not None
            else read_model_version(
                cfg.RERANK_MODEL_DIR, cfg.DOWNLOAD_META_FILENAME, model_key="rerank"
            )
        )
        return HealthResponse(
            service="rerank",
            model=cfg.RERANK_MODEL_ID,
            model_loaded=bundle is not None,
            model_version=version,
        )

    @app.post(
        "/warm",
        response_model=WarmResponse,
        dependencies=[Depends(require_auth)],
    )
    async def warm(request: Request) -> WarmResponse:
        request_id = getattr(request.state, "request_id", resolve_request_id(None))
        started = time.perf_counter()
        try:
            async with infer_lock:
                bundle = await asyncio.to_thread(holder.get_or_load)
            vram_mb = float(read_vram())
        except Exception as exc:
            http_status = (
                status.HTTP_503_SERVICE_UNAVAILABLE
                if is_oom_error(exc)
                else status.HTTP_500_INTERNAL_SERVER_ERROR
            )
            if is_oom_error(exc):
                clear_cuda_cache()
            _log_request(
                request_id=request_id,
                endpoint="/warm",
                batch_size=0,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=http_status,
            )
            raise HTTPException(
                status_code=http_status,
                detail="Failed to initialize rerank model.",
                headers={"Retry-After": "5"} if http_status == 503 else None,
            ) from None

        _log_request(
            request_id=request_id,
            endpoint="/warm",
            batch_size=0,
            token_count=0,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            peak_vram_mb=vram_mb,
            http_status=status.HTTP_200_OK,
        )
        return WarmResponse(
            model=cfg.RERANK_MODEL_ID,
            model_version=bundle.model_version,
            vram_allocated_mb=vram_mb,
            request_id=request_id,
        )

    @app.post(
        "/v1/rerank",
        response_model=RerankResponse,
        dependencies=[Depends(require_auth)],
    )
    async def rerank(payload: RerankRequest, request: Request) -> RerankResponse:
        request_id = getattr(request.state, "request_id", resolve_request_id(None))
        started = time.perf_counter()

        if payload.model != cfg.RERANK_MODEL_ID:
            _log_request(
                request_id=request_id,
                endpoint="/v1/rerank",
                batch_size=0,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=status.HTTP_400_BAD_REQUEST,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Requested model is not served by this endpoint.",
            )

        if not payload.query.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="query must not be empty or whitespace-only.",
            )

        batch_size = len(payload.documents)
        if batch_size > cfg.MAX_RERANK_CANDIDATES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Candidate count exceeds maximum of {cfg.MAX_RERANK_CANDIDATES}.",
            )

        normalized_docs: list[tuple[str | None, str]] = []
        total_chars = len(payload.query)
        for item in payload.documents:
            if isinstance(item, RerankDocument):
                doc_id, text = item.id, item.text
            else:
                doc_id, text = None, item
            if not text.strip():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="documents must not contain empty or whitespace-only text.",
                )
            total_chars += len(text)
            normalized_docs.append((doc_id, text))

        if total_chars > cfg.MAX_RERANK_TOTAL_CHARS:
            _log_request(
                request_id=request_id,
                endpoint="/v1/rerank",
                batch_size=batch_size,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Total query and document characters exceed maximum of {cfg.MAX_RERANK_TOTAL_CHARS}.",
            )

        def _execute() -> tuple[str, RerankOutput]:
            bundle = holder.get_or_load()
            result = infer_fn(
                bundle,
                payload.query,
                normalized_docs,
                instruction=payload.instruction,
                top_n=payload.top_n,
                truncate=payload.truncate,
                cfg=cfg,
            )
            return bundle.model_version, result

        try:
            async with infer_lock:
                model_version, output = await asyncio.to_thread(_execute)
        except ValueError as exc:
            _log_request(
                request_id=request_id,
                endpoint="/v1/rerank",
                batch_size=batch_size,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=status.HTTP_400_BAD_REQUEST,
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
        except Exception as exc:
            if is_oom_error(exc):
                clear_cuda_cache()
                _log_request(
                    request_id=request_id,
                    endpoint="/v1/rerank",
                    batch_size=batch_size,
                    token_count=0,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    peak_vram_mb=0.0,
                    http_status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Inference temporarily unavailable due to memory pressure.",
                    headers={"Retry-After": "5"},
                ) from None
            _log_request(
                request_id=request_id,
                endpoint="/v1/rerank",
                batch_size=batch_size,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Rerank inference failed.",
            ) from None

        _log_request(
            request_id=request_id,
            endpoint="/v1/rerank",
            batch_size=batch_size,
            token_count=output.prompt_tokens,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            peak_vram_mb=output.peak_vram_mb,
            http_status=status.HTTP_200_OK,
        )
        return RerankResponse(
            model=cfg.RERANK_MODEL_ID,
            model_version=model_version,
            scoring_method=cfg.SCORING_METHOD,
            results=[
                RerankResultItem(
                    index=item.index,
                    document_id=item.document_id,
                    raw_score=item.raw_score,
                    probability=item.probability,
                )
                for item in output.results
            ],
            usage=TokenUsage(
                prompt_tokens=output.prompt_tokens,
                total_tokens=output.prompt_tokens,
            ),
            request_id=request_id,
        )

    return app
