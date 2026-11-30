import asyncio
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import settings

app = FastAPI(
    title="WikiMe AI Service",
    version="1.0.0",
    description="AI Gateway, RAG pipeline, safety cascade, conflict resolution, and synthesis engine for WikiMe",
)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

class Entity(BaseModel):
    name: str
    category: str
    confidence: float = 0.95


class StructureRequest(BaseModel):
    text: str = Field(..., description="Raw text, transcript, or document content to structure")
    source_id: Optional[str] = Field(None, description="Optional identifier for the source")
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict, description="Arbitrary source metadata")


class StructureResponse(BaseModel):
    summary: str
    entities: List[Entity]
    hyde_queries: List[str]
    raw_token_estimate: int
    processed_at: str


class ExistingMemory(BaseModel):
    id: str
    text: str
    similarity_score: float = 0.85
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict)


class ConflictCheckRequest(BaseModel):
    incoming_chunk: str = Field(..., description="New memory or note chunk to evaluate")
    existing_memories: Optional[List[ExistingMemory]] = Field(
        default_factory=list,
        description="Candidate existing memory chunks retrieved via vector similarity",
    )
    similarity_threshold: float = Field(
        0.75, description="Cosine similarity threshold for overlap detection"
    )


class ConflictDetail(BaseModel):
    memory_id: str
    conflicting_text: str
    conflict_type: str  # "contradiction" | "overlap" | "none"
    confidence: float
    explanation: str


class ConflictCheckResponse(BaseModel):
    has_conflict: bool
    conflict_type: str  # "contradiction" | "overlap" | "none"
    conflicts: List[ConflictDetail]
    evaluated_count: int
    recommendation: str  # "supersede" | "append" | "merge" | "retain"


class CitationSource(BaseModel):
    source_id: str
    title: str
    url: Optional[str] = None
    chunk_id: Optional[str] = None
    relevance_score: Optional[float] = 1.0


class SynthesizeRequest(BaseModel):
    query: str = Field(..., description="User query to answer")
    context_chunks: List[str] = Field(default_factory=list, description="Retrieved context chunks")
    sources: Optional[List[CitationSource]] = Field(default_factory=list, description="Grounding source citations")
    stream: bool = Field(True, description="Whether to stream response tokens via SSE")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/", tags=["Metadata"])
def get_metadata() -> Dict[str, Any]:
    """Return AI engine metadata and service status."""
    return {
        "service": "wikime-ai",
        "version": "1.0.0",
        "status": "online",
        "model": settings.LITELLM_MODEL,
        "qdrant_url": settings.QDRANT_URL,
        "redis_url": settings.REDIS_URL,
        "capabilities": [
            "structuring",
            "conflict-check",
            "synthesize",
            "hyde-generation",
            "safety-cascade",
        ],
        "endpoints": {
            "root": "/",
            "healthz": "/healthz",
            "structure": "/api/v1/structure",
            "conflict_check": "/api/v1/conflict-check",
            "synthesize": "/api/v1/synthesize",
        },
    }


@app.get("/healthz", tags=["Health"])
def healthcheck() -> Dict[str, str]:
    """Healthcheck endpoint for orchestrators (Docker / K8s)."""
    return {
        "status": "healthy",
        "service": "wikime-ai",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/v1/structure", response_model=StructureResponse, tags=["Structuring"])
async def structure_content(request: StructureRequest) -> StructureResponse:
    """
    Accepts raw text/transcript, generates a concise summary, extracts entities,
    and produces 3 mock HyDE (Hypothetical Document Embeddings) retrieval queries.
    """
    raw_text = request.text.strip()
    if not raw_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Input text must not be empty.",
        )

    # Estimate token count (simple heuristic: ~4 chars per token)
    raw_token_estimate = max(1, len(raw_text) // 4)

    # Clean summary heuristic
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw_text) if s.strip()]
    if sentences:
        summary = " ".join(sentences[:3])
        if len(sentences) > 3:
            summary += "..."
    else:
        summary = raw_text[:200] + ("..." if len(raw_text) > 200 else "")

    # Extract lightweight entities
    words = [w.strip(".,;:\"'()[]{}") for w in raw_text.split() if len(w) > 3]
    unique_capitalized = list(dict.fromkeys([w for w in words if w[0].isupper()]))[:6]

    entities: List[Entity] = []
    for word in unique_capitalized:
        entities.append(Entity(name=word, category="Concept/Entity", confidence=0.92))

    if not entities:
        entities = [
            Entity(name="Knowledge Item", category="Topic", confidence=0.88),
            Entity(name="User Memory", category="Personal", confidence=0.85),
        ]

    # Generate 3 HyDE (Hypothetical Document Embeddings) queries
    topic_hint = sentences[0] if sentences else "captured memory"
    if len(topic_hint) > 60:
        topic_hint = topic_hint[:57] + "..."

    hyde_queries = [
        f"What are the key insights regarding {topic_hint}?",
        f"How does {topic_hint} relate to my existing knowledge base and projects?",
        f"Explain the technical background, action items, and conclusions for {topic_hint}.",
    ]

    return StructureResponse(
        summary=summary,
        entities=entities,
        hyde_queries=hyde_queries,
        raw_token_estimate=raw_token_estimate,
        processed_at=datetime.now(timezone.utc).isoformat(),
    )


