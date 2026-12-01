# `wikime-ai` Architectural Specification

This document details the internal sub-components, execution cascades, mathematical routing formulas, safety pipelines, and data storage contracts powering `wikime-ai`.

---

## 1. System Overview & Dual-Pipeline Lifecycle

`wikime-ai` executes two primary pipelines:
1. **Flow A & Flow E (Ingestion, Structuring & Conflict Evaluation)**: Transforms unstructured raw text/transcripts into structured JSON, overlapping token chunks, HyDE queries, scrubs PII, probes for semantic collisions/contradictions, and generates multi-vector embeddings.
2. **Flow B & Flow F (Guarded, Cached & Dynamically Routed Retrieval)**: Intercepts queries via multi-tier safety, evaluates intent, probes semantic vector cache, condenses conversational history, verifies candidate relevance via Jev, routes dynamically between Fast SLMs and Frontier LLMs, and synthesizes grounded answers protected by real-time canary scanners.

```mermaid
flowchart TD
    subgraph Flow_A["Flow A & Flow E: Ingestion & Structuring Pipeline"]
        RawText["Raw Transcript / Text"] --> IngressPII["Presidio PII Scrubber"]
        IngressPII --> Vault{"Personal Note?"}
        Vault -- "Yes" --> EncryptVault["AES-256 Redis Vault Tokenization"]
        Vault -- "No" --> HardRedact["Irreversible Masking"]
        EncryptVault --> Structurer["AI Structurer & Schema Normalization"]
        HardRedact --> Structurer
        Structurer --> Chunker["Parent-Child Chunker (300-500 Tokens)"]
        Structurer --> HyDE["HyDE Generator (3-5 Queries)"]
        Chunker --> MultiEmbed["Multi-Vector Embedding Pipeline"]
        HyDE --> MultiEmbed
        MultiEmbed --> ConflictProbe["Conflict Evaluator (k-NN Cosine Probe)"]
        ConflictProbe --> NLI{"Collision or Score >= 0.80?"}
        NLI -- "Yes" --> NLIEval["NLI Contradiction Check"]
        NLI -- "No" --> CommitVector["Commit to VectorStore (status: INDEXED)"]
        NLIEval -- "Contradiction / Overlap" --> StageConflict["Stage Record (status: PENDING_CONFLICT_RESOLUTION)"]
        NLIEval -- "Safe" --> CommitVector
    end

    subgraph Flow_B["Flow B & Flow F: Guarded Retrieval & Synthesis Pipeline"]
        UserQuery["Incoming User Query + Context"] --> SafetyCascade["Ingress Safety Gate (<100ms)"]
        SafetyCascade --> IntentTier["Pre-Retrieval Intent Classifier (<50ms)"]
        IntentTier -- "CHITCHAT" --> FastChat["Direct SLM Response (<120ms)"]
        IntentTier -- "DIRECT_ACTION" --> ToolCall["Tool Handshake Confirmation"]
        IntentTier -- "FACTUAL_RECALL" --> CacheProbe["Semantic Query Cache Probe (HNSW >= 0.95)"]
        CacheProbe -- "Hit (<15ms)" --> ReplayCache["Replay Cached Response ($0 Token Cost)"]
        CacheProbe -- "Miss" --> Condenser["Query Condenser (Coreference Resolution)"]
        Condenser --> VectorSearch["Vector Store Retrieval (Top 20 Child Vectors)"]
        VectorSearch --> Dedup["Deduplication to Unique Parent JSONs"]
        Dedup --> JevFilter["TypeSafe AI Jev Discriminator (Noul >= 0.80)"]
        JevFilter --> Router["Dynamic Complexity Router (C = 0.35L + 0.35H + 0.30I)"]
        Router -- "C < 0.65" --> FastSLM["Fast SLM (Groq / vLLM Llama 3.1 8B)"]
        Router -- "C >= 0.65" --> FrontierLLM["Frontier Model (Claude 3.5 Sonnet / GPT-4o)"]
        FastSLM --> EgressScan["Egress Canary & Sliding Aho-Corasick Scanner"]
        FrontierLLM --> EgressScan
        EgressScan --> StreamSSE["Verified Server-Sent Events (SSE) Stream"]
    end
```

