# `wikime-ai` Development Roadmap & Implementation Milestones

## Approved text accuracy roadmap (implementation pending)

The [canonical design](../../../docs/architecture/text-knowledge-design.md) and [prompt catalog](../../../docs/architecture/text-knowledge-prompts.md) supersede older target assumptions. Implement sequentially: baseline evaluation and correctness repairs; source provenance/verified assertions/correction and merge semantics; contextual hybrid retrieval and query planning; evidence sufficiency and pre-display verification; separate-generation backfill and gated rollout. No new runtime task is completed by this documentation update.

Historical service milestones below must be read against the [master task registry](../../../docs/PROGRESS.md). V1_026–V1_032 are recorded complete there; older unchecked service checklists are historical detail, not evidence that the approved accuracy redesign has shipped. Future runtime work must be registered before execution.

This roadmap tracks the implementation milestones for `wikime-ai`, aligned with `V1_027`–`V1_030` and `V1_032`.

---

## Milestone 1 (`V1_027`): Direct NVIDIA Model Adapters & Readiness Gate

**Scope**: Replace LiteLLM/gRPC assumptions with a direct pooled `httpx.AsyncClient` NVIDIA NIM adapter using Strategy/Factory model role configuration and fault-tolerance controls.

- [ ] **Role Configuration (`ModelRoleConfig`)**:
  - Decouple `STRUCTURE_MODEL`, `CONFLICT_MODEL`, `ANSWER_MODEL` (default `nvidia/nemotron-3.5-super-vl-120b-a12b`; Ultra 253B deprecated), `EMBEDDING_MODEL` (`nvidia/nemotron-3.5-embed-1b`, 2,048-dim), and `RERANK_MODEL` (`nvidia/nemotron-3.5-rerank-1b`).
- [ ] **Adapter Resilience & Structured Output**:
  - Enforce `asyncio.Semaphore(2)` concurrency cap and bounded `Retry-After` backoff on `429` / transient failures.
  - Set `enable_thinking=False` for structured JSON prompts, validate with Pydantic v2, and perform at most 1 JSON repair attempt.
  - Pass explicit `input_type="passage"` or `input_type="query"` for embeddings and apply raw-logit/sigmoid score normalization for rerank outputs.
- [ ] **Readiness Gate & Tests**:
  - Implement `scripts/check_nvidia_readiness.py` and run live readiness check against the NVIDIA API.
  - Pass mocked provider resilience tests (`429`, `Retry-After`, timeouts, malformed JSON, stream abort).

---

## Milestone 2 (`V1_028`–`V1_029`): Structuring, Overlap Comparison, Recheck & Merge Drafts

**Scope**: Power bounded document analysis, deterministic threshold rules, pre-publish overlap rechecks, and conflict merge synthesis.

- [ ] **Map-Reduce Summarizer & Chunker**:
  - Map-reduce summarization for long extracted texts (`<= 200k` chars) + 400-token/50-overlap chunking.
- [ ] **Deterministic `OverlapRuleEngine` & `CONFLICT_MODEL`**:
  - Enforce identical hash duplicate (`EXACT_HASH_DUPLICATE`), `< 0.80` none, `0.80..0.90` non-blocking similarity warning, and `>= 0.90` mandatory claim comparison (`CONFLICT_MODEL`).
  - Document v1 limitation that semantic contradictions below `0.90` embedding similarity may be missed.
- [ ] **Internal Endpoints**:
  - Implement `POST /internal/v1/ingest/recheck` and `POST /internal/v1/conflicts/merge-draft` protected by `X-Internal-Service-Token`.

---

## Milestone 3 (`V1_030`): Hybrid RAG Recall, Reranking & Grounded SSE Streaming

**Scope**: Power `/internal/v1/rag/stream` and `/internal/v1/search/semantic` with hybrid retrieval, authoritative PostgreSQL verification, and strict negative grounding.

- [ ] **Hybrid Retrieval & RRF**:
  - Optional multi-turn query condenser.
  - Parallel Qdrant dense search (`limit=20`, 2,048-dim `wikime_memories_v1_2048`) + PostgreSQL FTS (`limit=20`, weighted `simple` + `english` `tsvector`), fused via Reciprocal Rank Fusion (RRF).
- [ ] **Rerank, Authoritative PG Check & Budget**:
  - Rerank candidates via `nvidia/nemotron-3.5-rerank-1b`.
  - Verify ownership, `lifecycle_status = 'INDEXED'`, `deleted_at IS NULL`, and `current_version_id` against PostgreSQL.
  - Assemble up to 8 passages within an 8,000-token budget (expanding adjacent chunks when budget permits).
- [ ] **Strict Grounding & Streaming**:
  - Stream SSE `status`, `token`, `citation`, `no_answer` (`"Nothing found in your saved knowledge."`), `error`, and `done`, propagating real provider errors and cancelling cleanly on client disconnect.
- [ ] **Evaluation Suite**:
  - Pass curated RAG accuracy, citation, negative-grounding, and tenant-isolation evaluation tests.

---

## Deferred for Later Evaluation

- LiteLLM Proxy gateway, gRPC (`AIService.proto`), HyDE vectors, and TypeSafe AI Jev.
- Redis semantic cache (`idx:semantic_cache`) / sliding session cache (if later evaluated, strictly in a disposable, non-canonical per-application local Redis instance where restarts safely cold-miss to Qdrant/Neon; durable conversations remain in PostgreSQL/Neon `conversations` + `conversation_messages`).
- Presidio / Prompt Guard 86M / Llama Guard 3 safety cascades (if later evaluated, any reversible `AES-256-GCM` PII token mappings must live in a canonical cloud store—Neon PostgreSQL or future MongoDB Atlas per [`docs/database/atlas-contract.md`](../../../docs/database/atlas-contract.md)—never in disposable local Redis).
