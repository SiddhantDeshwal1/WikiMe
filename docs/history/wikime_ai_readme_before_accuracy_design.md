# Historical AI README

Superseded by the [current AI entry point](../../services/wikime-ai/README.md) and [approved target](../architecture/text-knowledge-design.md). This archived description includes inactive LiteLLM/HyDE/Jev assumptions and is not a current API contract.

# WikiMe AI Service (`wikime-ai`)

`wikime-ai` is the dedicated intelligence gateway, RAG pipeline, safety cascade, and synthesis engine for the WikiMe personal knowledge ecosystem.

It decouples heavy AI inference, embedding generation, semantic conflict resolution, and streaming response synthesis from synchronous application gateways.

---

## Architectural Role & Boundaries

```
[ wikime-web ] (Next.js Client)
       |
       | (REST / SSE via wikime-backend)
       v
[ wikime-backend ] (FastAPI Orchestrator)
       |
       | (Internal HTTP / SSE on Port 8080)
       v
[ wikime-ai ] (AI Gateway & Synthesis Engine)
       +---> LiteLLM / Fast SLMs / Frontier LLMs
       +---> Qdrant Vector Store (Embeddings & HyDE)
       +---> Redis (Semantic Cache & Queue)
```

### Core Responsibilities
- **AI Routing & Complexity Gating**: Dynamically classifies query intent and complexity to route requests to Fast SLMs (for sub-50ms structuring) or Frontier LLMs (for complex multi-hop synthesis).
- **Multi-Tier Safety Cascade**: Evaluates ingress prompts against prompt injection attacks (e.g., Prompt Guard) and applies content moderation filters (e.g., Llama Guard) before executing downstream inference.
- **Document Structuring & HyDE Generation**: Ingests raw text and video transcripts, generating concise summaries, structured entities, and 3 Hypothetical Document Embedding (HyDE) queries for vector retrieval.
- **Conflict Evaluation Engine**: Analyzes incoming notes and memory chunks against candidate vector memories, identifying semantic overlap and factual contradictions, recommending resolution policies (`supersede`, `merge`, or `append`).
- **Streaming Grounded Synthesis**: Streams token responses over Server-Sent Events (SSE) while attaching source citations for traceable, hallucination-resistant answers.

---

## API Endpoints

### 1. Engine Metadata
- **Route**: `GET /`
- **Description**: Returns engine capabilities, active model configuration, and datastore URLs.

### 2. Healthcheck
- **Route**: `GET /healthz`
- **Description**: Returns `{"status": "healthy", "service": "wikime-ai"}` for container orchestrators and readiness probes.

### 3. Memory Structuring
- **Route**: `POST /api/v1/structure`
- **Request Body**:
  ```json
  {
    "text": "PostgreSQL 16 introduced bidirectional logical replication. In our cluster we need to enable wal_level=logical.",
    "source_id": "note-101",
    "metadata": {"tag": "database"}
  }
  ```
- **Response**:
  ```json
  {
    "summary": "PostgreSQL 16 introduced bidirectional logical replication...",
    "entities": [
      {"name": "PostgreSQL", "category": "Concept/Entity", "confidence": 0.92}
    ],
    "hyde_queries": [
      "What are the key insights regarding PostgreSQL 16 introduced bidirectional logical replication...?",
      "How does PostgreSQL 16 relate to my existing knowledge base and projects?",
      "Explain the technical background, action items, and conclusions for PostgreSQL 16..."
    ],
    "raw_token_estimate": 24,
    "processed_at": "2026-11-30T20:13:00Z"
  }
  ```

### 4. Conflict Evaluation
- **Route**: `POST /api/v1/conflict-check`
- **Description**: Compares incoming information against existing memory chunks to detect contradictions or duplication.
- **Request Body**:
  ```json
  {
    "incoming_chunk": "We deprecated Redis for caching and migrated to Dragonfly.",
    "existing_memories": [
      {
        "id": "mem-01",
        "text": "Redis is currently active on port 6379 for caching.",
        "similarity_score": 0.88
      }
    ],
    "similarity_threshold": 0.75
  }
  ```
- **Response**:
  ```json
  {
    "has_conflict": true,
    "conflict_type": "contradiction",
    "conflicts": [
      {
        "memory_id": "mem-01",
        "conflicting_text": "Redis is currently active on port 6379 for caching.",
        "conflict_type": "contradiction",
        "confidence": 0.89,
        "explanation": "Incoming chunk contains factual negation or status updates conflicting with previous memory."
      }
    ],
    "evaluated_count": 1,
    "recommendation": "supersede"
  }
  ```

### 5. Streaming Synthesis
- **Route**: `POST /api/v1/synthesize`
- **Format**: `text/event-stream` (Server-Sent Events)
- **Request Body**:
  ```json
  {
    "query": "What is our database strategy?",
    "context_chunks": ["PostgreSQL 16 is used for relational data with logical replication."],
    "sources": [
      {
        "source_id": "doc-01",
        "title": "Database Architecture",
        "url": "https://wiki.internal/db"
      }
    ],
    "stream": true
  }
  ```
- **SSE Stream Output**:
  ```
  data: {"type": "token", "content": "Based "}
  data: {"type": "token", "content": "on "}
  ...
  data: {"type": "citations", "sources": [{"source_id": "doc-01", "title": "Database Architecture", ...}]}
  data: [DONE]
  ```

---

## Configuration & Environment Variables

| Variable | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `PORT` | `int` | `8080` | Port on which the FastAPI server listens |
| `REDIS_URL` | `str` | `redis://redis:6379/0` | Redis instance for semantic cache & task queue |
| `QDRANT_URL` | `str` | `http://qdrant:6333` | Vector database endpoint for memory retrieval |
| `LITELLM_MODEL` | `str` | `gpt-4o-mini` | Default model identifier for LiteLLM completion calls |

---

## Local Development & Docker

### Run Locally with Python Virtual Environment
```bash
cd services/wikime-ai
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

### Build & Run with Docker
```bash
docker build -t wikime-ai .
docker run -p 8080:8080 --env-file .env wikime-ai
```
