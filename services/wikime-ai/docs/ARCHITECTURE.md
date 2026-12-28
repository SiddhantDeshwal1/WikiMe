# `wikime-ai` Architectural Specification

## Approved accuracy target and implemented baseline

The [canonical design](../../../docs/architecture/text-knowledge-design.md) and [target prompt contracts](../../../docs/architecture/text-knowledge-prompts.md) specify the next iteration (`V1_044`). Phases 1–6 have installed shared typed contracts (`wikime_db.contracts`), provider/tokenizer hardening (`PinnedLosslessTokenizer`, `QUERY_MODEL`/`VERIFY_MODEL`, `KNOWLEDGE_ACCURACY_V2_ENABLED=false` default), forward-only v2 schema/repositories (`0007_v2_source_evidence_and_builds.sql`, `KnowledgeEvidenceRepository`, `AssertionConflictRepository`), lossless v2 parsing/chunking/contextualization (`app/extraction/lossless_parser.py`, `app/chunking/v2_chunker.py`, `app/chunking/contextualizer.py`), v2 assertion extraction, verification, faithful summary & checkpoints (`v2_prompts.py`, `v2_span_resolver.py`, `v2_structurer.py`, `deterministic_support.py`, `assertion_verifier.py`, `v2_summary.py`, `v2_checkpoints.py`), v2 multi-route assertion conflict comparison & merge composition (`app/conflicts/v2_comparator.py`, `v2_merge_composer.py`), and crash-safe staged build/publication orchestration (`app/publication/v2_builder.py`, `app/publication/v2_publisher.py`). Production pipelines remain on v1 while `KNOWLEDGE_ACCURACY_V2_ENABLED` is `false`. The numbered sections below document v1 baseline behavior, including its similarity gate, 20-result searches, 8-passage budget, and immediate token streaming. They are not target defaults or correctness guarantees.

This document details the internal architecture, NVIDIA NIM model adapters, overlap/conflict evaluation, and hybrid RAG synthesis pipeline powering `wikime-ai`.

---

## 1. System Overview & Dual-Pipeline Lifecycle

`wikime-ai` is an internal HTTP/SSE microservice (`:8080`, authenticated via `X-Internal-Service-Token`) that shares `wikime_db` with `wikime-backend` and `wikime-knowledge-worker`. It executes two core v1 pipelines via `build_model_provider()` (`CompositeModelProvider`): NVIDIA NIM handles chat/reasoning/omni (`STRUCTURE_MODEL`, `CONFLICT_MODEL`, `ANSWER_MODEL`, `EVERYDAY_MODEL`, `REASONING_MODEL`, `INTENT_CLASSIFIER_MODEL`, `ASR_MODEL`), while production retrieval uses **Cloudflare Workers AI** (`EMBEDDING_PROVIDER=cloudflare`, `@cf/baai/bge-m3` 1,024-dim; `RERANK_PROVIDER=cloudflare`, `@cf/baai/bge-reranker-base` strict probability validation). The NVIDIA NIM retrieval adapters remain supported as fallback/rollback configuration:

1. **Ingestion Structuring, Overlap & Conflict Pipeline**: Map-reduce summarization (for long documents), structured metadata/claim extraction (`STRUCTURE_MODEL`), 1,024-dim embedding (`EMBEDDING_MODEL`), deterministic threshold rule evaluation (`OverlapRuleEngine`), claim comparison (`CONFLICT_MODEL`), pre-publish recheck (`/internal/v1/ingest/recheck`), and merge-draft synthesis (`/internal/v1/conflicts/merge-draft`).
2. **Hybrid RAG Recall & Grounded Streaming Pipeline (`/internal/v1/rag/stream`)**: Optional multi-turn query condensation, parallel Qdrant dense search (`limit=20`) + PostgreSQL FTS (`limit=20`), Reciprocal Rank Fusion (RRF), reranking (`RERANK_MODEL`), authoritative PostgreSQL verification, bounded context assembly (up to 8 passages / 8,000 tokens with adjacent chunk expansion), and strictly grounded streaming synthesis (`ANSWER_MODEL`).

