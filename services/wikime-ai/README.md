# WikiMe AI Service

`wikime-ai` provides internal model adapters, text structuring, overlap comparison, and saved-knowledge answering. It is called by the backend and knowledge worker over internal HTTP/SSE, not directly by the browser.

## Approved accuracy-first target (implementation pending)

Read the [canonical text knowledge design](../../docs/architecture/text-knowledge-design.md) and [system prompts and model contracts](../../docs/architecture/text-knowledge-prompts.md). The approved target preserves original sources, extracts and verifies evidence-linked assertions, uses contextual hybrid retrieval, preserves disagreements, and verifies complete answers before displaying them. Review remains mandatory for every saved note. English/Hinglish support, explicit corrections, clarification, and real-provider evaluation are part of that target.

## Implemented baseline

- Direct pooled NVIDIA HTTP adapters, with independently configured structuring, conflict, answer, embedding, and reranking roles.
- PostgreSQL durable jobs, draft review, and versioned publication coordinated by the backend/worker.
- 2,048-dimensional Qdrant vectors and PostgreSQL full-text retrieval, fused with RRF and reranked.
- Scoped ownership/current-version checks, grounded prompting, SSE tokens and citations. These checks do not guarantee semantic support for every generated claim.
- Current limitations include summary-similarity-gated conflict comparison, source-provenance gaps, and lack of a pre-display answer verification gate.

The [architecture](docs/ARCHITECTURE.md), [baseline schemas/prompts](docs/SCHEMAS_AND_PROMPTS.md), and [roadmap](docs/ROADMAP.md) distinguish existing behavior from the target. Configured model IDs are `nvidia/nemotron-3.5-super-vl-120b-a12b`, `nvidia/nemotron-3.5-embed-1b`, and `nvidia/nemotron-3.5-rerank-1b`; validate actual provider readiness before rollout.

## Interfaces and boundaries

Public ingestion and chat are backend `/api/v1/*` APIs. Internal AI interfaces include `/internal/v1/rag/stream`, `/internal/v1/ingest/recheck`, `/internal/v1/conflicts/merge-draft`, and `/internal/v1/search/semantic`, protected by `X-Internal-Service-Token`. Process health uses `/healthz`. See the [backend contracts](../wikime-backend/docs/API_CONTRACTS.md) for authoritative client interfaces.

PostgreSQL is canonical and Qdrant is derived. Redis semantic caching, LiteLLM Proxy, gRPC, Jev, synthetic question indexing, and HyDE are deferred rather than requirements. The [previous README](../../docs/history/wikime_ai_readme_before_accuracy_design.md) is retained as historical context.

## Development

```bash
cd services/wikime-ai
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

Runtime configuration is defined in `app/config.py`. Production secrets follow the [Vault runbook](../../docs/authentication/vault.md); this documentation change does not alter deployments or secrets.