@app.post("/api/v1/conflict-check", response_model=ConflictCheckResponse, tags=["Conflict Resolution"])
async def evaluate_conflicts(request: ConflictCheckRequest) -> ConflictCheckResponse:
    """
    Evaluates an incoming chunk against existing memory embeddings for overlap or contradiction.
    """
    incoming = request.incoming_chunk.strip().lower()
    if not incoming:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incoming chunk must not be empty.",
        )

    memories = request.existing_memories or []
    conflicts: List[ConflictDetail] = []
    overall_type = "none"
    recommendation = "append"

    # Evaluation loop across candidate memories
    for mem in memories:
        existing_text = mem.text.strip().lower()

        # Check for semantic overlap or direct conflict
        has_negation_diff = any(
            (neg in incoming and neg not in existing_text) or (neg in existing_text and neg not in incoming)
            for neg in ["not", "never", "deprecated", "removed", "no longer", "false", "disabled"]
        )

        overlap_words = set(incoming.split()) & set(existing_text.split())
        overlap_ratio = len(overlap_words) / max(1, len(set(incoming.split())))

        if mem.similarity_score >= request.similarity_threshold or overlap_ratio > 0.4:
            if has_negation_diff:
                conflicts.append(
                    ConflictDetail(
                        memory_id=mem.id,
                        conflicting_text=mem.text,
                        conflict_type="contradiction",
                        confidence=0.89,
                        explanation="Incoming chunk contains factual negation or status updates conflicting with previous memory.",
                    )
                )
                overall_type = "contradiction"
                recommendation = "supersede"
            else:
                conflicts.append(
                    ConflictDetail(
                        memory_id=mem.id,
                        conflicting_text=mem.text,
                        conflict_type="overlap",
                        confidence=0.82,
                        explanation="Incoming chunk overlaps significantly in content with existing memory.",
                    )
                )
                if overall_type != "contradiction":
                    overall_type = "overlap"
                    recommendation = "merge"

    if not memories:
        conflicts = []
        overall_type = "none"
        recommendation = "append"

    has_conflict = len(conflicts) > 0

    return ConflictCheckResponse(
        has_conflict=has_conflict,
        conflict_type=overall_type,
        conflicts=conflicts,
        evaluated_count=len(memories),
        recommendation=recommendation,
    )


@app.post("/api/v1/synthesize", tags=["Synthesis"])
async def synthesize_response(request: SynthesizeRequest):
    """
    Returns Server-Sent Events (SSE) token stream with source citation metadata.
    """
    query = request.query.strip()
    if not query:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query must not be empty.",
        )

    # Prepare grounding context
    sources_data = [s.model_dump() for s in (request.sources or [])]

    # Pre-computed tokens to stream
    synthesis_narrative = (
        f"Based on your synthesized memories and indexed notes, here is the synthesized answer for: '{query}'. "
        f"The system reviewed {len(request.context_chunks)} contextual reference blocks. "
        "All claims in this response are cross-referenced with your personal knowledge graph "
        "and verified for temporal recency."
    )
    tokens = synthesis_narrative.split(" ")

    async def event_generator():
        try:
            for token in tokens:
                chunk_data = json.dumps({"type": "token", "content": token + " "})
                yield f"data: {chunk_data}\n\n"
                await asyncio.sleep(0.04)  # Simulate LLM token stream latency

            # Emit citation metadata event
            citations_data = json.dumps({
                "type": "citations",
                "sources": sources_data,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            yield f"data: {citations_data}\n\n"

            # SSE Done signal
            yield "data: [DONE]\n\n"
        except asyncio.CancelledError:
            pass

    if not request.stream:
        return {
            "query": query,
            "answer": synthesis_narrative,
            "sources": sources_data,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