```mermaid
flowchart TD
    subgraph Ingestion["Pipeline 1: Structuring, Overlap & Conflict Evaluation"]
        Extracted["Extracted Text (<= 200k chars)"] --> MapReduce["Map-Reduce Summarizer\n(STRUCTURE_MODEL, enable_thinking=False)"]
        MapReduce --> StructJSON["Title, Summary, Topics, Entities, Claims\n(+ 1 JSON Repair Attempt)"]
        StructJSON --> EmbedSummary["Embed Summary (1024-dim)\n@cf/baai/bge-m3"]
        EmbedSummary --> RuleEngine["OverlapRuleEngine"]
        RuleEngine -- "Normalized Hash Match" --> ExactDup["EXACT_HASH_DUPLICATE (Mandatory)"]
        RuleEngine -- "< 0.80" --> Clean["No Overlap Warning"]
        RuleEngine -- "0.80 .. 0.90" --> SoftWarn["Non-Blocking Similarity Warning"]
        RuleEngine -- ">= 0.90" --> ClaimCmp["CONFLICT_MODEL Claim Comparison\n(Mandatory Resolution)"]
    end

    subgraph Recall["Pipeline 2: Hybrid RAG Recall & Grounded SSE Stream"]
        Query["Query + History"] --> Condense["Optional Multi-Turn Condenser"]
        Condense --> ParallelSearch
        subgraph ParallelSearch["Parallel Retrieval"]
            QdrantSearch["Qdrant 1024-dim Dense Search (limit=20)\nwikime_memories_cf_bge_m3_1024"]
            PGFTS["PostgreSQL FTS (limit=20)\nweighted simple + english tsvector"]
        end
        QdrantSearch --> RRF["Reciprocal Rank Fusion (RRF)"]
        PGFTS --> RRF
        RRF --> PGVerify["Authoritative PG Check\n(workspace_id, user_id, current_version_id, INDEXED)"]
        PGVerify --> Rerank["Cloudflare Reranker\n@cf/baai/bge-reranker-base"]
        Rerank --> Budget["Up to 8 Passages / 8,000-Token Budget\n(+ Adjacent Chunk Expansion)"]
        Budget -- "No Grounded Evidence" --> NoAnswer["SSE no_answer:\n'Nothing found in your saved knowledge.'"]
        Budget -- "Grounded Passages" --> AnswerLLM["ANSWER_MODEL SSE Stream\n(status, token, citation, done)"]
    end
```

---

## 2. Direct NVIDIA NIM HTTP Adapter & Role Configuration

Rather than running LiteLLM Proxy or gRPC, `wikime-ai` uses a direct pooled `httpx.AsyncClient` provider implementing narrow `Protocol` interfaces (`ModelProvider`):

- **Role-Based Model Configuration (`ModelRoleConfig`)**:
  | Env Variable | Default Model | Purpose |
  | :--- | :--- | :--- |
  | `STRUCTURE_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Title, summary, topics, entities, claims, and map-reduce synthesis (`enable_thinking=False`) |
  | `CONFLICT_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Claim comparison for `>= 0.90` overlaps and merge-draft synthesis (`enable_thinking=False`) |
  | `ANSWER_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Grounded RAG answer streaming (and optional query condensation) |
  | `INTENT_CLASSIFIER_MODEL` | `nvidia/nemotron-3.5-lightning-30b-a3b` | Structured intent routing before chat or retrieval |
  | `EVERYDAY_MODEL` | `nvidia/nemotron-3.5-lightning-30b-a3b` | Everyday conversation and general answers |
  | `REASONING_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Deep reasoning profile |
  | `QUERY_MODEL` | inherits `ANSWER_MODEL` | Target v2 query planning & bounded retrieval variants (`V1_044` Phase 1) |
  | `VERIFY_MODEL` | inherits `ANSWER_MODEL` | Target v2 assertion/evidence/answer verification (`V1_044` Phase 1) |
  | `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` | `cloudflare` / `@cf/baai/bge-m3` (prod; code default `nvidia-nim`) | `1024`-dim embeddings in prod (`wikime_memories_cf_bge_m3_1024`); `2048`-dim `nvidia/nemotron-3.5-embed-1b` kept for rollback |
  | `RERANK_PROVIDER` / `RERANK_MODEL` | `cloudflare` / `@cf/baai/bge-reranker-base` (prod; code default `nvidia-nim`) | Passage reranking with strict unique-ID, completeness, and `[0.0, 1.0]` probability validation (no clamping); `nvidia/nemotron-3.5-rerank-1b` kept for rollback |
  *(Nemotron 3 Nano hosted inference reached end of life and is not used. `KNOWLEDGE_ACCURACY_V2_ENABLED` defaults to `false`; tokenizer asset `tiktoken-0.14.0:cl100k_base` is SHA-256 pinned in `Dockerfile`.)*

