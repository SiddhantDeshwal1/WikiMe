# WikiMe

> **The Omnivorous Multimodal Second Brain**  
> Capture, structure, and recall what you consume across social media and the web — without the cognitive overload.

---

## What is WikiMe?

We consume vast amounts of fast-moving content every day — Instagram Reels, YouTube Shorts, TikToks, and technical blog posts. Most of it is forgotten within days. We frequently tap "Save" or "Bookmark" with the intention to revisit later, but items pile up into an unorganized graveyard of unseen content. When we actually need that information weeks or months later, finding it is virtually impossible.

**WikiMe acts as your external digital memory.** It turns passive scrolling into active, searchable knowledge. Instead of trying to remember every insight, recipe, code pattern, or workout routine, you simply share links or capture fleeting thoughts into WikiMe. The system digests, organizes, and retains the knowledge for you, allowing you to recall it effortlessly through a conversational AI assistant.

---

## How It Works

```mermaid
flowchart LR
    A["Capture\n(Share link or note)"] --> B["Scrape & Structure\n(Transcripts & HyDE)"]
    B --> C["Conflict Check\n(Detect contradictions)"]
    C --> D["Vector Store\n(Parent-Child indexing)"]
    D --> E["Conversational Recall\n(Grounded answers + sources)"]
```

### 1. Sub-Second Quick Capture
Share a URL or type a fleeting thought into the Quick Capture bar. WikiMe responds with an instant confirmation (< 200ms) and lets you get right back to what you were doing. There is no waiting for background processing to finish.

### 2. Zero-Video-Download Scraping & Structuring
WikiMe extracts transcripts, auto-generated captions, and clean article markdown directly. It never wastes device storage or bandwidth downloading raw video files. Extracted text is cleaned of sensitive personal information (PII), summarized into key insights, and augmented with synthetic search questions (HyDE).

### 3. Knowledge Conflict & Overlap Triage
What happens when a new article contradicts something you saved last month? Unlike traditional bookmark managers that blindly overwrite or duplicate data, WikiMe evaluates semantic similarity and factual contradiction. If collisions occur, it stages them for easy side-by-side reconciliation:
- **Overwrite**: Replace the old note with the new one.
- **Duplicate**: Keep both notes independently.
- **Merge**: Synthesize both sources into a consolidated record.
- **Discard**: Keep your existing note and drop the incoming one.

### 4. Hallucination-Free Conversational Recall
Chat with your personal knowledge base in natural language. WikiMe uses strict grounding: responses are synthesized exclusively from your verified saved memories, complete with direct clickable source citations. If you haven't saved information about a topic, it tells you honestly rather than making up answers.

---

## High-Level Technical Architecture

WikiMe is designed as a decoupled, multi-service architecture prioritizing low latency, data privacy, and verifiable retrieval.

```mermaid
flowchart TD
    Client["Browser / Web Client"] -->|HTTPS| Proxy["Reverse Proxy - Caddy or Nginx"]
    Proxy -->|UI| Web["1. wikime-web :3000\nNext.js Presentation Edge"]
    Proxy -->|"/api/v1/* REST & SSE"| APIGW["2. wikime-backend :8000\nFastAPI Gateway, Auth & Worker"]

    APIGW -->|"RESP3 :6379"| Broker[("6. redis-stack\nQueues, Sessions, Cache")]
    APIGW -->|"asyncpg :5432"| PostgresDB[("5. postgres\nCanonical State & Audit Log")]
    APIGW -->|"HTTP / gRPC :8080"| AIService["3. wikime-ai :8080\nRAG, Safety & Conflict Eval"]

    AIService -->|"gRPC / HTTP :6334/:6333"| QdrantDB[("7. qdrant\nParent-Child Vectors")]
    AIService -->|"RESP3 :6379"| Broker
    AIService -->|"HTTPS via LiteLLM"| LLMs["External LLMs - OpenAI / Groq"]

    Migrate["4. wikime-db-migrate\nOne-Shot DDL & Index Job"] -.->|"Migrations"| PostgresDB
    Migrate -.->|"Collections"| QdrantDB
    Migrate -.->|"RediSearch Index"| Broker
```

### Core Technologies & Frameworks

- **Frontend (`wikime-web`)**:
  - **Framework**: **Next.js** (React) with **Tailwind CSS**.
  - **Features**: Real-time Server-Sent Events (SSE) token streaming, markdown and LaTeX math rendering, syntax-highlighted code blocks, and an interactive conflict resolution drawer. **Never connects directly to databases or LLM providers.**

- **Backend & Gateway (`wikime-backend`)**:
  - **Framework**: **FastAPI** (Python asynchronous ASGI).
  - **Responsibilities**: Request routing, rate-limiting, JWT authentication & RBAC, URL sanitization (tracking parameter stripping), idempotency checks, ingestion worker orchestration, and conversational session management.

- **Message Broker & Caching (`redis-stack`)**:
  - **Job Queues**: Decouples incoming requests from background extraction workers (`media-ingestion-queue`, `dlq-failed-ingestion`).
  - **Semantic Query Cache**: Sub-15ms cached question-answering powered by RediSearch vector indexes (`idx:semantic_cache`), featuring instant $O(1)$ reverse-dependency cache invalidation (`ebrain:cache:dep:*`) on memory edits.
  - **Session Memory & PII Vault**: Sliding-window chat turns, JWT revocation blacklists, and AES-256-GCM reversible PII tokens.

