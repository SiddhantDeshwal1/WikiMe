# WikiMe Backend Service (`wikime-backend`)

The API Gateway, Request Router, and Conversational Recall backend for the WikiMe Omnivorous Multimodal Second Brain.

---

## 1. Responsibilities

`wikime-backend` acts as the primary API interface between client applications (web/mobile) and backend data/AI infrastructure:

- **Quick Capture Ingestion**: Accepts incoming shared URLs or manual notes, performs URL sanitization/normalization (stripping tracking query tags), executes fast idempotency checks, and enqueues jobs into the processing queue with `202 Accepted`.
- **Conversational Retrieval & Streaming**: Serves user chat queries, manages multi-turn conversation sessions in Redis, and streams grounded synthesized recall responses via Server-Sent Events (SSE).
- **Knowledge Conflict Triage**: Exposes endpoints to retrieve pending semantic conflict items (`status: PENDING_CONFLICT_RESOLUTION`) and commit user resolutions (`OVERWRITE_OLD`, `STORE_DUPLICATE`, `SYNTHESIZE_MERGE`, `DISCARD_NEW`).
- **Dead-Letter Report Management**: Exposes operational endpoints to inspect scraping failures (`status: SCRAPE_FAILED`) and accept manual transcript uploads to re-queue indexing.
- **Cross-Origin Resource Sharing (CORS)**: Configured to support web client interactions across environments.

---

## 2. API Endpoints

| Method | Path | Summary | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/` | Service Info | Returns service identity, version, and status |
| `GET` | `/healthz` | Health Probe | Returns `200 OK` liveness check with UTC timestamp |
| `POST` | `/api/v1/ingest` | Enqueue Ingestion | Normalizes URL and enqueues ingestion job (`202 Accepted`) |
| `POST` | `/api/v1/chat` | Conversational Recall | Streams responses via SSE (`text/event-stream`) or returns JSON |
| `GET` | `/api/v1/conflicts` | List Conflicts | Returns pending knowledge contradictions awaiting resolution |
| `POST` | `/api/v1/conflicts/{id}/resolve` | Resolve Conflict | Applies user decision to resolve conflicting knowledge claims |
| `GET` | `/api/v1/dead-reports` | List Dead Reports | Lists extraction failures routed to the DLQ |
| `POST` | `/api/v1/dead-reports/{id}/resolve` | Resolve Dead Report | Re-queues a failed scrape with optional manual transcript |

Interactive OpenAPI documentation is available locally at:
- **Swagger UI**: `http://localhost:8000/docs`
- **ReDoc**: `http://localhost:8000/redoc`

---

## 3. Configuration & Environment Variables

Settings are managed via Pydantic Settings (`app/config.py`) and can be configured through `.env` or container environment variables:

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `PORT` | `8000` | Port on which the FastAPI application listens |
| `POSTGRES_URL` | `postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime` | PostgreSQL database connection string |
| `REDIS_URL` | `redis://redis:6379/0` | Redis broker and session cache connection string |
| `QDRANT_URL` | `http://qdrant:6333` | Qdrant vector database URL |
| `AI_SERVICE_URL` | `http://wikime-ai:8080` | WikiMe AI structuring and synthesis service URL |

---

## 4. Directory Structure

```plaintext
services/wikime-backend/
├── app/
│   ├── __init__.py
│   ├── config.py         # Pydantic BaseSettings configuration
│   └── main.py           # FastAPI app, middleware & route definitions
├── .dockerignore         # Docker build ignore patterns
├── Dockerfile            # Container build specification (python:3.11-slim)
├── README.md             # Service documentation and run guide
└── requirements.txt      # Python runtime dependencies
```

---

## 5. Local Development & Run Guide

### Option A: Running with Docker

1. Build the container:
   ```bash
   docker build -t wikime-backend .
   ```

2. Run the container:
   ```bash
   docker run -p 8000:8000 --env-file .env wikime-backend
   ```

### Option B: Running Locally with Python Virtual Environment

1. Create and activate a Python 3.11+ virtual environment:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. Install dependencies:
   ```bash
   pip install --no-cache-dir -r requirements.txt
   ```

3. Launch development server:
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Verify health:
   ```bash
   curl http://localhost:8000/healthz
   ```