- **Resilience & Reliability Controls**:
  - **`asyncio.Semaphore(2)`** concurrency cap to avoid upstream NVIDIA API throttling bursts.
  - **Bounded `Retry-After` backoff** on HTTP `429` and transient `5xx`/network errors, propagating real provider errors cleanly when exhausted.
  - **Strict JSON Validation + 1 Repair Attempt**: Structured calls set `enable_thinking=False`, validate outputs with Pydantic v2, and issue at most 1 repair prompt if malformed JSON is returned.

---

## 3. Overlap Threshold Rules & v1 Limitation

`OverlapRuleEngine` separates deterministic similarity thresholding from LLM claim comparison:

| Condition | Classification | Behavior |
| :--- | :--- | :--- |
| Identical `normalized_content_hash` | `EXACT_HASH_DUPLICATE` | Deterministic duplicate flagged for mandatory review/resolution. |
| Cosine similarity `< 0.80` | None | Proceeds cleanly to `AWAITING_REVIEW` with no overlap warning. |
| `0.80 <=` cosine similarity `< 0.90` | Non-blocking warning | Surfaces similarity score and matching memory in `warnings[]`; user may proceed or review. |
| Cosine similarity `>= 0.90` | Mandatory comparison & resolution | Invokes `CONFLICT_MODEL` to compare claims and creates a pending conflict requiring `KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE`, or `DISCARD_NEW`. |

> **Explicit v1 Limitation:** Because `CONFLICT_MODEL` comparison is gated at embedding similarity `>= 0.90` (plus exact normalized hash match), semantic contradictions between two memories whose overall embedding cosine similarity falls below `0.90` may be missed in v1.

---

## 4. Hybrid RAG Recall, Authoritative Verification & Grounding

1. **Parallel Hybrid Retrieval**:
   - **Qdrant (`limit=20`)**: Embeds query (`@cf/baai/bge-m3`, 1,024-dim in prod via `EMBEDDING_PROVIDER=cloudflare`) and searches `wikime_memories_cf_bge_m3_1024` pre-filtered by `workspace_id`, `user_id`, and `status = "INDEXED"`.
   - **PostgreSQL FTS (`limit=20`)**: Queries `memory_chunks.tsv` (weighted `'simple'` + `'english'` `tsvector`) joined to active `items` (`lifecycle_status = 'INDEXED'`, `deleted_at IS NULL`, `current_version_id`).
2. **Reciprocal Rank Fusion (RRF) & Authoritative Verification**:
   - Combine dense and lexical hit rankings via RRF, then verify candidate chunks in PostgreSQL before reranking (`items.workspace_id`, `items.user_id`, `items.lifecycle_status = 'INDEXED'`, `items.deleted_at IS NULL`, `memory_chunks.item_version_id = items.current_version_id`).
3. **Reranking**:
   - Rerank verified candidates with `@cf/baai/bge-reranker-base` (`score_format="probability"`, strict ID/coverage/range checks; threshold `0.02` pending broader `dev_150` calibration). Scores are not calibrated factual confidence.