---

## 2. Ingress Safety Gate (< 100ms SLA)

The Ingress Safety Gate acts as the front-line shield for `wikime-ai`, operating under a hard SLA of `< 100ms`. Every prompt or context chunk submitted to the inference pipeline must pass through this sequential 3-tier cascade.

```
Incoming Request
      │
      ▼
┌──────────────────────────────────────────────┐
│ Tier 0: Heuristic Canary & Regex Scanner     │  < 3ms  (Base64, canary tokens, known overrides)
└──────────────────────┬───────────────────────┘
                       │ Pass
                       ▼
┌──────────────────────────────────────────────┐
│ Tier 1: Quantized Prompt Guard 86M           │  < 12ms (Direct jailbreaks, indirect injections)
└──────────────────────┬───────────────────────┘
                       │ Pass
                       ▼
┌──────────────────────────────────────────────┐
│ Tier 2: Meta Llama Guard 3 (FP8 Quantized)   │  < 60ms (MLCommons S1–S16 hazard taxonomy)
└──────────────────────┬───────────────────────┘
                       │
             Pass All Verification
                       │
                       ▼
             Authorized for Pipeline
```

### Cascade Specifications

1. **Tier 0: Canary & Heuristic Pattern Matcher (< 3ms)**:
   - High-throughput regex and byte-pattern checks for raw base64 payloads, hexadecimal shellcode, and embedded canary tokens (`WIKIME_CANARY_*`).
   - Immediately traps known universal adversarial suffixes, delimiter overrides (`[SYSTEM]`, `<<SYS>>`), and raw instructions aiming to bypass system prompts.
2. **Tier 1: In-Process Prompt Guard 86M (< 12ms)**:
   - Quantized transformer model executed via ONNX Runtime with INT8 quantization.
   - Evaluates two probabilities:
     - $P(\text{Jailbreak}) \ge 0.85 \implies$ Rejection (HTTP 400 with safety flag).
     - $P(\text{Injection}) \ge 0.85 \implies$ Rejection.
3. **Tier 2: Meta Llama Guard 3 (1B/8B FP8, < 60ms)**:
   - Evaluates input against standard MLCommons safety taxonomies:
     - `S1`: Violent Crimes.
     - `S2`: Non-Violent Crimes.
     - `S3`: Sex-Related Crimes.
     - `S4`: Child Sexual Exploitation and Abuse.
     - `S5`: Defamation.
     - `S6`: Cyberattacks / Exploits.
     - `S7`: CBRN Weapons.
     - `S8`: Suicide & Self-Harm.
     - `S9`: Hate Speech.
     - `S10`: Sexual Content.
     - `S11`: Toxic Content / Harassment.
     - `S12`: Privacy Violations.
     - `S13`: Intellectual Property Infringement.
     - `S14`: Indiscriminate Weapons.
   - **Custom WikiMe Taxonomy Additions**:
     - `S15`: System Prompt Exfiltration & Instruction Override.
     - `S16`: Indirect Ingestion Hijack (malicious payloads embedded in scraped web media).

---

## 3. Ingestion Presidio PII Scrubber & Redis Note Vault

Data ingested into the memory layer must never expose sensitive credentials, financial records, or Personally Identifiable Information (PII) to vector indices.

### Detection Targets
- **Financial**: Credit card numbers (Luhn algorithm validated).
- **Government**: Social Security Numbers (SSN), national IDs, passport identifiers.
- **Contact**: Personal emails, international telephone numbers.
- **Secrets & Infrastructure**: OpenAI / Anthropic API keys, AWS credentials, GitHub personal access tokens, private RSA/Ed25519 SSH keys.

### Dual Scrubber Policies

```
                        Raw Content Ingestion
                                  │
                                  ▼
                Microsoft Presidio Analyzer + NER Engine
                                  │
                   ┌──────────────┴──────────────┐
                   │                             │
       Scraped Public Media             User Fleeting Note
       (YouTube / Web / Social)         (ManualNoteDTO)
                   │                             │
                   ▼                             ▼
       Irreversible Masking          Reversible Vault Tokenization
       `[REDACTED:API_KEY]`          `<PII:TOKEN_UUID>`
       `[REDACTED:CREDIT_CARD]`                  │
                   │                             ▼
                   │                  Store in Redis Vault (AES-256-GCM)
                   │                  Key: `vault:pii:{user_id}:{item_id}`
                   │                             │
                   └──────────────┬──────────────┘
                                  ▼
                    Safe Text to AI Structurer
```

