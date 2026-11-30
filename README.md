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
    Client["Web Client (wikime-web)\nNext.js · Tailwind CSS"]
    
    subgraph Gateway ["Edge & Orchestration (wikime-backend)"]
        APIGW["FastAPI API Gateway\nJWT Auth · URL Sanitizer · Idempotency"]
        Broker["Redis Engine\nJob Queues · RediSearch Semantic Cache"]
    end
    
    subgraph AIService ["AI & Safety Engine (wikime-ai)"]
        Safety["Safety Cascade\nPrompt Guard · Llama Guard 3 · Presidio PII"]
        Reasoning["RAG Pipeline\nHyDE · Jev Relevance Filter · Dynamic Router"]
        Models["Model Orchestration\nFast SLMs (Groq/vLLM) & Frontier Models"]
    end
    
    subgraph Storage ["Unified Storage Layer (wikime-db)"]
        QdrantDB[("Qdrant\nParent-Child Vectors & HNSW")]
        PostgresDB[("PostgreSQL\nMetadata & SHA-256 Audit Log")]
    end

    Client -->|REST & SSE Stream| APIGW
    APIGW --> Broker
    APIGW --> AIService
    AIService --> Storage
    APIGW --> Storage
```

### Core Technologies & Frameworks

- **Frontend (`wikime-web`)**:
  - **Framework**: **Next.js** (React) with **Tailwind CSS**.
  - **Features**: Real-time Server-Sent Events (SSE) token streaming, markdown and LaTeX math rendering, syntax-highlighted code blocks, and an interactive conflict resolution drawer.

- **Backend & Gateway (`wikime-backend`)**:
  - **Framework**: **FastAPI** (Python asynchronous ASGI).
  - **Responsibilities**: Request routing, rate-limiting, JWT authentication, URL sanitization (tracking parameter stripping), idempotency checks, and conversational session management.

- **Message Broker & Caching (`Redis Stack`)**:
  - **Job Queues**: Decouples incoming requests from background extraction workers.
  - **Semantic Query Cache**: Sub-15ms cached question-answering powered by RediSearch vector indexes, featuring instant $O(1)$ reverse-dependency cache invalidation on memory edits.
  - **Session Memory**: Fast sliding-window context store for conversational chat turns.

- **Vector & Relational Storage (`wikime-db`)**:
  - **Vector Database**: **Qdrant** executing HNSW semantic search over hierarchical Parent-Child embeddings (linking summary, text chunk, and HyDE vectors to unified parent documents) with strict multi-tenant access control filters.
  - **Relational Database**: **PostgreSQL** managing user workspaces, tenancy schemas, and append-only cryptographic (SHA-256 chained) audit logs.

- **AI & Safety Pipeline (`wikime-ai`)**:
  - **AI Gateway & Routing**: LiteLLM proxy coordinating dynamic complexity routing between ultra-fast SLMs (Meta Llama 3.1 via Groq / vLLM) for straightforward lookups and Frontier LLMs (Claude 3.5 Sonnet / GPT-4o) for complex multi-source reasoning.
  - **Enterprise Safety**: Multi-tier ingress and egress guardrails featuring Microsoft Presidio (PII redaction), Meta Prompt Guard, Llama Guard 3, and real-time streaming canary token scanners.
  - **Discriminative Filtering**: Candidate verification using TypeSafe AI Jev to eliminate irrelevant retrieval noise prior to synthesis.

---

## Workspace & Repository Structure

WikiMe utilizes a **single master monorepo** architecture housing all 4 microservices under `services/`, each running in its own isolated Docker container orchestrated via root `docker-compose.yml`:

| Service / Directory | Architectural Role | Stack & Container Port |
| :--- | :--- | :--- |
| `services/wikime-web` | Client Web Application | Next.js, React, Tailwind CSS (Port 3000) |
| `services/wikime-backend` | Synchronous Edge API Gateway & Broker | FastAPI, Redis, Python (Port 8000) |
| `services/wikime-ai` | RAG Reasoning, Safety & Synthesis Service | Python, LiteLLM, vLLM / Groq (Port 8080) |
| `services/wikime-db` | Database Migrations, Schemas & Initialization | Python, asyncpg, Qdrant Client (Migration Container) |
| `docs/` | System Specifications & Architectural Blueprints | Markdown, PlantUML |

---

## Project Status & Roadmap

To track active development, system specifications, and planned milestones (including multi-tenant RBAC, enterprise safety gates, and mobile share sheets), explore:

- [docs/PROGRESS.md](docs/PROGRESS.md) — Master implementation progress, task checklists, and architectural specifications.
- [docs/diagrams/high_level_design.puml](docs/diagrams/high_level_design.puml) — Complete multi-layer architecture diagram.
- [RULES.md](RULES.md) — Engineering rules and contribution guidelines.
