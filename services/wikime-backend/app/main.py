from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.auth.router import router as auth_router
from app.config import settings, validate_runtime_settings
from app.db import check_db_health, close_db_pool, init_db_pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate critical runtime settings and manage the PostgreSQL connection pool."""
    validate_runtime_settings(settings)
    await init_db_pool(settings.POSTGRES_URL)
    try:
        yield
    finally:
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
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Workspace-Id", "X-Org-Id"],
)

app.include_router(auth_router)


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