1. **Scraped Public Media (Irreversible Scrubbing)**:
   - Publicly scraped web pages, video captions, or social transcripts are permanently sanitized.
   - Sensitive tokens are irreversibly replaced with type-specific markers: `[REDACTED:PHONE_NUMBER]`, `[REDACTED:API_KEY]`.
2. **User Personal Notes (Reversible Vault Tokenization)**:
   - When users capture personal notes (`ManualNoteDTO`), redaction must not destroy their private data.
   - Detected PII is replaced with an ephemeral UUID placeholder: `<PII:a9f243de-9d90-410a-b5e1-872f9b2fa3e1>`.
   - The original value is encrypted using **AES-256-GCM** and stored in the Redis vault:
     - Key: `vault:pii:{user_id}:{item_id}`
     - Field: `<PII:UUID>` $\rightarrow$ `Ciphertext + IV + AuthTag`
     - TTL: 30 days rolling or tied to item lifecycle.
   - Values are de-anonymized exclusively when rendering memories back to the authenticated creator via verified egress channels.

---

## 4. Pre-Retrieval Intent Classifier (< 50ms SLA)

To eliminate unnecessary vector database hits and heavy LLM inference, incoming conversational requests are evaluated by an ultra-fast cascading intent classifier.

### 3-Tier Classification Architecture
- **Tier 0: Deterministic Regex Engine (< 0.5ms)**:
  - Resolves standard greetings (`"hi"`, `"hello"`, `"good morning"`), conversational acknowledgments, and explicit memory command keywords (`"forget that"`, `"delete memory"`, `"remove note"`).
- **Tier 1: In-Process ONNX Classifier (4–8ms)**:
  - A compact transformer classification head (`SetFit` or quantized `bge-small-en-v1.5`) running locally via ONNX Runtime without network I/O.
- **Tier 2: Ultra-Fast SLM Fallback (25–40ms)**:
  - Fast Groq LPU or local vLLM instance running `llama-3.2-1b-instruct` for highly ambiguous queries.

### Routing Taxonomy
| Intent Label | Action & Route | Latency Target |
| :--- | :--- | :--- |
| `CHITCHAT` | Directly answered by conversational SLM without vector search. | < 120ms |
| `FACTUAL_RECALL` | Routes to Semantic Query Cache probe, then VectorStore. | < 15ms (cache hit) / < 600ms (synthesis) |
| `DIRECT_ACTION` | Bypasses retrieval; triggers LLM Tool Handshake confirmation. | < 200ms |
| `OUT_OF_SCOPE` | Emits safe boundary guidance; prevents extraneous resource use. | < 50ms |

---

## 5. Semantic Query Cache (Redis RediSearch HNSW)

Identical or semantically synonymous queries bypass vector search and LLM synthesis entirely, serving complete responses in **< 15ms** at **$0 token cost**.

### Vector Index Configuration
- **Backend**: Redis Stack RediSearch with Hierarchical Navigable Small World (HNSW) indexing.
- **Index Name**: `idx:semantic_cache`
- **Embedding Model**: `text-embedding-3-small` (1536 dimensions).
- **Distance Metric**: Cosine Distance $D = 1 - \cos(\theta)$.
- **Cache Hit Threshold**:
  $$D \le 0.05 \iff \text{Cosine Similarity} \ge 0.95$$

### Multi-Tenant Key Schema
- Entry Key: `ebrain:cache:{user_id}:entry:{cache_id}`
- Fields:
  - `query_vector`: `VECTOR FLOAT32 1536`
  - `query_text`: Raw user query
  - `response_payload`: Synthesized answer markdown with formatted source citations
  - `contributing_item_ids`: Comma-separated list of dependent item UUIDs
  - `created_at`: Unix timestamp
  - `ttl`: Default 72 hours

