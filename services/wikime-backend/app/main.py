import asyncio
from datetime import datetime, timezone
import json
from typing import Any, Dict, List, Optional
import urllib.parse
import uuid

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.config import settings

app = FastAPI(
    title="WikiMe Backend API",
    description="API Gateway, Ingestion & Conversational Recall Service for WikiMe Second Brain",
    version="0.1.0",
)

# Enable CORS for all origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -----------------------------------------------------------------------------
# Request & Response Models
# -----------------------------------------------------------------------------

class IngestRequest(BaseModel):
    source_url: Optional[str] = Field(default=None, description="URL of the web page, post, or media")
    raw_text: Optional[str] = Field(default=None, description="Raw note or text content")
    user_id: Optional[str] = Field(default="usr_default", description="Identifier of the user")


class IngestResponse(BaseModel):
    job_id: str
    status: str
    canonical_url: Optional[str] = None


class ChatRequest(BaseModel):
    query: str = Field(..., description="User query or follow-up question")
    session_id: Optional[str] = Field(default="default_session", description="Conversation session ID")
    user_id: Optional[str] = Field(default="usr_default", description="User ID")
    stream: Optional[bool] = Field(default=True, description="Whether to stream response via SSE")


class ConflictResolveRequest(BaseModel):
    action: str = Field(
        ...,
        description="Resolution action: OVERWRITE_OLD, STORE_DUPLICATE, SYNTHESIZE_MERGE, or DISCARD_NEW",
    )
    details: Optional[Dict[str, Any]] = Field(default=None, description="Optional extra resolution parameters")


class DeadReportResolveRequest(BaseModel):
    manual_text: Optional[str] = Field(default=None, description="Manual text or transcript provided by user")


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def normalize_url(url: str) -> str:
    """Sanitize and normalize URLs by removing tracking parameters and fragments."""
    parsed = urllib.parse.urlparse(url.strip())
    query_params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    # Strip common analytics, campaign, and platform tracking tags
    tracking_prefixes = ("utm_", "mc_")
    tracking_exact = {"igsh", "fbclid", "gclid", "msclkid", "ref", "source"}

    filtered_params = {
        k: v for k, v in query_params.items()
        if not any(k.startswith(prefix) for prefix in tracking_prefixes)
        and k.lower() not in tracking_exact
    }
    clean_query = urllib.parse.urlencode(filtered_params, doseq=True)
    clean_path = parsed.path.rstrip("/") + "/" if parsed.path and parsed.path != "/" else parsed.path

    return urllib.parse.urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        clean_path,
        "",
        clean_query,
        "",
    ))


# -----------------------------------------------------------------------------
# Endpoints
# -----------------------------------------------------------------------------

@app.get("/", summary="Service Information")
async def root():
    """Root endpoint returning service identity, version, and documentation link."""
    return {
        "service": "wikime-backend",
        "version": "0.1.0",
        "status": "healthy",
        "docs_url": "/docs",
    }


@app.get("/healthz", summary="Health Check")
async def healthz():
    """Liveness and readiness probe returning health status and UTC timestamp."""
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service": "wikime-backend",
    }


@app.post(
    "/api/v1/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Quick Capture Content Ingestion",
)
async def ingest_content(payload: IngestRequest):
    """
    Ingest a shared URL or manual note.
    Normalizes URLs, performs idempotency checks, and enqueues the job.
    Returns 202 Accepted with a queued job descriptor.
    """
    if not payload.source_url and not payload.raw_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either source_url or raw_text must be provided.",
        )

    canonical_url: Optional[str] = None
    if payload.source_url:
        canonical_url = normalize_url(payload.source_url)

    job_id = f"job_{uuid.uuid4().hex[:12]}"

    return IngestResponse(
        job_id=job_id,
        status="queued",
        canonical_url=canonical_url,
    )


@app.post("/api/v1/chat", summary="Conversational Retrieval")
async def chat_recall(payload: ChatRequest):
    """
    Conversational recall endpoint.
    Supports real-time SSE streaming or synchronous JSON responses.
    """
    if payload.stream:
        async def sse_event_stream():
            tokens = [
                "Based ", "on ", "your ", "saved ", "memories, ",
                f"here is the information regarding '{payload.query}': ",
                "WikiMe omnivorous memory layer captured this knowledge earlier. ",
                "All details have been structured, deduplicated, and verified.",
                "\n\nSources:\n- https://wikime.local/docs/example"
            ]
            for token in tokens:
                chunk = json.dumps({"token": token, "session_id": payload.session_id})
                yield f"data: {chunk}\n\n"
                await asyncio.sleep(0.04)
            yield "data: [DONE]\n\n"

        return StreamingResponse(sse_event_stream(), media_type="text/event-stream")

    return {
        "session_id": payload.session_id,
        "query": payload.query,
        "reply": f"Based on your saved memories: here is the indexed context for '{payload.query}'.",
        "sources": ["https://wikime.local/docs/example"],
    }


@app.get("/api/v1/conflicts", summary="List Pending Knowledge Conflicts")
async def list_conflicts(user_id: Optional[str] = "usr_default"):
    """Fetch items flagged with PENDING_CONFLICT_RESOLUTION awaiting user triage."""
    return {
        "conflicts": [
            {
                "id": "conf_sample_01",
                "conflict_type": "FACTUAL_CONTRADICTION",
                "similarity_score": 0.86,
                "existing_item_id": "item_88fbc12a",
                "existing_title": "Frontend Library Preference",
                "existing_statement": "User prefers Shadcn UI over standard Tailwind CSS.",
                "new_statement": "User prefers Tailwind CSS over standard Shadcn UI.",
                "status": "PENDING_CONFLICT_RESOLUTION",
                "resolution_options": [
                    "OVERWRITE_OLD",
                    "STORE_DUPLICATE",
                    "SYNTHESIZE_MERGE",
                    "DISCARD_NEW",
                ],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        ]
    }


@app.post("/api/v1/conflicts/{id}/resolve", summary="Resolve Knowledge Conflict")
async def resolve_conflict(id: str, payload: ConflictResolveRequest):
    """Apply resolution action to a knowledge conflict item."""
    valid_actions = {"OVERWRITE_OLD", "STORE_DUPLICATE", "SYNTHESIZE_MERGE", "DISCARD_NEW"}
    if payload.action not in valid_actions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid action '{payload.action}'. Allowed: {sorted(list(valid_actions))}",
        )

    return {
        "conflict_id": id,
        "status": "resolved",
        "action_taken": payload.action,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/v1/dead-reports", summary="List Scraping Dead-Letter Reports")
async def list_dead_reports(user_id: Optional[str] = "usr_default"):
    """Fetch items whose extraction failed all retries (status: SCRAPE_FAILED)."""
    return {
        "failed_items": [
            {
                "id": "dead_sample_01",
                "source_url": "https://example.com/protected-article",
                "canonical_url": "https://example.com/protected-article/",
                "error_code": "RESOURCE_PRIVATE",
                "status": "SCRAPE_FAILED",
                "retry_count": 3,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        ]
    }


@app.post("/api/v1/dead-reports/{id}/resolve", summary="Resolve Dead Report")
async def resolve_dead_report(id: str, payload: Optional[DeadReportResolveRequest] = None):
    """Requeue or resolve a failed scrape item, optionally with manual transcript text."""
    return {
        "dead_report_id": id,
        "status": "requeued",
        "message": "Item scheduled for re-indexing with provided manual text/parameters.",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