4. **Context Budget & Adjacent Chunk Expansion**:
   - Selects up to **8 passages** within an **8,000-token budget**, expanding adjacent chunks (`chunk_index - 1`, `chunk_index + 1`) when budget allows so citations retain surrounding context.
5. **Strict Negative Grounding & Gap Reporting**:
   - When no verified passages support the user's question, `wikime-ai` emits `event: no_answer` / `"Nothing found in your saved knowledge."` rather than fabricating facts.
   - When saved knowledge only partially covers a question, the answer explicitly states the missing gaps.
   - Client disconnects cancel upstream streaming tasks cleanly.
6. **Target v2 Retrieval & Calibration Components (`app/rag/v2_*.py`, `KNOWLEDGE_ACCURACY_V2_ENABLED`)**:
   - `V2HybridRetriever` (`app/rag/v2_retriever.py`) executes per-variant scoped Qdrant dense chunk search (`40`), PostgreSQL `simple` + `english` relaxed/strict FTS (`40`), exact vs folded identifier lookup (`20`), summary-to-child routing (`<= 5` summaries -> `<= 8` children, never equating summary to `chunk 0`), canonical RRF (`k=60`) deduplication, authoritative PG `verify_v2_chunks` filtering with bounded overfetch recovery, and gated historical assertion lookup (`search_historical_assertions`).
   - `V2Reranker` (`app/rag/v2_reranker.py`) performs subquestion-balanced candidate selection (`<= 80`), batched `RERANK_MODEL` scoring preserving raw scores without percentage-confidence framing, and deterministic tie-breaking.
   - `v2_calibration.py` provides dev-split-only threshold calibration (enforcing `HeldOutLeakageError`) and 6-ablation per-category/per-language regression checks (`tests/eval/v2_benchmark/calibration_dev_report.json`).
   - `V2EvidencePackBuilder` (`app/rag/v2_evidence_pack.py`) assembles `<= 12` passages within `<= 10,000` tokens (`8` anchors + `4` triggered same-revision neighbors/parent blocks without inheriting anchor scores), deduplicates overlapping spans, preserves `KEEP_BOTH` conflicts, marks `SUPERSEDED`/`HISTORICAL` assertions, and maintains immutable `E1..En` citation maps.
   - `EvidenceSufficiencyAssessor` (`app/rag/v2_sufficiency.py`) runs `evidence_assessor_v1` (`VERIFY_MODEL`) with code-enforced citation validation, non-resettable 1-round corrective retrieval (`<= 2` queries), `ExhaustiveScanner` pagination with qualified partial downgrade on interruption, and typed outcomes (`supported`/`partial`/`conflicting`/`clarification`/`unsupported`) distinct from `SufficiencyProviderError`.
   - `V2RagPipeline` (`app/rag/v2_pipeline.py`) coordinates server-side `V2AnswerComposer` (`answer_composer_v1`), `V2AnswerVerificationGate` (`answer_verifier_v1` over full rendered prose + 1 bounded repair + deterministic supported-only degradation), lock-free PG pre-release `recheck_evidence_revisions` (`KNOWLEDGE_CHANGED`), distinct error taxonomy (`VERIFICATION_FAILED`, `PROVIDER_UNAVAILABLE`, `RETRIEVAL_FAILED`, `GENERATION_INCOMPLETE`) vs genuine `no_answer`, and post-verification Unicode-safe SSE delivery (`snapshot_checked_at`, `snapshot_disclaimer`, `claim_evidence_map`).
   - Phase 12 legacy compatibility & release gating (`app/publication/legacy_backfill.py`, `app/rag/legacy_mixed_adapter.py`, `app/rag/v2_release_eval.py`): `LegacyBackfillRunner` classifies legacy items (`classify_legacy_memory`) and stages resumable side-by-side v2 builds without mislabeling generated summaries as originals; `LegacyBaselineChunkAdapter` keeps file/legacy chunks retrievable with verified version checks; `run_once_heldout_release_eval` executes frozen bundle evaluation (`heldout_150_release_report.json`). As recorded in [`v2_release_readiness_report.md`](../../../docs/history/ai-implementation/v2_release_readiness_report.md), `KNOWLEDGE_ACCURACY_V2_ENABLED=false` stays off because held-out `unanswerable_abstention_rate` scored `3/9 (0.3333 < 0.95)`.
   - Add-ons A1/A2 & Neon Sleep (`app/publication/tag_sync.py`, `app/publication/reembed.py`, `app/rag/v2_retriever.py`, `app/main.py`, `app/worker.py`): `TagVectorSyncWorker` converges Qdrant tag payloads from canonical PostgreSQL (`knowledge_item_tags`), while `V2HybridRetriever` re-verifies optional `required_tags` and live `workspace_members` access in PostgreSQL, enforces fail-closed `EmbeddingCompatibilityError` checks before dense search (`EmbeddingFingerprint`), and `ReembedGenerationRunner` supports resumable side-by-side generation rebuilds and safe rollbacks. In `V1_046`, `wikime-ai` opens pools with `min_size=0`, `max_inactive_connection_lifetime=60.0`, separates DB-free `/healthz` from `/readyz`, exits cleanly from `app.worker` when `AI_ENABLED=false`, and waits on Redis wake signals (`wikime:wake:knowledge`), local retry/lease timers, and the `03:00 UTC` daily scan instead of idle polling.