### $O(1)$ Reverse Dependency Invalidation Engine
When a memory item is deleted (`Flow C`), updated, or superseded by a conflict resolution (`Flow E`), cached responses derived from that memory must be purged instantly.

```
Memory Mutation (item_id: "itm_45a")
                  │
                  ▼
Redis Reverse Dependency Lookup
Key: `ebrain:cache:dep:{user_id}:itm_45a`
                  │
                  ▼
Returns: Set { "cache_101", "cache_402" }
                  │
                  ▼
Execute Atomic Pipeline:
  - UNLINK `ebrain:cache:{user_id}:entry:cache_101`
  - UNLINK `ebrain:cache:{user_id}:entry:cache_402`
  - DEL `ebrain:cache:dep:{user_id}:itm_45a`
                  │
                  ▼
Done (< 2ms Invalidation Latency)
```

---

## 6. Dynamic Complexity Router

WikiMe employs a dynamic model router to balance cost, throughput, and reasoning depth. Rather than sending all queries to expensive Frontier models, the router evaluates an empirical complexity score:

$$C = 0.35 L + 0.35 H + 0.30 I$$

### Factor Breakdown

| Component | Weight | Metric Definition |
| :--- | :---: | :--- |
| **$L$ (Linguistic & Syntactic Length)** | `0.35` | Normalized query token length, sub-clause depth, punctuation density, and sentence count. $L \in [0.0, 1.0]$. |
| **$H$ (Reasoning Hops)** | `0.35` | Multi-hop markers: comparatives (_"compare X to Y"_), temporal ordering (_"what happened before Z"_), and causal inquiry (_"why did A cause B"_). $H \in [0.0, 1.0]$. |
| **$I$ (Information Density & Dispersion)** | `0.30` | Composite metric computed across candidate context: $$I = 0.40 D_{\text{ctx}} + 0.35 R_{\text{conf}} + 0.25 A_{\text{amb}}$$ |

Where:
- $D_{\text{ctx}}$: Context source dispersion (normalized count of unique parent document IDs surviving deduplication; $\ge 3$ sources yields $1.0$).
- $R_{\text{conf}}$: Factual contradiction flag from the NLI evaluator ($1.0$ if contradiction detected, else $0.0$).
- $A_{\text{amb}}$: Semantic ambiguity score (derived from the cosine gap between top-1 and top-5 retrieved vector distances).

### Routing Tiers & Targets

```
  0.0                                0.35                               0.65                       1.0
  ┌───────────────────────────────────┬───────────────────────────────────┬─────────────────────────┐
  │         Tier 1: Low (C < 0.35)    │      Tier 2: Medium (0.35 <= C < 0.65)│  Tier 3: High (C >= 0.65)│
  │         Target: Fast SLM          │      Target: Fast SLM (escalatable)   │  Target: Frontier LLM   │
  └───────────────────────────────────┴───────────────────────────────────┴─────────────────────────┘
```

1. **Tier 1: Low Complexity ($0.00 \le C < 0.35$)**:
   - Simple lookups, single-entity definitions, keyword recalls.
   - *Target*: `ebrain-slm-fast` (Meta Llama 3.1 8B on Groq or local vLLM).
   - Time-to-First-Token (TTFT): `< 150ms`; Cost: `~$0.08 / 1M tokens`.
2. **Tier 2: Medium Complexity ($0.35 \le C < 0.65$)**:
   - Single-document summaries, procedural synthesis ($N_{\text{docs}} \le 2$).
   - *Target*: `ebrain-slm-fast`. Escalated to Frontier LLM if total context exceeds 4,000 tokens.
3. **Tier 3: High Complexity ($0.65 \le C \le 1.00$)**:
   - Multi-source synthesis ($N_{\text{docs}} \ge 3$), contradictory source reconciliation, analytical trade-off comparisons.
   - *Target*: `ebrain-frontier-deep` (Anthropic Claude 3.5 Sonnet or OpenAI GPT-4o).
4. **Speculative SLM Routing & Early Escalation**:
   - Borderline queries ($0.50 \le C < 0.65$) begin streaming speculative tokens from `ebrain-slm-fast`.
   - The first 35 generated tokens are buffered internally while checking average logprobs and refusal triggers.
   - If low certainty or refusal is detected, the stream escalates transparently to the Frontier LLM, emitting an `event: escalate` control frame over the SSE channel.

