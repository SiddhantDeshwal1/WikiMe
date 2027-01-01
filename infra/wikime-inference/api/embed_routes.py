"""FastAPI application for Qwen3-Embedding-8B inference."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Callable, Union

from fastapi import Depends, FastAPI, HTTPException, Request, status

from api.auth import make_bearer_auth_dependency, resolve_request_id
from api.schemas import (
    EmbeddingDataItem,
    EmbeddingRequest,
    EmbeddingResponse,
    HealthResponse,
    TokenUsage,
)
from config import InferenceSettings
from inference.embedding import EmbeddingOutput, run_embedding_inference
from inference.model_loader import (
    EmbeddingModelBundle,
    LazyBundleHolder,
    clear_cuda_cache,
    is_oom_error,
    load_embedding_bundle,
    read_model_version,
)

logger = logging.getLogger("wikime_inference.embed")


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
    bundle_or_holder: Union[LazyBundleHolder[EmbeddingModelBundle], EmbeddingModelBundle, None],
    loader_fn: Callable[[], EmbeddingModelBundle] | None,
) -> LazyBundleHolder[EmbeddingModelBundle]:
    if isinstance(bundle_or_holder, LazyBundleHolder):
        return bundle_or_holder
    if bundle_or_holder is not None:
        return LazyBundleHolder(initial_bundle=bundle_or_holder)
    return LazyBundleHolder(loader=loader_fn or (lambda: load_embedding_bundle(cfg)))


def create_embed_app(
    cfg: InferenceSettings,
    bundle_or_holder: Union[
        LazyBundleHolder[EmbeddingModelBundle], EmbeddingModelBundle, None
    ] = None,
    *,
    embed_fn: Callable[..., EmbeddingOutput] | None = None,
    loader_fn: Callable[[], EmbeddingModelBundle] | None = None,
) -> FastAPI:
    """Create the FastAPI app serving /healthz and authenticated /v1/embeddings."""
    require_auth = make_bearer_auth_dependency(
        cfg.EMBEDDING_API_KEY,
        min_length=cfg.MIN_API_KEY_LENGTH,
        env_name="EMBEDDING_API_KEY",
    )
    holder = _as_holder(cfg, bundle_or_holder, loader_fn)
    infer_fn = embed_fn or run_embedding_inference
    infer_lock = asyncio.Lock()

    app = FastAPI(title="wikime-inference-embed", docs_url=None, redoc_url=None)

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
                cfg.EMBED_MODEL_DIR, cfg.DOWNLOAD_META_FILENAME, model_key="embed"
            )
        )
        return HealthResponse(
            service="embed",
            model=cfg.EMBED_MODEL_ID,
            model_loaded=bundle is not None,
            model_version=version,
        )

    @app.post(
        "/v1/embeddings",
        response_model=EmbeddingResponse,
        dependencies=[Depends(require_auth)],
    )
    async def create_embeddings(
        payload: EmbeddingRequest,
        request: Request,
    ) -> EmbeddingResponse:
        request_id = getattr(request.state, "request_id", resolve_request_id(None))
        started = time.perf_counter()

        if payload.model != cfg.EMBED_MODEL_ID:
            _log_request(
                request_id=request_id,
                endpoint="/v1/embeddings",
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

        texts = [payload.input] if isinstance(payload.input, str) else list(payload.input)
        batch_size = len(texts)
        if batch_size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="input must contain at least one text item.",
            )
        if batch_size > cfg.MAX_EMBED_CLIENT_BATCH_SIZE:
            _log_request(
                request_id=request_id,
                endpoint="/v1/embeddings",
                batch_size=batch_size,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Batch size exceeds maximum of {cfg.MAX_EMBED_CLIENT_BATCH_SIZE}.",
            )
        if any(not text.strip() for text in texts):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="input items must not be empty or whitespace-only.",
            )
        if sum(len(text) for text in texts) > cfg.MAX_EMBED_TOTAL_CHARS:
            _log_request(
                request_id=request_id,
                endpoint="/v1/embeddings",
                batch_size=batch_size,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Total input characters exceed maximum of {cfg.MAX_EMBED_TOTAL_CHARS}.",
            )

        dimensions = (
            cfg.DEFAULT_EMBEDDING_DIMENSIONS
            if payload.dimensions is None
            else payload.dimensions
        )
        if not (cfg.MIN_EMBEDDING_DIMENSIONS <= dimensions <= cfg.MAX_EMBEDDING_DIMENSIONS):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"dimensions must be between {cfg.MIN_EMBEDDING_DIMENSIONS} "
                    f"and {cfg.MAX_EMBEDDING_DIMENSIONS}."
                ),
            )

        def _execute() -> tuple[str, EmbeddingOutput]:
            bundle = holder.get_or_load()
            result = infer_fn(
                bundle,
                texts,
                input_type=payload.input_type,
                instruction=payload.instruction,
                dimensions=dimensions,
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
                endpoint="/v1/embeddings",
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
                    endpoint="/v1/embeddings",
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
                endpoint="/v1/embeddings",
                batch_size=batch_size,
                token_count=0,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                peak_vram_mb=0.0,
                http_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Embedding inference failed.",
            ) from None

        _log_request(
            request_id=request_id,
            endpoint="/v1/embeddings",
            batch_size=batch_size,
            token_count=output.prompt_tokens,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            peak_vram_mb=output.peak_vram_mb,
            http_status=status.HTTP_200_OK,
        )
        return EmbeddingResponse(
            model=cfg.EMBED_MODEL_ID,
            model_version=model_version,
            data=[
                EmbeddingDataItem(index=idx, embedding=vec)
                for idx, vec in enumerate(output.embeddings)
            ],
            usage=TokenUsage(
                prompt_tokens=output.prompt_tokens,
                total_tokens=output.prompt_tokens,
            ),
            request_id=request_id,
        )

    return app