- **Vector & Relational Storage (`wikime-db` + `postgres` + `qdrant`)**:
  - **`wikime-db` (Shared DAL + Migration Runner)**: Imported directly by `wikime-backend` and `wikime-ai` as a shared Python package (avoiding an extra HTTP CRUD hop), and executed as a one-shot migration container (`wikime-db-migrate`) on deploy.
  - **PostgreSQL 16 (`postgres`)**: **Single source of truth** for organizations, workspaces, users, RBAC memberships, saved items, conflicts, and append-only SHA-256 hash-chained audit logs.
  - **Qdrant (`qdrant`)**: **Derived HNSW vector index** storing hierarchical Parent-Child embeddings (`summary`, `chunk`, `hyde` vectors) with strict engine-level multi-tenant ACL filters. Can be deterministically rebuilt from PostgreSQL if needed.

- **AI & Safety Pipeline (`wikime-ai`)**:
  - **AI Gateway & Routing**: LiteLLM coordinating dynamic complexity routing between ultra-fast SLMs (Llama 3.1 via Groq / vLLM) for straightforward lookups and Frontier LLMs (Claude 3.5 Sonnet / GPT-4o) for complex multi-source reasoning.
  - **Enterprise Safety**: Multi-tier ingress and egress guardrails featuring Microsoft Presidio (PII redaction), Meta Prompt Guard, Llama Guard 3, and real-time streaming canary token scanners.
  - **Discriminative Filtering**: Candidate verification using TypeSafe AI Jev to eliminate irrelevant retrieval noise prior to synthesis.

---

## 7-Container Monorepo Topology

WikiMe utilizes a **single master monorepo** under `WikiMe/`, organizing application code under `services/` and running **7 isolated containers** (4 application/init services + 3 stateful datastore engines, no MongoDB or Elasticsearch required):

| # | Container / Path | Architectural Role | Stack & Port | Persistent State |
| :--- | :--- | :--- | :--- | :--- |
| **1** | `wikime-web` (`services/wikime-web`) | Client Web Application | Next.js, React, Tailwind CSS (`:3000`) | Stateless |
| **2** | `wikime-backend` (`services/wikime-backend`) | Edge API Gateway, Auth & Worker | FastAPI, asyncpg, Redis (`:8000`) | Stateless |
| **3** | `wikime-ai` (`services/wikime-ai`) | RAG Reasoning, Safety & Conflict Eval | Python, LiteLLM, Qdrant (`:8080`) | Stateless |
| **4** | `wikime-db` (`services/wikime-db`) | Shared Python DAL + One-Shot Migration Job | Python, asyncpg, Qdrant Client | Stateless (exits `0`) |
| **5** | `postgres` (Backing Store) | Canonical Relational System of Record | PostgreSQL 16 (`:5432`, internal) | `postgres_data` volume |
| **6** | `redis` (Backing Store) | Queues, Sessions, Cache & PII Vault | Redis Stack (`:6379`, internal) | `redis_data` volume |
| **7** | `qdrant` (Backing Store) | Derived Parent-Child Vector Store | Qdrant (`:6333/:6334`, internal) | `qdrant_data` volume |

---

## Deployment, CI/CD DB Isolation & Local Testing

### Zero-Impact CI/CD Deployments (Infra vs. App Split)
In production (e.g., an Oracle VPS behind Caddy/Nginx), stateful databases and stateless application services are strictly separated across two Docker Compose files sharing an external `wikime-net` bridge network:
- **`docker-compose.infra.yml` (Stateful DBs — Started Once):** Runs `postgres`, `redis`, and `qdrant` with named volumes (`postgres_data`, `redis_data`, `qdrant_data`), `127.0.0.1`-only port bindings, container `mem_limit` caps, log rotation, and Redis AOF (`--appendonly yes`) persistence.
- **`docker-compose.app.yml` (Stateless Services — Deployed on `git push`):** Runs `wikime-web`, `wikime-backend`, `wikime-ai`, and one-shot `wikime-db-migrate` connected via environment variables (`POSTGRES_URL`, `REDIS_URL`, `QDRANT_URL`).
- **Safe Rollouts:** CI/CD only rebuilds/restarts changed containers in `docker-compose.app.yml` and runs forward-only, expand-and-contract migrations—never touching `docker-compose.infra.yml` or running `docker compose down -v`.
- **Disaster Recovery:** Schedule automated daily off-VPS backups (`pg_dump`, Qdrant snapshots, Redis RDB) to Object Storage, and migrate `postgres` to a managed multi-AZ service (e.g., OCI PostgreSQL / Neon / RDS) as production SLAs grow.

### Local Development Workflow
- **Never clone raw production databases to laptops.** Instead, spin up local containers with [docker-compose.yml](docker-compose.yml), apply migrations, and load deterministic dev seed fixtures:
  ```bash
  docker compose up -d
  ```

---

## Project Status & Roadmap

To track active development, system specifications, and planned milestones (including multi-tenant RBAC, enterprise safety gates, and mobile share sheets), explore:

- [docs/PROGRESS.md](docs/PROGRESS.md) — Master implementation progress, task checklists, and architectural specifications.
- [docs/diagrams/high_level_design.puml](docs/diagrams/high_level_design.puml) — Complete multi-layer architecture diagram.
- [RULES.md](RULES.md) — Engineering rules and contribution guidelines.
