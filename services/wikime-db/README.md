# WikiMe Database Layer (`wikime-db`)

`wikime-db` provides WikiMe's datastore schemas, initialization/migration runner, and shared data-access specifications across **PostgreSQL 16**, **Redis Stack**, and **Qdrant**.

> **Architectural Role:** In the monorepo architecture, `wikime-db` serves a dual role:
> 1. **Init / Migration Container (`main.py`):** Probes datastore readiness, applies PostgreSQL DDL (`schemas/schema.sql`), and provisions Qdrant collections. *(Current MVP runs a continuous health loop; target production behavior is a one-shot migration job `wikime-db-migrate` that exits `0` upon completion.)*
> 2. **Shared Python Data Access Layer (Target `PHASE_01`):** Imported directly by `wikime-backend` and `wikime-ai` for `asyncpg` pools, Qdrant `VectorStore` / Parent-Child operations, RBAC ACL filters, and RediSearch cache invalidation—avoiding an extra HTTP hop on every query.

For complete architectural boundaries, polyglot source-of-truth rules, crash safety, and schemas, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/SCHEMAS_AND_DDL.md](docs/SCHEMAS_AND_DDL.md), and the master spec in [../../docs/PROGRESS.md](../../docs/PROGRESS.md).

---

## Capabilities & Architecture

1. **Datastore Readiness Handshake**:
   - Performs asynchronous retry probes with exponential backoff against PostgreSQL, Redis, and Qdrant before downstream application services (`wikime-backend`, `wikime-ai`) start handling traffic.
2. **PostgreSQL Relational DDL Migrations**:
   - Executes `schemas/schema.sql` idempotently against PostgreSQL (`gen_random_uuid()`-based primary keys, foreign key constraints, and lookup indices).
3. **Qdrant Vector Collection Provisioning**:
   - Automatically probes and provisions required vector collections (such as `memories` with 1,536-dimensional vectors and Cosine distance metric for embeddings).
4. **Continuous Health Monitor**:
   - Transitions into a periodic daemon loop (default: every 60s) verifying ongoing health and connectivity across all datastores.

---

## Schema Overview (`schemas/schema.sql`)

| Table Name | Key Columns | Purpose |
| :--- | :--- | :--- |
| `organizations` | `id UUID PRIMARY KEY`, `name TEXT`, `created_at TIMESTAMPTZ` | Top-level tenant accounts. |
| `workspaces` | `id UUID PRIMARY KEY`, `org_id UUID REFERENCES organizations`, `name TEXT` | Multi-tenant team workspaces within an organization. |
| `users` | `id UUID PRIMARY KEY`, `email TEXT UNIQUE`, `created_at TIMESTAMPTZ` | User accounts and credentials. |
| `items` | `id UUID PRIMARY KEY`, `user_id UUID REFERENCES users`, `canonical_url TEXT`, `title TEXT`, `status TEXT`, `summary TEXT` | Saved bookmarks, articles, notes, and memories. |
| `audit_logs` | `id UUID PRIMARY KEY`, `user_id UUID`, `action TEXT`, `sha256_hash TEXT`, `created_at TIMESTAMPTZ` | Append-only tamper-evident audit logs with cryptographic hash tracking. |

---

## Configuration Variables

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `POSTGRES_URL` | `postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime` | PostgreSQL connection string. |
| `REDIS_URL` | `redis://redis:6379/0` | Redis connection URL. |
| `QDRANT_URL` | `http://qdrant:6333` | Qdrant REST/gRPC API base URL. |
| `HEALTH_INTERVAL_SECONDS` | `60` | Frequency of periodic datastore health checks. |
| `MAX_RETRIES` | `60` | Maximum number of probe retries during initialization. |
| `RETRY_DELAY_SECONDS` | `2.0` | Delay between retry attempts during boot. |

---

## Running Locally

### With Docker / Podman Compose (Recommended)
From the monorepo root:
```bash
docker compose up -d postgres redis qdrant wikime-db
```

### Direct Python Execution
```bash
cd services/wikime-db
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export POSTGRES_URL="postgresql://wikime_dev:wikime_dev_secret@localhost:5432/wikime"
export REDIS_URL="redis://localhost:6379/0"
export QDRANT_URL="http://localhost:6333"

python main.py
```