---

## 5. Internal HTTP API (`/internal/v1/*`)

Authenticated via `X-Internal-Service-Token: <AI_INTERNAL_TOKEN>`:

- `GET /healthz`: DB-free and external-network-free process liveness check (`status: "healthy"`, `service: "wikime-ai"`).
- `GET /readyz`: Bounded PostgreSQL (`SELECT 1`) and Qdrant readiness probe used only during deployment rollouts.

---

## 6. V1_049 Intent-First Dispatch, Model Routing & Code Extraction

1. **Intent-First Chat Dispatcher (`app/rag/dispatcher.py`)**:
   - Evaluates requests before invoking either v1 `RagPipeline` or v2 `V2RagPipeline`.
   - Exact normalized greetings/thanks/emoji greetings match deterministically (`intent="greeting"`, `response_mode="conversational"`, `show_progress=False`) and reply with zero provider, embedding, retrieval, or rerank calls.
   - Other utterances run a bounded `INTENT_CLASSIFIER_MODEL` (`nvidia/nemotron-3-nano-30b-a3b`, `max_tokens=256`, `enable_thinking=False`, up to 10 turns / 4,000 context tokens) structured classification into `greeting | conversation | general_question | memory_question | save_memory | clarification`. Errors never fall back silently to retrieval.
   - Emits `event: intent` (`{intent, response_mode, show_progress}`) before any `status` event; `save_memory` emits `event: save_proposal` (`{request_id, text}`) for explicit user review before ingestion.
2. **Profile & Effort Routing (`app/rag/model_routing.py`, `app/nvidia/chat.py`)**:
   - `everyday` (`nvidia/nemotron-3-nano-30b-a3b`): `low` (`enable_thinking=False`, `2048` max tokens), `medium` (`enable_thinking=True`, `4096`), `high` (`enable_thinking=True`, `8192`).
   - `reasoning` (`nvidia/nemotron-3.5-super-vl-120b-a12b`): `low` (`reasoning_effort="none"`, `2048`), `medium` (`reasoning_effort="low"`, `4096`), `high` (`reasoning_effort="high"`, `8192`).
   - Classifier, extraction, embedding, reranking, and v2 verification remain pinned to their dedicated role models.
