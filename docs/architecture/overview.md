# WikiMe Platform Architecture Overview

WikiMe is a decoupled, multi-service personal knowledge platform organized as a single monorepo under `services/`. Production currently runs a lean core on a single Oracle Linux 9 host behind Caddy, while additional datastore and AI services are defined in the monorepo for local development and staged rollout.

## 1. Monorepo Services

| Service | Path | Role | Container Port | Persistent State |
| :--- | :--- | :--- | :--- | :--- |
| `wikime-web` | `services/wikime-web` | Next.js (React) + Tailwind CSS presentation edge with SSR and SSE streaming; never connects directly to databases or LLM providers | `:3000` | Stateless |
| `wikime-backend` | `services/wikime-backend` | FastAPI (Python async ASGI) API gateway, JWT auth, RBAC, session management, and `app.auth.worker` email outbox module | `:8000` | Stateless |
| `wikime-ai` | `services/wikime-ai` | RAG reasoning, LiteLLM proxy routing, safety guardrails (Presidio, Prompt Guard, Llama Guard 3), and conflict evaluation | `:8080` | Stateless |
| `wikime-db` | `services/wikime-db` | Shared Python DAL imported by backend/AI services plus one-shot migration and owner-seeding runner (`wikime-db-migrate`) | — | Stateless (exits `0`) |

## 2. Active Production Footprint

Production runs on a single Oracle Linux 9 VPS (`alpha-home-01`) using **rootless Podman** under the `wikime-deploy` user with systemd lingering, fronted by system **Caddy** for TLS termination on `wikime.dev`:

- **`caddy`** (host systemd service): Terminates TLS for `wikime.dev`, applies security headers, and proxies `/healthz` and `/api/v1/*` to `127.0.0.1:8100` and all other routes to `127.0.0.1:3001`.
- **`wikime-web`**: Stateless Next.js SSR container attached to internal bridge `wikime-net` and published strictly on `127.0.0.1:3001` (`:3000` in container).
- **`wikime-backend`**: Stateless FastAPI API gateway attached to `wikime-net` and published strictly on `127.0.0.1:8100` (`:8000` in container).
- **`wikime-outbox-worker`**: Runs `python -m app.auth.worker` from the backend image on `wikime-net` for lease-based asynchronous email outbox delivery and reconciliation via Resend. No host port is published.
- **`wikime-postgres`**: `docker.io/library/postgres:16-alpine` managed as a rootless Podman Quadlet (`wikime-postgres.service`) on `wikime-net` with named volume `wikime_postgres_data` and a `512m` memory cap (`MemoryMax=512M`). No host port is published.
- **`wikime-db-migrate`**: Executed as one-shot `migrate` and idempotent `seed-owner` jobs on `wikime-net` during each deployment.

## 3. Future / Staged Services

Defined in `docker-compose.yml` and the target 7-container architecture, these components are active in local development and planned for future production enablement:

- **`redis`** (`redis/redis-stack:latest`, `:6379` / UI `:8001`, volume `redis_data` / `wikime_redis_data`): Job queues (`media-ingestion-queue`, `dlq-failed-ingestion`), sliding-window session memory, RediSearch semantic query cache (`idx:semantic_cache`), and reversible PII token storage.
- **`qdrant`** (`qdrant/qdrant:latest`, `:6333` HTTP / `:6334` gRPC, volume `qdrant_data` / `wikime_qdrant_data`): Derived Parent-Child HNSW vector store (`summary`, `chunk`, `hyde` embeddings) with multi-tenant ACL filtering.
- **`wikime-ai`** (`services/wikime-ai`, `:8080`): Dedicated RAG synthesis, complexity routing, conflict detection, and guardrail enforcement service.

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
- [Deployment & Auto-Deploy Documentation](../deployment/README.md)
