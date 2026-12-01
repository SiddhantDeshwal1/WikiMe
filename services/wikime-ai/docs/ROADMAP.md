# `wikime-ai` Development Roadmap & Implementation Milestones

This document tracks the phased implementation roadmap for the `wikime-ai` service. The checklists below are extracted directly from the [WikiMe Master Engineering Roadmap](file:///run/media/banana/Alpha/project/WikiMe/docs/PROGRESS.md) spanning Phases 04, 05, 08, and 09.

---

## Milestone 1: AI Structurer, Parent-Child Chunking & HyDE Vectorization (`PHASE_04`)

**Scope**: Normalizes raw scraped text and transcripts into standardized JSON schemas, splits long documents into token-bounded overlapping chunks, synthesizes hypothetical retrieval questions (HyDE), and coordinates multi-vector embeddings with pre-commit conflict probing.

- **Prerequisites**: `PHASE_01` (VectorStore foundation in `wikime-db`) and `PHASE_03` (extracted raw text/transcripts).
- **Definition of Done**: Automated ingestion pipeline (Flow A & Flow E) that structures raw content, partitions child chunks, synthesizes HyDE vectors, and pauses conflicting/contradictory records in `status: "PENDING_CONFLICT_RESOLUTION"`.

### Implementation Checklist
- [ ] **Step 4.1 [STEP_04_01]**: Deploy LiteLLM Proxy Gateway (`litellm-proxy`) managing API key rotation, provider load balancing, and internal model aliases (`ebrain-structurer`, `ebrain-embedding`, `ebrain-synthesis`).
- [ ] **Step 4.2 [STEP_04_02]**: Implement Structurer LLM prompt formatting raw transcripts and markdown into strictly validated `StructuredExtractionJSON` (`title`, `summary`, `key_entities`, `primary_topic`, `original_context`).
- [ ] **Step 4.3 [STEP_04_03]**: Implement Parent-Child Chunker utility: splits raw text/articles into overlapping 300–500 token chunks with token-boundary preservation.
- [ ] **Step 4.4 [STEP_04_04]**: Implement HyDE Generator LLM prompt: synthesizes 3–5 high-probability hypothetical user questions answered by the content.
- [ ] **Step 4.5 [STEP_04_05]**: Implement multi-vector embedding pipeline using `text-embedding-3-small`:
  - 1x vector for the synthesized summary.
  - Nx vectors for the individual 300–500 token chunks.
  - 3–5x vectors for the synthetic HyDE questions.
- [ ] **Step 4.6 [STEP_04_06]**: Implement Conflict & Overlap Evaluator utility:
  - Executes pre-commit k-NN probe against existing summary vectors in `VectorStore`.
  - Evaluates cosine similarity for Exact Overlap ($\ge 0.98$) and High Partial Overlap ($0.80 \le \text{score} < 0.98$).
  - Evaluates factual contradiction / rule collisions (NLI classification) between incoming statements and stored assertions.
  - Stages collided items as `status: "PENDING_CONFLICT_RESOLUTION"` and halts auto-commit, dispatching conflict event to client.
- [ ] **Step 4.7 [STEP_04_07]**: Wire the AI Structurer, Chunker, Conflict Gate, and Embedding pipeline to the Dispatcher and `VectorStore`, completing end-to-end ingestion (Flow A & Flow E).
- [ ] **Step 4.8 [STEP_04_08]**: Write end-to-end integration tests verifying that clean URLs commit with `status: "INDEXED"`, while exact duplicates, partial overlaps, and factual collisions correctly pause in `status: "PENDING_CONFLICT_RESOLUTION"`.

---

## Milestone 2: Conversational Retrieval Engine, Jev Filtering & SSE Streaming (`PHASE_05`)

**Scope**: Powers interactive conversational memory recall. Manages multi-turn conversation context in Redis, resolves coreferences into standalone queries, executes parent-child vector retrieval with item-level deduplication, applies discriminative relevance filtering via TypeSafe AI Jev, and synthesizes grounded answers streamed over Server-Sent Events (SSE).

- **Prerequisites**: `PHASE_01` (VectorStore) and `PHASE_04` (embedded knowledge base).
- **Definition of Done**: Real-time conversational search and retrieval pipeline (Flow B) that resolves pronouns across turns, retrieves and deduplicates parent context, eliminates hallucinations via Jev scoring ($\ge 0.80$), and streams grounded answers with source citations via SSE.

### Implementation Checklist
- [ ] **Step 5.1 [STEP_05_01]**: Configure Redis session cache (`redis-session-store`) managing sliding 5-turn chat history (`chat:history:{user_id}:{session_id}`) with 24-hour TTL.
- [ ] **Step 5.2 [STEP_05_02]**: Implement Query Condenser LLM prompt: rewrites multi-turn user follow-up questions into standalone, unambiguous search queries resolving all pronouns and coreferences.
- [ ] **Step 5.3 [STEP_05_03]**: Implement Vector Search execution: embeds standalone query via LiteLLM and queries `VectorStore` for Top 20 raw candidate child records with hard `user_id` isolation.
- [ ] **Step 5.4 [STEP_05_04]**: Implement Deduplication Gate: extracts unique `item_id`s across the Top 20 child hits, fetches the unified Parent JSON payload for each unique item, and consolidates parent context candidates.
- [ ] **Step 5.5 [STEP_05_05]**: Integrate TypeSafe AI Jev API discriminative filter: evaluates candidate parent chunks against the query using `Noul` probability scoring ($\ge 0.80$) to eliminate noise and isolate top 5 verified chunks.
- [ ] **Step 5.6 [STEP_05_06]**: Implement Streaming Synthesizer LLM prompt: grounds answer strictly on the verified parent chunks, adds custom guardrails, and appends formatted markdown source citations.
- [ ] **Step 5.7 [STEP_05_07]**: Implement `POST /api/v1/chat` streaming endpoint delivering tokens via Server-Sent Events (`text/event-stream`), committing completed turns to Redis history upon stream completion.

---

## Milestone 3: Enterprise Safety, PII Redaction & Llama Guard (`PHASE_08`)

**Scope**: Establishes perimeter defense and privacy protection across ingestion and recall edges. Strips PII and sensitive infrastructure secrets prior to vector storage, and neutralizes prompt injections, jailbreaks, and toxic generation via Llama Guard 3.

- **Prerequisites**: `PHASE_02` (API Gateway middleware hooks in `wikime-backend`) and `PHASE_05` (synthesis pipeline).
- **Definition of Done**: Hardened ingestion and retrieval pipelines with zero unredacted PII in vector storage, $\ge 98\%$ interception of prompt injections and jailbreaks, and zero user-perceptible TTFT latency impact during streaming.

### Implementation Checklist
- [ ] **Step 8.1 [STEP_08_01]**: Deploy containerized Llama Guard 3 (1B/8B quantized) and Prompt Guard 86M microservices behind LiteLLM Proxy.
- [ ] **Step 8.2 [STEP_08_02]**: Implement Ingestion PII Scrubber (Microsoft Presidio + custom regex/NER recognizers) stripping credit cards, SSNs, personal emails, phone numbers, and secrets/API keys before Structurer embedding.
- [ ] **Step 8.3 [STEP_08_03]**: Implement Reversible PII Vault tokenization for user notes (`ManualNoteDTO`) with AES-256-GCM encryption in Redis (`vault:pii:{user_id}:{item_id}`).
- [ ] **Step 8.4 [STEP_08_04]**: Implement Ingress Safety Cascade in API Gateway: Tier 0 Canary/Regex check (<3ms) $\rightarrow$ Tier 1 Prompt Guard 86M (<12ms) $\rightarrow$ Tier 2 Llama Guard 3 (<60ms) enforcing MLCommons S1–S16 hazard categories.
- [ ] **Step 8.5 [STEP_08_05]**: Implement Dual-Phase Egress Validation: real-time Sliding-Window Aho-Corasick canary/secret scanner (<1ms/chunk) paired with speculative async Llama Guard 3 validation with immediate socket termination on breach.
- [ ] **Step 8.6 [STEP_08_06]**: Write red-teaming integration test suite validating prompt injection blocking ($\ge 98\%$), zero PII vector leakage, and strict sub-100ms safety latency overhead.

---

## Milestone 4: Semantic Query Cache & Dynamic Frontier/SLM Routing (`PHASE_09`)

**Scope**: Minimizes latency and operational token costs by serving repeated queries from an in-memory vector cache and intelligently steering queries between ultra-fast SLMs and Frontier models based on query complexity.

- **Prerequisites**: `PHASE_01` (Vector store foundation) and `PHASE_05` (conversational synthesis).
- **Definition of Done**: $\ge 30\%$ cache hit rate on repeated queries returning answers in < 15ms at $0 token cost; $\ge 70\%$ of conversational recall queries successfully routed to Tier 1 SLM, cutting overall synthesis token expenditure by > 60%.

### Implementation Checklist
- [ ] **Step 9.1 [STEP_09_01]**: Deploy Pre-Retrieval Intent Classifier in API Gateway (<50ms SLA) executing 3-tier cascade (Tier 0 Regex, Tier 1 In-Process ONNX, Tier 2 Groq SLM) routing queries to `CHITCHAT`, `FACTUAL_RECALL`, `DIRECT_ACTION`, or `OUT_OF_SCOPE`.
- [ ] **Step 9.2 [STEP_09_02]**: Initialize Redis RediSearch Semantic Query Cache (`idx:semantic_cache`) with HNSW cosine similarity threshold ($\ge 0.95$ match = instant hit).
- [ ] **Step 9.3 [STEP_09_03]**: Implement $O(1)$ Reverse Dependency Invalidation Engine (`ebrain:cache:dep:{user_id}:{item_id}`) automatically purging cached query responses when related memories are deleted or modified.
- [ ] **Step 9.4 [STEP_09_04]**: Implement Composite Query Complexity Evaluator ($C = 0.35 L + 0.35 H + 0.30 I$) scoring syntactic length, multi-hop reasoning requirements, ambiguity, context document count, and contradiction flags.
- [ ] **Step 9.5 [STEP_09_05]**: Configure Dynamic Router in LiteLLM Proxy directing simple queries ($C < 0.65$) to `ebrain-slm-fast` (Groq / vLLM Llama 3.1 8B, TTFT < 150ms) and complex synthesis ($C \ge 0.65$) to `ebrain-frontier-deep` (Claude 3.5 Sonnet / GPT-4o).
- [ ] **Step 9.6 [STEP_09_06]**: Implement Speculative SLM Routing with early escalation: buffers initial tokens, detects refusal/low-logprob signals, transparently escalates to Frontier model, and emits `event: escalate` SSE frame.
