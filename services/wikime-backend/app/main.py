from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.ai_client import close_ai_client, init_ai_client
from app.auth.deps import ApiError
from app.auth.router import router as auth_router
from app.auth.webhooks import router as webhook_router
from app.cache import close_cache, init_cache
from app.chat.router import router as chat_router
from app.config import settings, validate_runtime_settings
from app.db import check_db_health, close_db_pool, init_db_pool
from app.knowledge.router import router as knowledge_router
from app.knowledge.service import close_qdrant_store


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate critical runtime settings and manage DB, AI, Cache, and Qdrant pools."""
    validate_runtime_settings(settings)
    await init_db_pool(
        settings.POSTGRES_URL,
        min_size=0,
        max_size=10,
        max_inactive_connection_lifetime=60.0,
    )
    init_ai_client(settings)
    init_cache(settings)
    try:
        yield
    finally:
        await close_cache()
        await close_ai_client()
        await close_qdrant_store()
        await close_db_pool()


app = FastAPI(
    title="WikiMe Backend API",
    description="Authentication and Core Gateway Service for WikiMe",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Workspace-Id",
        "X-Org-Id",
        "Idempotency-Key",
        "X-Request-Id",
        "If-None-Match",
    ],
    expose_headers=["ETag"],
)


@app.exception_handler(ApiError)
async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
    """Render structured ApiError instances as flat JSON `{code, detail, ...}`."""
    content = {"code": exc.code, "detail": exc.detail, **exc.extra}
    return JSONResponse(
        status_code=exc.status_code,
        content=content,
        headers=exc.headers or None,
    )


app.include_router(auth_router)
app.include_router(webhook_router)
app.include_router(knowledge_router)
app.include_router(chat_router)


@app.get("/", summary="Service Information")
async def root():
    """Root endpoint returning minimal service identity and version."""
    return {
        "service": "wikime-backend",
        "version": "0.1.0",
        "status": "healthy",
    }


@app.get("/healthz", summary="Health Check")
async def healthz():
    """DB-free liveness probe confirming the backend process is responsive."""
    return {
        "status": "ok",
        "timestamp": datetime.now(UTC).isoformat(),
        "service": "wikime-backend",
    }


@app.get("/readyz", summary="Readiness Check")
async def readyz():
    """Readiness probe verifying PostgreSQL connectivity."""
    db_ok = await check_db_health()
    payload = {
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "unavailable",
        "timestamp": datetime.now(UTC).isoformat(),
        "service": "wikime-backend",
    }
    if not db_ok:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload,
        )
    return payload
