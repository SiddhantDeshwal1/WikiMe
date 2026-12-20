# V1_053 — Live Host Readiness & NVIDIA Outage Diagnosis

**Date:** 2026-12-20. **Host:** `alpha-home-01` (read-only checks; zero secrets or private note text recorded).

## 1. Deployed host & dependency status (`alpha-home-01`)

| Component | Status | Evidence |
| --- | --- | --- |
| `wikime-ai` `/healthz` | **HTTP 200** | `ai_enabled: true` |
| `wikime-ai` `/readyz` | **HTTP 200** | `postgres: ok`, `qdrant: ok` |
| `wikime-backend` `/healthz` & `/readyz` | **HTTP 200** | `database: ok` |
| `wikime-knowledge-worker` | **Up 18h (healthy)** | Connected to Qdrant Cloud (`200 OK`) |
| `wikime-outbox-worker` & `wikime-redis` | **Up 18h / 4d (healthy)** | Running normally |
| Qdrant Cloud (`wikime_memories_v1_2048`) | **Green** | `points_count: 61`, `size: 2048`, `Cosine`, `on_disk: true` |
| Providers & flags (`prod.env` / container) | Verified | `POSTGRES_PROVIDER=neon`, `QDRANT_PROVIDER=cloud`, `AI_ENABLED=true`, `KNOWLEDGE_RAG_ENABLED=true`, `KNOWLEDGE_ACCURACY_V2_ENABLED` unset (defaults `false`) |
| Model config (`prod.env` / container) | Verified | `EMBEDDING_MODEL=nvidia/nemotron-3.5-embed-1b` (`2048`), `RERANK_MODEL=nvidia/nemotron-3.5-rerank-1b` (`RERANK_RELEVANCE_THRESHOLD=0.022`), `ANSWER_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b`; `INTENT_CLASSIFIER_MODEL`/`EVERYDAY_MODEL`/`REASONING_MODEL` unset (default to `nemotron-3.5-lightning-30b-a3b` / `nemotron-3.5-super-vl-120b-a12b`) |

## 2. NVIDIA endpoint probes (distinguishing outage vs. entitlement vs. request format)

| Probe | Source | Result | Latency | Classification |
| --- | --- | --- | ---: | --- |
| `nemotron-3.5-embed-1b` (`passage`) | Local dev key | HTTP **`400`** `DEGRADED function cannot be invoked` (`df5396b2-ecdb-45f0-9a79-d1cc9a18d769`) | `271 ms` | **Upstream model unavailable / degraded** |
| `nemotron-3.5-embed-1b` (minimal `{model, input}`) | Local dev key | HTTP **`400`** identical `DEGRADED` detail | `43 ms` | **Not malformed request** |
| `nemotron-3.5-embed-1b` (`query`) | `alpha-home-01` prod container | **`TimeoutError`** | `15,033 ms` | **Upstream outage / timeout** |
| `nemotron-3.5-rerank-1b` (`HEAD`) | Local dev key | HTTP **`405`** (Method Not Allowed) | `248 ms` | Endpoint exists; does not prove inference |
| `nemotron-3.5-rerank-1b` (`POST`) | Local dev key | **`ReadTimeout`** | `20,021 ms` | **Upstream timeout / unavailable** |
| `nemotron-3.5-rerank-1b` (`POST`) | `alpha-home-01` prod container | **`TimeoutError`** | `15,241 ms` | **Upstream timeout / unavailable** |
| `nemotron-3.5-embed-8b` (`query`) | Local dev key | **`ReadTimeout`** | `20,021 ms` | **Upstream timeout / unavailable** |
| `llama-3.2-nv-embedqa-1b-v1` (`query`) | Local dev key | HTTP **`404`** `Not found for account` | `108 ms` | **Account entitlement / retired** |
| `nv-embedqa-mistral-7b-v2` (`query`) | Local dev key | HTTP **`404`** `Not found for account` | `48 ms` | **Account entitlement / retired** |
| `snowflake/arctic-embed-l` (`query`) | Local dev key | HTTP **`404`** `Not found for account` | `58 ms` | **Account entitlement / retired** |
| `nemotron-3.5-lightning-30b-a3b` | Local dev key | HTTP **`200`** | `465 ms` | **Healthy** |
| `nemotron-3.5-super-vl-120b-a12b` | Local dev key | HTTP **`200`** | `350 ms` | **Healthy** |

## 3. Conclusion

Infrastructure on `alpha-home-01` (Neon PostgreSQL, Qdrant Cloud `61` points, Redis, backend, AI service, knowledge worker) is **healthy and authenticated**. The live outage is strictly **upstream NVIDIA retrieval model unavailability** affecting both `nemotron-3.5-embed-1b` and `nemotron-3.5-rerank-1b`. Safe FTS-only outage fallback (next phase) is therefore required immediately, without altering production models or vector collections.
