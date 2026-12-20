# WikiMe Platform Architecture Overview

## Text knowledge accuracy: approved target

The [canonical text design](text-knowledge-design.md) and [prompt contracts](text-knowledge-prompts.md) supersede older target descriptions. Preserve the services below: web owns review/display, backend owns auth and workflow, the worker owns durable processing, AI owns model calls, and the database package owns persistence/migrations. Target additions are immutable source revisions, evidence-linked assertions, conflict provenance, contextual chunk indexing, bounded query planning, child retrieval, and answer verification before SSE text delivery. **These additions are not implemented by the documentation update.** Deployment status below is independent of design approval.

WikiMe is a decoupled, multi-service personal knowledge platform organized as a single monorepo under `services/`. Production runs on a single Oracle Linux 9 host (`alpha-home-01`) behind Caddy using rootless Podman.

## 1. Monorepo Services

| Service | Path | Role | Container Port | Persistent State |
| :--- | :--- | :--- | :--- | :--- |
| `wikime-web` | `services/wikime-web` | Next.js (App Router, React 19) + Tailwind CSS presentation edge with SSE streaming (`useChatStream`), unified `/upload` & Upload composer, and `IngestReviewCard`; never connects directly to databases or AI providers | `:3000` | Stateless |
| `wikime-backend` | `services/wikime-backend` | FastAPI (Python async ASGI) API gateway, JWT/OAuth/OTP auth, RBAC, streaming multipart upload ingress, draft/conflict/memory/conversation APIs, `app.auth.worker`, and `app.knowledge.worker` | `:8000` | `wikime_uploads_data` (raw upload files) |
| `wikime-ai` | `services/wikime-ai` | Internal HTTP service (`/internal/v1/*`, `X-Internal-Service-Token`) providing direct NVIDIA NIM chat/reasoning/omni adapters (`nvidia/nemotron-3.5-super-vl-120b-a12b`, `nvidia/nemotron-3.5-lightning-30b-a3b`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`) and Cloudflare Workers AI retrieval adapters (`@cf/baai/bge-m3` 1,024-dim, `@cf/baai/bge-reranker-base`) via `CompositeModelProvider`, structuring, overlap claim comparison, and hybrid RAG SSE streaming | `:8080` | Stateless |
| `wikime-db` | `services/wikime-db` | Installable shared Python DAL (`wikime_db` package imported by `wikime-backend`, `wikime-knowledge-worker`, and `wikime-ai`) plus one-shot migration, Qdrant collection init, and owner-seeding runner (`wikime-db-migrate`) | — | Stateless (exits `0`) |

## 2. Production Footprint (`alpha-home-01`)

Production runs on `alpha-home-01` using **rootless Podman** under the `wikime-deploy` user with systemd lingering, fronted by system **Caddy** for TLS termination on `wikime.dev`:

- **`caddy`** (host systemd service): Terminates TLS for `wikime.dev`, applies security headers, enforces upload size limits (`>= 25 MiB` multipart), streams `/api/v1/chat` SSE unbuffered, and proxies `/healthz` and `/api/v1/*` to `127.0.0.1:8100` and all other routes to `127.0.0.1:3001`.
- **`wikime-web`**: Stateless Next.js SSR container attached to internal bridge `wikime-net` and published strictly on `127.0.0.1:3001` (`:3000` in container).
- **`wikime-backend`**: Stateless FastAPI API gateway attached to `wikime-net`, mounting `wikime_uploads_data`, and published strictly on `127.0.0.1:8100` (`:8000` in container).
- **`wikime-outbox-worker`**: Runs `python -m app.auth.worker` from the backend image on `wikime-net` for lease-based asynchronous email outbox delivery and reconciliation via Resend (`min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff up to `360s` max on Neon for Neon Free auto-suspend compatibility). No host port is published.
- **`wikime-knowledge-worker`**: Runs `python -m app.knowledge.worker` from the backend image on `wikime-net`, mounting `wikime_uploads_data`, claiming PostgreSQL `knowledge_jobs` via `FOR UPDATE SKIP LOCKED` for isolated file extraction (`.txt`, `.md`, `.pdf`, `.docx`), AI analysis, conflict recheck, Qdrant indexing, and 7-day draft cleanup (`min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff up to `360s` max on Neon for Neon Free auto-suspend compatibility). No host port is published.
- **`wikime-ai`**: Internal AI reasoning, embedding, rerank, and hybrid RAG microservice attached to `wikime-net` (`:8080`, unpublished on host), authenticated via `X-Internal-Service-Token` (`AI_INTERNAL_TOKEN`) and calling NVIDIA NIM APIs over HTTPS via a pooled `httpx.AsyncClient` adapter.
- **`wikime-postgres` (Retired / 14-Day Hold)**: `docker.io/library/postgres:16-alpine` (**PostgreSQL 16.16**) Quadlet (`wikime-postgres.service`, `wikime_postgres_data` volume), stopped and disabled after `V1_033` Phase 3 cutover (`2026-12-11`) and held untouched through `2026-12-25`.
- **`wikime-qdrant` (Qdrant Cloud Active)**: Production targets **Qdrant Cloud** (`ap-northeast-2`, `QDRANT_PROVIDER=cloud`, `QDRANT_ENABLED=true`, active collection `wikime_memories_cf_bge_m3_1024`, `1,024`-dim; rollback collection `wikime_memories_v1_2048`, `2,048`-dim preserved) via `alpha-home-01-wikime-qdrant-01` (`QDRANT_API_KEY`); no local `wikime-qdrant` container is deployed.
- **`wikime-db-migrate`**: Executed as one-shot `migrate` (PostgreSQL DDL + Qdrant `wikime_memories_cf_bge_m3_1024` setup) and idempotent `seed-owner` jobs on `wikime-net` during each deployment.

## 3. Target Cloud Database Architecture & Deferred Services

- **Live Relational PostgreSQL — Neon (`alpha-home-01-wikime-postgres`, `flat-brook-78326106`)**: **PostgreSQL 18.7** in `aws-ap-southeast-1` (branch `main`, direct endpoint `ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`), database `wikime` (migrated from local **PostgreSQL 16.16** on `2026-12-11` via PG 18 `pg_dump`/`pg_restore`), direct (non-pooled) TLS (`sslmode=verify-full`), least-privilege roles (`wikime_app` for `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, and `wikime-ai`; `wikime_migrate` for `wikime-db-migrate`; `wikime_backup` for DataOps), active via `POSTGRES_PROVIDER=neon`. Background workers (`wikime-outbox-worker`, `wikime-knowledge-worker`) use `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff (`360s` max on Neon) to support Neon Free auto-suspend cleanly.
- **Target Cloud Vector Store — Qdrant Cloud**: Served by **Qdrant Cloud** (`ap-northeast-2`, active collection `wikime_memories_cf_bge_m3_1024`, 1,024-dim Cloudflare `@cf/baai/bge-m3`, `QDRANT_API_KEY`, TLS + API key; `wikime_memories_v1_2048` preserved for rollback); gated on DataOps snapshot/restore verification before holding any non-rebuildable production state.
- **Deferred Document Store — MongoDB Atlas**: Inactive until an owning feature starts; governed by [`docs/database/atlas-contract.md`](../database/atlas-contract.md).
- **DataOps & Pulse Boundary**: Independent DataOps backup worker on `alpha-home-01` exports registered cloud databases (`wikime_backup` on Neon PG 18 using matching PG 18 `pg_dump`/`pg_restore` client tools) over TLS to OCI Object Storage `alpha-database-backups` (24h cadence, 5 encrypted generations) and proves isolated restores. Pulse consumes only DataOps's local read-only status contract with zero credentials or backup/restore control authority.

The following components from earlier design drafts are **deferred for later evaluation** and are **not** required or deployed in v1:

- **Redis Stack (`idx:semantic_cache`, Redis job lists, sliding-window chat cache)**: Replaced in v1 by PostgreSQL `knowledge_jobs` (`FOR UPDATE SKIP LOCKED`), PostgreSQL `conversations`/`conversation_messages`, and PostgreSQL `refresh_sessions`. If evaluated later, local Redis must run strictly as a single **disposable, non-canonical** in-memory instance (never durable `--appendonly yes` or `vault:pii:*` vault; encrypted reversible PII mappings belong in canonical Neon or future MongoDB Atlas).
- **LiteLLM Proxy & Inter-Service gRPC**: Replaced by direct internal HTTP/SSE between `wikime-backend`/`wikime-knowledge-worker` and `wikime-ai`, and a direct pooled `httpx.AsyncClient` NVIDIA HTTP adapter inside `wikime-ai`.
- **HyDE (Hypothetical Document Embeddings) & TypeSafe AI Jev**: Deferred; v1 uses hybrid recall (Qdrant 1,024-dim Cloudflare `@cf/baai/bge-m3` + PostgreSQL weighted `simple`+`english` FTS) fused with Reciprocal Rank Fusion (RRF) and reranked by `@cf/baai/bge-reranker-base`.
- **Automated URL Scraping (`wikime-extractor`, Playwright, `yt-dlp`)**: Deferred; v1 focuses on bounded Text, Markdown, PDF, and DOCX ingestion with review-before-index.

## 4. Alpha OCI Architecture Tree

WikiMe infrastructure lives in the `alpha` OCI topology (`ap-mumbai-1` region):

```text
alpha-vcn-01
├── Compute
│   ├── alpha-home-01               # Active Oracle Linux 9 production host (Caddy + rootless Podman)
│   ├── alpha-infra-02              # Future shared infrastructure / platform services node
│   └── alpha-db-01                 # Future dedicated database tier node
├── Networking
│   ├── alpha-subnet-public-01      # Public ingress tier (alpha-home-01, Caddy TLS edge)
│   ├── alpha-subnet-private-01     # Private backend/database tier (no public ingress)
│   ├── alpha-igw-01                # Internet Gateway for public subnet ingress/egress
│   └── alpha-nat-01                # NAT Gateway for private subnet outbound egress
└── Security (OCI IAM & KMS/Vault)
    ├── alpha-vault-01              # OCI Vault storing alpha-home-01-wikime-* secrets (ap-mumbai-1)
    ├── alpha-key-01                # Vault master encryption key protecting secrets in alpha-vault-01
    ├── alpha-dg-instances-01       # Dynamic Group matching compute instances in the compartment
    └── alpha-policy-vault-read-01  # IAM Policy granting alpha-dg-instances-01 secret-bundle read on alpha-vault-01
```

## 5. Related Documentation

- [High-Level System Design Diagram (PlantUML)](../diagrams/high_level_design.puml)
- [Network & Topology Architecture](./network.md)
- [Server Naming, Host Layout & Rootless Podman](./servers.md)
- [Authentication & Secrets Documentation](../authentication/README.md)
- [Database Architecture & Operations](../database/README.md)
- [Neon PostgreSQL Migration Runbook](../database/neon-migration-runbook.md)
- [MongoDB Atlas Integration Contract (Deferred)](../database/atlas-contract.md)
- [Deployment & Auto-Deploy Documentation](../deployment/README.md)
