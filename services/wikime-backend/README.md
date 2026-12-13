# WikiMe Backend Service

`wikime-backend` is the FastAPI authentication, workflow, and public API gateway. It delegates model work to `wikime-ai` and uses the shared `wikime_db` package for PostgreSQL and vector-store access.

## Approved text accuracy target (implementation pending)

The [canonical design](../../docs/architecture/text-knowledge-design.md) and [prompt contracts](../../docs/architecture/text-knowledge-prompts.md) define immutable sources, verified assertions, explicit corrections, safe merges, staged index activation, and answers verified before display. These are approved additions, not runtime changes made by this documentation update.

## Implemented baseline

- Accept pasted text and bounded `.txt`, `.md`, `.pdf`, and `.docx` uploads; persist drafts and durable PostgreSQL `knowledge_jobs` before returning `202 Accepted`.
- Run extraction/analysis/publication through the knowledge worker and require review before indexing.
- Manage conflicts through `KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE`, and `DISCARD_NEW`, with revision checks and publication serialization.
- Persist ordinary conversations in PostgreSQL and relay AI SSE responses; temporary chats remain non-persistent.
- Enforce authentication, workspace scope, and source access. Expose memory, search, conflict, conversation, and failed-ingestion APIs.

Redis queues/session caches, automated URL scraping, and scrape-specific dead-letter resolution are historical/deferred designs rather than current text-pipeline requirements. A progress response acknowledges queued processing, not completed publication.

## API and development references

See [API contracts](docs/API_CONTRACTS.md) for `/api/v1/ingest*`, `/api/v1/chat`, `/api/v1/conflicts*`, `/api/v1/memories*`, `/api/v1/search`, and `/api/v1/conversations*`. [Architecture](docs/ARCHITECTURE.md) describes workers and [roadmap](docs/ROADMAP.md) distinguishes baseline milestones from pending accuracy work. Local OpenAPI is served at `/docs` and `/redoc`; process health is `/healthz`.

Configuration is owned by `app/config.py`. Obtain development/production credentials through the [authentication documentation](../../docs/authentication/README.md), never from hardcoded README connection strings. Production secrets follow [Vault governance](../../docs/authentication/vault.md).

```bash
cd services/wikime-backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
