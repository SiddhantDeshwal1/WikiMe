# WikiMe

## Approved text accuracy design

The [text knowledge design](docs/architecture/text-knowledge-design.md) and [system prompts](docs/architecture/text-knowledge-prompts.md) define the approved next iteration: immutable text, source-backed assertions, contextual hybrid retrieval, explicit corrections, and verified answers before display. **Runtime implementation is pending.** The workflow below describes the implemented v1 baseline; prompt grounding and attached citations alone are not guarantees of factual correctness. Reels and scraping remain outside this redesign.

> **Personal Second Brain & Grounded Knowledge Loop**  
> Upload, extract, review, and recall your documents and notes with strict source grounding and conflict checks.

---

## What is WikiMe?

Important insights get buried across scattered notes, PDFs, Markdown files, and Word documents. Searching by keyword alone misses context, while generic AI chats hallucinate answers that were never in your saved material.

**WikiMe acts as your verifiable external memory.** You capture notes or upload documents (`.txt`, `.md`, `.pdf`, `.docx`), review the extracted structure and any high-overlap conflicts before indexing, and query your workspace through a strictly grounded conversational assistant that cites exact saved passages—or tells you honestly when nothing was found.

---

## How It Works

```mermaid
flowchart LR
    A["Capture & Upload\n(Text, MD, PDF, DOCX)"] --> B["Extract & Structure\n(PostgreSQL Jobs + Nemotron)"]
    B --> C["Overlap & Conflict Review\n(User Confirms Before Indexing)"]
    C --> D["Hybrid Index\n(PG FTS + Qdrant 2048-dim)"]
    D --> E["Grounded Recall\n(Hybrid Search + Rerank + Citations)"]
```

### 1. Bounded Document & Note Ingestion (`202 Accepted`)
Paste text or upload up to 5 files (`.txt`, `.md`, `.pdf`, `.docx`, up to 10 MiB per file / 25 MiB total) via the unified composer or `/upload` command. `wikime-backend` streams uploads to the private `wikime_uploads_data` volume, validates magic bytes, enqueues a durable PostgreSQL job (`knowledge_jobs`), and returns `202 Accepted` (`"Upload received—processing."`).

### 2. Isolated Extraction & Review-Before-Index
`wikime-knowledge-worker` claims jobs via `FOR UPDATE SKIP LOCKED`, extracts text in isolated subprocesses, and structures title, summary, topics, entities, and claims using `wikime-ai` (NVIDIA Nemotron). Drafts move through `QUEUED -> EXTRACTING -> ANALYZING -> AWAITING_REVIEW` so you can edit the summary and inspect overlaps before confirming publication (`INDEXING -> INDEXED`, `"Saved and searchable"`).

### 3. Overlap Warnings & Conflict Resolution
Before indexing, WikiMe checks normalized SHA-256 hashes for exact duplicates and evaluates 2,048-dimensional embedding cosine similarity (`OverlapRuleEngine`):
- **`< 0.80`**: No overlap warning.
- **`0.80 .. 0.90`**: Non-blocking warning surfaced with similarity score.
- **`>= 0.90`**: Mandatory comparison & resolution (`CONFLICT_MODEL` claim comparison).
- **Exact normalized hash match**: Deterministic duplicate notice.

For mandatory conflicts (and pre-publish rechecks under a workspace advisory lock), you choose **Keep Both** (`KEEP_BOTH`), **Replace Existing** (`REPLACE_EXISTING`), **Merge** (`MERGE`, returning to review), or **Discard New** (`DISCARD_NEW`). *(v1 limitation: semantic contradictions below `0.90` embedding similarity may be missed.)*

### 4. Grounded Hybrid Recall & Citations
Chat queries execute parallel dense vector search in Qdrant (`limit=20`, 2,048-dim `wikime_memories_v1_2048`) and PostgreSQL Full-Text Search (`limit=20`, weighted `simple` + `english` `tsvector`), fuse candidates with Reciprocal Rank Fusion (RRF), rerank with `nvidia/nemotron-3.5-rerank-1b`, verify active ownership in PostgreSQL, and pass up to 8 passages (8,000-token budget) to `nvidia/nemotron-3.5-super-vl-120b-a12b`. If no saved evidence supports an answer, WikiMe responds: `"Nothing found in your saved knowledge."`

---

## High-Level Technical Architecture

WikiMe is a decoupled monorepo under `services/` deployed on `alpha-home-01` using rootless Podman behind Caddy.

```mermaid
flowchart TD
    Client["Browser / Web Client"] -->|HTTPS| Proxy["Caddy TLS Reverse Proxy"]
    Proxy -->|UI| Web["wikime-web :3000\nNext.js Presentation Edge"]
    Proxy -->|"/api/v1/* REST & SSE"| APIGW["wikime-backend :8000\nFastAPI Gateway & Upload Ingress"]

    APIGW -->|"asyncpg :5432"| PostgresDB[("wikime-postgres\nCanonical State, FTS & Jobs")]
    APIGW -->|"Private Volume"| Uploads[("wikime_uploads_data\nValidated Raw Uploads")]
    APIGW -->|"Internal HTTP :8080\n(X-Internal-Service-Token)"| AIService["wikime-ai :8080\nHybrid RAG, Rerank & Structuring"]

    Worker["wikime-knowledge-worker\nPG SKIP LOCKED Worker"] -->|"asyncpg :5432"| PostgresDB
    Worker -->|"Private Volume"| Uploads
    Worker -->|"Internal HTTP :8080"| AIService
    Worker -->|"HTTP :6333"| QdrantDB[("wikime-qdrant\n2048-dim Vectors")]

    Outbox["wikime-outbox-worker\nTransactional Email Worker"] -->|"asyncpg :5432"| PostgresDB

    AIService -->|"HTTP :6333"| QdrantDB
    AIService -->|"asyncpg :5432"| PostgresDB
    AIService -->|"HTTPS (Direct Adapter)"| NVIDIA["NVIDIA NIM API\nNemotron 3.5 Models"]

    Migrate["wikime-db-migrate\nOne-Shot DDL & Qdrant Setup"] -.->|"Migrations"| PostgresDB
    Migrate -.->|"2048-dim Collection"| QdrantDB
```