3. **Code/Structured-Text Extraction & Chunk Caching (`app/extraction/code_text.py`, `app/worker.py`)**:
   - `CodeStructuredTextExtractor` supports 42 source code/config/structured-text extensions plus `Dockerfile` and `Makefile`, preserving whitespace/tabs/Unicode and emitting exact `char_start`/`char_end`/`line_start`/`line_end` provenance.
   - Markdown fenced code blocks preserve internal whitespace and do not trigger prose heading heuristics.
   - `KnowledgeWorkerRunner` caches pre-computed chunks keyed by `exact_source_sha256`, `extraction_version`, and `chunking_version` inside `upload_sources.extraction_metadata` so `PUBLISH_MEMORY` reuses validated chunk artifacts and logs redacted stage durations.
- `POST /internal/v1/rag/stream`: Hybrid RAG pipeline streaming SSE events (`status`, `clarification` when `KNOWLEDGE_ACCURACY_V2_ENABLED=True` and `QueryPlanner` detects material ambiguity followed by `done` `finish_reason="clarification"`, `token`, `citation`, `no_answer`, `error`, `done`). When `KNOWLEDGE_ACCURACY_V2_ENABLED=False` (default), `RagPipeline` uses the baseline `QueryCondenser` path.
- `POST /internal/v1/ingest/recheck`: Re-embeds an edited/confirming summary (`2048`-dim), checks Qdrant against memories indexed since `analyzed_at`, and runs `CONFLICT_MODEL` if `>= 0.90`.
- `POST /internal/v1/conflicts/merge-draft`: Synthesizes merged `title`, `summary`, `topics`, `entities`, `claims`, and `merged_text` for user review before publishing.
- `POST /internal/v1/search/semantic`: Optional semantic query embedding + Qdrant vector hits for `/api/v1/search`.

---

## 7. V1_053 Knowledge-First Assistant & Three-Layer Ingestion Runtime

- **`KnowledgeAssistantPipeline` (`app/rag/assistant_pipeline.py`):** Knowledge-First chat orchestrator behind `POST /internal/v1/rag/stream`. Coordinates `ConditionalQueryPlanner` (`QUERY_PLANNER_MODE`, default `"conditional"`), multi-route `SourceRetriever`, `EvidenceAssembler`, `GroundedAnswerer`, and the 4-layer `VerificationGate` (`syntax`, authoritative PG `freshness`, per-citation `invariant`, optional `semantic`). Fails loudly with `KNOWLEDGE_RUNTIME_UNAVAILABLE` if required dependencies are missing. Enforces automatic labeled general fallback (`"I didn’t find this in your saved knowledge."`, `outside_notes=True`) on healthy general misses, strict refusal on personal misses, and distinct `search_degraded` reporting on outages.
- **`Stage1SourceIndexer` (`app/ingestion/source_stage1_indexer.py`):** Zero-LLM Stage 1 orchestrator for `INGEST_SOURCE_INDEX`. Computes exact SHA-256 + approximate fingerprints, short-circuits exact duplicates, preserves partial-extraction honesty (`is_partial_source=True`, `unreadable_pages`, `needs_review`), processes strictly one source per invocation (never merging sibling sources), and enforces PG/Qdrant parity (`PARITY_CHECK_FAILED`).
- **`BoundedUnitEnricher` (`app/ingestion/bounded_enricher.py`):** Per-section Stage 2 enricher for `ENRICH_SOURCE_UNITS`. Splits oversized sections cleanly within `max_section_tokens` (default `2500`), wraps source text in XML-escaped `<untrusted_source_text>` tags, calls the LLM at `temperature=0.0` with at most 1 JSON repair attempt, validates every candidate via `span_and_policy_validator`, and degrades cleanly to `enrichment_status="degraded_unknown"` (`retryable=True`) on provider outage.
- **`StagedIndexPublisher` (`app/publication/index_publisher.py`):** Stages Qdrant points with `status="BUILDING"`, verifies 4-count PG parity, Qdrant parity, and optional sample-search sanity before promoting points to `status="INDEXED"` and atomically activating the build (`ParityCheckError` / `PARITY_CHECK_FAILED` on any mismatch).
- **Worker job types & extraction defaults (`app/worker.py`, `app/config.py`, `app/extraction/docling_pdf.py`):** handles `INGEST_SOURCE_INDEX` (Stage 1 deterministic indexing), `ENRICH_SOURCE_UNITS` (Stage 2 bounded unit extraction), and `BACKFILL_GENERATION` (side-by-side rebuild into `wikime_memories_kf_bge_m3_1024`, keeping `wikime_memories_cf_bge_m3_1024` for rollback). Optional Docling PDF extraction remains off by default (`DOCLING_ENABLED=False`).
- **Evaluation CLIs (`scripts/`):** `run_obs_rebuild_eval.py` (offline deterministic / `0o600` private JSON + redacted Markdown report, SHA-256 drift check) and `run_ablation_eval.py` (synthetic planner `off` vs `conditional` ablation + 4-stage enrichment recall ablation).