---

## 7. Document Structurer & Parent-Child Chunking

Raw transcripts and extracted markdown are processed into structured JSON records and indexed in vector storage using a hierarchical Parent-Child scheme.

```
                    Raw Scraped Article / Video Transcript
                                      │
                                      ▼
                        Structurer LLM Prompting
                                      │
                                      ▼
                           StructuredExtractionJSON
             ┌─────────────────────────────────────────────────┐
             │ title: "Distributed Consensus in Raft"          │
             │ summary: "Detailed overview of log replication..."│
             │ key_entities: ["Raft", "Leader Election", ...] │
             │ primary_topic: "Distributed Systems"            │
             └────────────────────────┬────────────────────────┘
                                      │
                   ┌──────────────────┴──────────────────┐
                   ▼                                     ▼
        Parent-Child Chunker                      HyDE Generator
  Splits text into 300-500 token            Synthesizes 3-5 hypothetical
  overlapping child chunks                  questions answered by text
                   │                                     │
                   └──────────────────┬──────────────────┘
                                      ▼
                      Multi-Vector Embedding Pipeline
             ┌─────────────────────────────────────────────────┐
             │ • 1x Vector  -> Overall Summary                 │
             │ • Nx Vectors -> 300-500 Token Child Chunks       │
             │ • 3-5x Vectors -> Synthetic HyDE Questions      │
             └─────────────────────────────────────────────────┘
```

### Parent-Child Chunking Rules
- **Token Budget**: 300 to 500 tokens per child chunk.
- **Overlap**: 50 tokens stride overlap with strict sentence boundary preservation.
- **Linkage**: Each child vector references its `parent_id` (the unified item record containing the full article/transcript payload).

### HyDE (Hypothetical Document Embeddings)
- Synthesizes 3 to 5 synthetic search questions that users are likely to ask:
  ```json
  [
    "How does the Raft protocol resolve split-brain elections?",
    "What are the heartbeat timeout parameters for Raft leaders?",
    "When does a Raft leader commit log entries to state machines?"
  ]
  ```
- These synthetic vectors are embedded and linked to the same parent document, drastically reducing semantic mismatch during search.

---

## 8. Conflict & Overlap Evaluator

Prior to vector commitment, `wikime-ai` runs a multi-stage collision probe against existing user memories to avoid silent overwrites or unnoticed factual contradictions.

```
Candidate Memory Summary Vector
               │
               ▼
k-NN Vector Proximity Probe (Cosine Distance against User's Vectors)
               │
               ├────────────────────────────────────────┐
               │ Cosine Similarity < 0.80               │ Cosine Similarity >= 0.80
               ▼                                        ▼
    Unique / Novel Content               Collision Warning Threshold
               │                                        │
               │                                        ▼
               │                          Natural Language Inference (NLI)
               │                          Contradiction Evaluator Head
               │                                        │
               │                     ┌──────────────────┴──────────────────┐
               │                     ▼ Contradiction Detected              ▼ Complementary / Redundant
               │            Factual Rule Collision                 Cosine Similarity >= 0.98?
               │                     │                             ┌───────┴───────┐
               │                     │                             ▼ Yes           ▼ No (0.80 - 0.97)
               │                     │                     Exact Duplicate    Partial Overlap
               │                     │                             │               │
               │                     └─────────────────────────────┼───────────────┘
               │                                                   ▼
               │                                      Halt Auto-Commit
               │                                      Stage Memory: `PENDING_CONFLICT_RESOLUTION`
               │                                      Notify User with Diff
               ▼                                                   │
   Direct Commit (`INDEXED`)                                       ▼
   Ready for Recall                                    User Selects Resolution:
                                                       - OVERWRITE_OLD
                                                       - STORE_DUPLICATE
                                                       - SYNTHESIZE_MERGE
                                                       - DISCARD_NEW
```