### Core Services & Technologies

- **Frontend (`wikime-web`)**: Next.js (App Router, React 19) + Tailwind CSS v4 presentation edge with SSE streaming (`useChatStream`), unified `/upload` & Upload mode composer, `IngestReviewCard` polling, conflict resolution, and memory/source management. Never connects directly to databases or AI providers.
- **Backend & Gateway (`wikime-backend`)**: FastAPI ASGI gateway handling JWT/OAuth/OTP auth, RBAC, streaming multipart uploads to `wikime_uploads_data`, draft/conflict/memory/conversation APIs, and `wikime-outbox-worker` (`app.auth.worker`) + `wikime-knowledge-worker` (`app.knowledge.worker`).
- **AI Service (`wikime-ai`)**: Internal HTTP microservice (`/internal/v1/*`, authenticated via `X-Internal-Service-Token`) providing direct NVIDIA HTTP adapters (pooled `httpx.AsyncClient` with `Semaphore(2)` and `Retry-After` backoff) for `nvidia/nemotron-3.5-super-vl-120b-a12b` (configurable per role: `STRUCTURE_MODEL`, `CONFLICT_MODEL`, `ANSWER_MODEL`), `nvidia/nemotron-3.5-embed-1b` (2,048-dim `EMBEDDING_MODEL`), and `nvidia/nemotron-3.5-rerank-1b` (`RERANK_MODEL`). *(LiteLLM, gRPC, Redis semantic cache, HyDE, and TypeSafe AI Jev are deferred for later evaluation.)*
- **Database & Vector Layer (`wikime-db` + `wikime-postgres` + `wikime-qdrant`)**:
  - `wikime_db` is an installable shared Python package (imported directly by `wikime-backend`, `wikime-knowledge-worker`, and `wikime-ai`) plus one-shot `wikime-db-migrate` (`migrate` and `seed-owner`).
  - **PostgreSQL 16 (`wikime-postgres`)**: Single source of truth for tenants, auth, `items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (weighted `simple`+`english` FTS), `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`, and `audit_logs`.
  - **Qdrant (`wikime-qdrant`)**: Derived 2,048-dim Cosine HNSW vector index (`wikime_memories_v1_2048`) with deterministic UUIDv5 point IDs and strict tenant/version payload filtering.

---

## Production & Local Topology

| Component / Path | Architectural Role | Runtime / Port | Persistent State |
| :--- | :--- | :--- | :--- |
| `wikime-web` (`services/wikime-web`) | Next.js Client Web App | `127.0.0.1:3001` (`:3000`) | Stateless |
| `wikime-backend` (`services/wikime-backend`) | FastAPI Edge Gateway & Auth | `127.0.0.1:8100` (`:8000`) | `wikime_uploads_data` volume |
| `wikime-outbox-worker` (`services/wikime-backend`) | Transactional Email Outbox Worker | Internal `wikime-net` | Stateless |
| `wikime-knowledge-worker` (`services/wikime-backend`) | Ingestion Extraction & Indexing Worker | Internal `wikime-net` | `wikime_uploads_data` volume |
| `wikime-ai` (`services/wikime-ai`) | Hybrid RAG, Rerank & Structuring API | Internal `wikime-net` (`:8080`) | Stateless |
| `wikime-db-migrate` (`services/wikime-db`) | Shared `wikime_db` DAL + One-Shot Migrator | One-shot (exits `0`) | Stateless |
| `wikime-postgres` (Backing Store) | Canonical Relational DB, FTS & Job Queue | Internal `wikime-net` (`:5432`) | `wikime_postgres_data` volume |
| `wikime-qdrant` (Backing Store) | Derived 2,048-dim Vector Store | Internal `wikime-net` (`:6333`) | `wikime_qdrant_data` volume |

### Local Development Workflow

Never clone raw production databases to laptops. Spin up local containers with [docker-compose.yml](docker-compose.yml):

```bash
docker compose up -d
```

---

## Documentation & Governance

- [docs/architecture/overview.md](docs/architecture/overview.md) — Platform architecture, active services, and OCI topology
- [docs/database/README.md](docs/database/README.md) — Datastore topology, migrations (`0001`–`0004`), and credential rules
- [docs/authentication/vault.md](docs/authentication/vault.md) — OCI Vault `alpha-vault-01` secret inventory & guardrails
- [docs/deployment/README.md](docs/deployment/README.md) — CI/CD dual-arch pipeline and `alpha-home-01` pull-deploy flow
- [docs/PROGRESS.md](docs/PROGRESS.md) — Master implementation progress and task checklists
- [RULES.md](RULES.md) — Engineering rules and contribution guidelines