---

## 8. Deferred for Later Evaluation & Store Governance

The following capabilities from earlier architectural drafts are **deferred for later evaluation** and are not active in v1:
- LiteLLM Proxy gateway and gRPC transport (`AIService.proto`).
- Redis RediSearch semantic query cache (`idx:semantic_cache`) and `ebrain:cache:dep:*`. If evaluated later, Redis must run strictly as a single **disposable, non-canonical** per-application in-memory instance (no AOF/RDB durability guarantee; any cache cold-miss safely falls back to Qdrant and PostgreSQL/Neon).
- HyDE query-time hypothetical document generation and ingestion-time synthetic question vectors (distinct deferred experiments).
- TypeSafe AI Jev discriminative filtering (replaced by RRF + `nvidia/nemotron-3.5-rerank-1b`).
- Microsoft Presidio / Prompt Guard 86M / Meta Llama Guard 3 / reversible PII vault tokenization. If reversible PII vault tokenization for personal notes is ever added later, encrypted (`AES-256-GCM`) token mappings must live in a **canonical cloud store** (Neon PostgreSQL or future MongoDB Atlas per [`docs/database/atlas-contract.md`](../../../docs/database/atlas-contract.md))—**never** in disposable local Redis.

---

## 9. Strict Boundaries

- **No User Auth Minting**: Authentication and JWT/session checks happen in `wikime-backend`. `wikime-ai` validates `X-Internal-Service-Token` and trusts scoped tenant identifiers passed by `wikime-backend` / `wikime-knowledge-worker`.
- **No Direct Internet Ingress**: Runs strictly on internal Podman bridge `wikime-net` (`:8080`, unpublished on host).
- **No Raw SQL Schema Migrations**: DDL and Qdrant collection lifecycle are owned by `wikime-db` (`wikime-db-migrate`). Through `wikime_db`, `wikime-ai` connects as least-privilege `wikime_app` (Neon `alpha-home-01-wikime-postgres` over direct TLS `sslmode=verify-full`, following the documented `V1_033` Phase 3 cutover) and uses `wikime-qdrant` (`wikime_memories_v1_2048`, gated on DataOps snapshot/restore verification for Qdrant Cloud).

## V1_055 Internal Module Boundaries

- `app/worker.py` (1,097 lines) retains `KnowledgeWorkerRunner`, `JOB_HANDLERS` dict dispatch, `main_async`/`main` (`python -m app.worker`), and monkeypatch seams, delegating to:
  - `app/worker_runtime/{context,wake,recovery}.py` and per-job handlers under `app/worker_runtime/handlers/` (`process_upload`, `publish_memory`, `rebuild_vectors`, `cleanup_expired_drafts`, `ingest_source_index`, `enrich_source_units`, `backfill_generation`).
- `app/main.py` (884 lines) retains DTOs, internal token auth, all 8 routes, and fail-loud `503` checks, delegating task-isolated `contextvars` / pipeline wiring to `app/composition/assistant.py` and component/lifespan setup to `app/composition/runtime.py`.
- `app/rag/assistant_pipeline.py` (and its 7 stage modules) and legacy v1/v2 modules remain untouched under `V1_053` governance.