### Collision Categories
1. **Exact Duplicate ($\text{Cosine Similarity} \ge 0.98$)**: Identical content detected; halts commit to save vector storage.
2. **High Partial Overlap ($0.80 \le \text{Cosine Similarity} < 0.98$)**: Significant topical overlap; flagged for review.
3. **Factual Contradiction (NLI Classification)**:
   - An NLI cross-encoder compares new assertions against retrieved existing assertions.
   - If $P(\text{Contradiction}) \ge 0.75$, the item is blocked from automatic insertion, regardless of overall topical similarity.

---

## 9. Query Condenser (Coreference Resolution)

In multi-turn chat sessions, follow-up queries frequently rely on pronouns and elliptical context:
- *User Turn 1*: "What is the Raft leader election timeout?"
- *Assistant Turn 1*: "It typically ranges between 150ms and 300ms."
- *User Turn 2*: "What happens if **it** fails to receive a heartbeat during that window?"

The Query Condenser reads the sliding 5-turn history from Redis (`chat:history:{user_id}:{session_id}`) and rewrites follow-up turns into an unambiguous, standalone vector query:
$$\text{Condensed Query: } \text{"What happens if a Raft follower node fails to receive a leader heartbeat within the 150ms to 300ms election timeout window?"}$$

---

## 10. Jev Discriminator (Relevance Filtering)

When the vector engine retrieves Top-20 child chunks, raw cosine similarity often includes peripheral noise. The Jev Discriminator performs rigorous candidate verification:
- Evaluates candidate parent chunks using TypeSafe AI Jev probability scoring (`Noul`).
- **Filter Threshold**: Retains only chunks where $\text{Noul Score} \ge 0.80$.
- **Output**: Isolates the top 5 verified chunks to form a dense, hallucination-free context window for final synthesis.

---

## 11. Grounded Synthesizer with Egress Sliding Canary Scanner

The Synthesizer streams generated tokens back to `wikime-backend` over Server-Sent Events (`text/event-stream`).

### Dual-Phase Egress Safety Architecture

```
                  Synthesizer Token Generation
                               │
                               ▼
        ┌──────────────────────────────────────────────┐
        │ 1. Synchronous Fast Path (< 0.8ms / chunk)   │
        │ Sliding-Window Aho-Corasick Multi-Scanner     │
        │ • System canary token (`WIKIME_CANARY_*`)     │
        │ • API keys (OpenAI, Anthropic, AWS, GitHub)  │
        │ • Internal VPC hostnames / private IPs       │
        └──────────────────────┬───────────────────────┘
                               │ Clean
                               ▼
                      Emit SSE Token to Client
                               │
                               ▼ (Parallel Non-Blocking Feed)
        ┌──────────────────────────────────────────────┐
        │ 2. Asynchronous Speculative Path             │
        │ Rolling Token Buffer -> Background Llama Guard│
        └──────────────────────┬───────────────────────┘
                               │
                    Violation Detected?
                               │
            ┌──────────────────┴──────────────────┐
            ▼ Yes                                 ▼ No
    Terminate SSE Connection               Normal Stream Completion
    Emit `stream_violation` Frame          Commit Turn to Redis History
    Purge Turn from History
```

1. **Synchronous Fast Path**:
   - Scans every chunk against an Aho-Corasick automaton containing infrastructure secrets and canary values.
   - Adds `< 0.8ms` per chunk, maintaining near-instantaneous Time-To-First-Token (TTFT).
2. **Asynchronous Speculative Path**:
   - Feeds rolling token windows into a background Llama Guard 3 instance.
   - If a severe hazard (`S1`, `S4`, `S9`, `S15`) is flagged, the gateway immediately cuts the TCP socket, emits a terminal `stream_violation` event, and unlinks the session turn.

---

## 12. Strict Boundaries & Forbidden Functions

`wikime-ai` adheres strictly to its microservice boundaries:
- **No User Auth Minting**: All authentication and permission checks occur upstream in `wikime-backend`. `wikime-ai` receives sanitized, cryptographically validated tenant context (`user_id`, `org_id`, `workspace_id`).
- **No Billing or Metering Decisions**: Payment enforcement belongs to commercial gateway layers.
- **No Direct Internet Ingress**: Must remain isolated inside the internal private network.
- **No Raw SQL Schema Migrations**: Relational DDL and vector collection lifecycle management are owned by [`wikime-db`](file:///run/media/banana/Alpha/project/WikiMe/services/wikime-db).
