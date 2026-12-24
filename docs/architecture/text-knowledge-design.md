# Text Knowledge Layer: Accuracy-First Design

**Status:** Approved target design, not implemented by this documentation change. **Documentation task:** V1_041. **Approved:** 2026-12-13.

This is the canonical target for pasted-text ingestion and saved-knowledge answering. It supersedes conflicting target descriptions in older architecture drafts. Service documents retain explicitly labeled implemented-baseline contracts until runtime changes are delivered. A completed documentation task does not mean this design is deployed.

## 1. Product decisions and scope

- Support personal notes and technical text in English, Hinglish, and mixed scripts.
- Prioritize accuracy over extra model calls and response latency.
- `/upload <text>` explicitly saves knowledge; ordinary chat asks questions. Conversation history is not automatically a saved knowledge source.
- Review every submission before indexing; provide optional assertion/source inspection and explicit factual corrections.
- Preserve disagreements with dates and sources. Only explicit user decisions supersede assertions or memories; the newest upload is not automatically authoritative.
- Answer exclusively from saved evidence. Ask clarification when intent is ambiguous; abstain or report missing parts when evidence is insufficient.
- Generate and verify a complete answer before displaying its text progressively. Show processing status while waiting.
- Reels, scraping, file-extraction upgrades, model training, and external-knowledge fallback are outside this redesign. Existing file features are not removed.

Accuracy has three separately measurable parts: faithful preservation/extraction, retrieval of the required evidence, and supported answers with valid citations. No component has an established percentage contribution. Measure marginal effects through controlled ablations; percentages cannot be inferred from architecture.

## 2. Implemented baseline and known gaps

Static inspection found useful existing foundations: original-text chunks, structural chunking, PostgreSQL jobs, user review, versioned records, Qdrant + PostgreSQL full-text search, RRF, reranking, tenant/current-version checks, and SSE cancellation. These are repository capabilities, not a live deployment readiness claim.

| Stage | Existing strength | Gap / target change |
| --- | --- | --- |
| Capture | Durable jobs and retained drafts | Keep save intent distinct from chat; clearly show searchable status |
| Normalization | Original text available | AI hashes case-fold and collapse whitespace; backend hashing differs. Use one exact-source hash contract |
| Tokenization | Offline operation | Regex fallback omits non-ASCII letters; reconstruction can lose text. Require lossless Unicode handling |
| Chunking | Heading/paragraph/sentence boundaries | Improve parent links, contextual prefixes, overlap, source coverage, and meaningful boundaries |
| Extraction | Structured JSON and map-reduce | Valid JSON is not factual support. Preserve section assertions and verify them against original evidence |
| Conflicts | User decisions and pre-publish checks | Summary similarity >=0.90 can miss conflicting individual facts. Retrieve assertion-level candidates |
| Merging | Reviewable draft | Existing prompt may favor incoming corrections. Preserve both sources unless explicitly resolved |
| Summary retrieval | Multiple vector roles | Summary hits map to chunk zero. Route to child search instead |
| Reranking | Dedicated cross-encoder | Fixed threshold has no demonstrated calibration; sigmoid scores are not correctness probabilities |
| Context | Bounded passages and neighbor expansion | Anchors may fill all eight slots, preventing expansion; assess question coverage |
| Answering | Grounding prompt | Answers stream before factual verification; add a pre-display gate |
| Citations | References resolve to database passages | Fallback attaches passages when citation labels are absent; require claim-specific support |
| Evaluation | Deterministic isolation/version tests | Mock embeddings, rankings, and answers do not establish real-model accuracy |
| Documentation | Detailed baseline contracts | Historical LiteLLM/Jev/HyDE/Redis designs and newer baseline differ; label status explicitly |

The Unicode issue was reproduced with the fallback regex on Devanagari and accented Latin text. Other findings are static-inspection findings, not measured production error rates. Source locations: `services/wikime-ai/app/chunking/chunker.py`, `app/conflicts/rules.py`, `app/conflicts/evaluator.py`, `app/rag/retriever.py`, `app/rag/pipeline.py`, `tests/test_eval_rag.py`, and backend `app/knowledge/storage.py`.

## 3. Architecture and core technologies

```mermaid
flowchart TD
    U[User] --> W[Next.js web client]
    W --> B[FastAPI backend: auth and workflow APIs]
    B --> P[(PostgreSQL: authoritative state)]
    P --> J[Durable knowledge worker]
    J --> S[Preserve and parse source]
    S --> E[Extract assertions and verify evidence]
    E --> C[Compare related assertions]
    C --> R[User review and explicit corrections]
    R --> I[Publish approved version and index build]
    I --> P
    I --> Q[(Qdrant: derived vectors)]
    B --> Plan[Interpret question or clarify]
    Plan --> Search[Hybrid retrieval and reranking]
    P --> Search
    Q --> Search
    Search --> Assess[Assemble and assess evidence]
    Assess --> Draft[Draft answer]
    Draft --> Verify[Verify claims and citations]
    Verify --> Display[Deliver approved answer progressively]
```

| Technology | Responsibility |
| --- | --- |
| Next.js / React / TypeScript | Capture, review, corrections, clarification, source inspection, answer display |
| FastAPI | Authenticated public APIs and internal HTTP/SSE model service |
| Python AsyncIO | Bounded concurrency and cancellation; code controls workflow transitions |
| Pydantic v2 | Typed model outputs and API contracts; schema validation is distinct from semantic verification |
| `httpx.AsyncClient` | Pooled NVIDIA calls, deadlines, bounded retries, cancellation |
| PostgreSQL / Neon + `asyncpg` | Canonical sources, revisions, assertions, jobs, ownership, conversations, active publication pointers |
| PostgreSQL full-text search | Lexical matching; current `ts_rank_cd` is not BM25 |
| Qdrant | Derived semantic vectors, tenant filters, deterministic upserts |
| Generation model | Extraction, comparison, planning, drafting, verification |
| Embedding model | Passage/query vector representations |
| Cross-encoder reranker | Query–passage relevance ranking |
| SSE | Pipeline status and progressive delivery after verification |
| Pytest / Vitest / Playwright | Backend invariants, UI behavior, end-to-end journeys |

Retain the repository's model configuration as the initial benchmark baseline: `nvidia/nemotron-3.5-super-vl-120b-a12b` for generation, `nvidia/nemotron-3.5-embed-1b` for 2,048-dimensional embeddings, and `nvidia/nemotron-3.5-rerank-1b` for reranking. Provider availability, supported tokenizer, request limits, and role capabilities must pass readiness checks before runtime rollout.

Reuse existing `STRUCTURE_MODEL`, `CONFLICT_MODEL`, `ANSWER_MODEL`, `EMBEDDING_MODEL`, and `RERANK_MODEL`. Add configurable `QUERY_MODEL` and `VERIFY_MODEL`, initially sharing the generation baseline. Specialized calls are not autonomous agents and do not require separate deployments. Existing provider Protocol interfaces remain the abstraction boundary. Do not add an agent framework solely for orchestration.

Exact target system prompts and output contracts are in [Text knowledge prompts](text-knowledge-prompts.md).

## 4. Ingestion: preserve, understand, review, publish

### 4.1 Immutable source and hashing

Store the exact submitted text as an immutable source revision. Keep normalized text, translations, summaries, and merged presentations separate. Preserve case, indentation, punctuation, line breaks, identifiers, numbers, units, original language, negation, and exceptions.

Use SHA-256 of submitted UTF-8 content for exact duplicates. Keep optional normalized fingerprints separate and label them approximate. Share the exact-hash implementation across capture, editing, confirmation, merging, and rebuilding. Ingestion time and explicitly stated effective time are different fields; never infer that an assertion became true when it was saved.

Maintain original character offsets and reversible mapping for any normalization. Internal spans use Unicode code points and half-open ranges `[start, end)`. Backend-resolved excerpts/highlights avoid assuming Python offsets equal JavaScript UTF-16 offsets. A noncontiguous chunk has multiple spans, not a fabricated continuous quotation.

### 4.2 Structural parsing and chunking

Recognize headings, paragraphs, lists, fenced code, and plain-text tables. Keep short notes whole. Start with a 400-token target, 600-token hard maximum, and up to 50 tokens of boundary overlap. Split oversized structures at valid boundaries and retain necessary table headers, code language, and heading context as derived metadata.

Pin tokenizer artifacts in the application image; validate compatibility with actual provider token limits. Never reconstruct text through the lossy regex fallback. If an exact provider tokenizer is unavailable, use a lossless splitter with conservative validated request limits. Chunk and full-prompt budgets must reserve output tokens and count metadata as well as source text.

Each chunk stores source revision, spans, parent section, ordered chunk index, and neighbor links. Verify every meaningful source segment is represented. Chunk size is an initial default to benchmark, not a universal optimum.

Maintain five representations:

| Representation | Purpose |
| --- | --- |
| Exact source | Authoritative evidence |
| Source-preserving chunk | Quotation and retrieval |
| Context-enriched chunk | Indexing with title, heading path, and verified local context |
| Summary | Navigation and document routing, not replacement evidence |
| Evidence-linked assertions | Precise recall, temporal interpretation, conflict checks |

Use deterministic title/heading prefixes first. Generate extra context only for ambiguous chunks; verify factual additions or omit them. Embed the retrieval prefix plus original chunk, while citations resolve to original spans.

### 4.3 Evidence-linked extraction

Generate title, summary, topics, entities, and assertions. An assertion records text, kind, evidence, subject/relation/value where supported, polarity, conditions, quantities/units, attribution, explicit temporal scope, and verification status.

Distinguish a preference ("I prefer PostgreSQL"), hypothesis ("We may move"), dated fact asserted by the source ("We moved on December 10"), question, instruction, and decision. Do not flatten all of them into asserted facts.

For long sources, persist section extractions and evidence before summary reduction. Perform deterministic quotation/span/identifier checks followed by semantic support checks. Unsupported generated assertions are excluded from retrieval aids and surfaced as review warnings; original text remains intact. A source-backed assertion is not a guarantee of real-world truth.

### 4.4 Review and correction

Every submission reaches review before indexing. Allow title/summary editing and optional expansion of assertions with original excerpts. Summary edits change a description; a factual correction creates explicit user-authored evidence with provenance. Reanalyze affected assertions and conflict checks after corrections. A changed source revision invalidates prior analysis and decisions tied to that revision.

Require current-revision analysis before confirmation. Preserve draft input on recoverable failures. Retain the existing seven-day unconfirmed-draft expiration policy and communicate it in review; source immutability does not override draft expiry or explicit user deletion.

### 4.5 Conflict candidates and decisions

Collect a tenant-scoped union of exact hashes, distinctive entities/identifiers, lexical assertion matches, dense assertion/chunk matches, and summary matches. Whole-document cosine >=0.90 must not gate comparison.

Compare supported assertions for duplicates, complementary details, same-scope/time contradictions, historical change, unrelated content, or uncertainty. Cosine is a retrieval score, not a percent overlap or truth probability.

Mandatory resolution applies to exact duplicates and supported same-scope contradictions. Complementary information is a non-blocking relationship notice. Uncertain comparisons are shown as uncertain, not factual contradiction claims.

- `KEEP_BOTH`: retain evidence and the disagreement relationship for answering.
- `REPLACE_EXISTING`: explicitly supersede the selected assertion or memory; preserve version lineage.
- `MERGE`: retain both sources and produce a derived combined presentation; unresolved contradictions remain attributed.
- `DISCARD_NEW`: discard only the new draft.

Apply the same checks at publication against changes since analysis. Do not treat an incoming upload as an authoritative correction without the user's decision.

### 4.6 Canonical storage and index generations

Extend the existing PostgreSQL model with source revisions/blocks, evidence-linked assertions, assertion relationships, section/chunk provenance, and index-build manifests. This document defines logical records, not an already deployed migration or fixed migration number.

| Record | Required information |
| --- | --- |
| Source revision | Exact text, hash, workspace/owner, ingestion time, predecessor |
| Source block | Type, heading path, exact offsets |
| Assertion | Typed statement, evidence, attribution, temporal scope, verification |
| Relationship | Duplicate/conflict/change/supersession links and user resolution |
| Memory version | Approved presentation and linked source revisions |
| Chunk | Original spans/text, section, neighbors, verified retrieval context |
| Index build | Parser/tokenizer/prompt/model versions, source revision, expected counts, state |
| Answer | Approved text, claim-to-evidence mappings, verification result |

Qdrant payloads include `workspace_id`, `user_id`, `memory_version_id`, `source_revision_id`, `chunk_id`, `vector_role`, and `index_build_id`. Use `input_type=passage` for indexed content and `input_type=query` for queries. Keep summary and chunk vector roles distinct. Original evidence remains canonical in PostgreSQL.

There is no cross-database transaction. Use `PENDING -> BUILDING -> VALIDATED -> ACTIVE` with `FAILED` for failed builds: durable job/manifest, deterministic Qdrant upsert, count/reference checks, PostgreSQL active-pointer switch, then asynchronous old-vector cleanup. Retrieval accepts only active builds. Reconcile interrupted work through durable jobs. Propagate explicit deletion and supersession to all derived indexes/caches.

## 5. Answering: understand, retrieve, verify, deliver

### 5.1 Query planning

Retain the original question, standalone interpretation, exact terms, time scope, intent, and at most three subquestions. History resolves references only; it is not independent evidence. Preserve names, numbers, identifiers, and negation. Ask one concise clarification if different plausible meanings change the answer materially.

Use at most four retrieval variants including the original. For Hinglish/mixed-script input, optionally add an English paraphrase without translating identifiers or dropping negation. Query expansion must not invent facts.

### 5.2 Hybrid retrieval and document routing

Per variant, retrieve up to 40 dense and 40 lexical candidates; include scoped exact-identifier matches. Fuse by stable chunk identity using `RRF = sum(1 / (60 + rank))`. Verify owner, workspace, deletion state, active memory version, and active index build before reranking up to 80 candidates.

A summary hit nominates a document for within-document child retrieval; never substitute its first chunk. Retain PostgreSQL FTS initially. Benchmark BM25 independently before introducing a dependency. Use exact-term retrieval for punctuation-sensitive identifiers that FTS may tokenize differently.

### 5.3 Reranking and evidence assembly

Rerank against the original question and relevant subquestions. Preserve raw scores and documented transformations. Calibrate relevance thresholds using real labels; sigmoid scores are not confidence that the answer is correct.

Select evidence for question coverage, relevance, diversity of distinct facts, temporal context, and disagreements. Deduplicate overlapping source spans. Start with up to 12 passages / 10,000 evidence tokens, further bounded by model capacity and output reserve. Reserve slots for context expansion. Neighbors are evaluated independently or labeled context; do not inherit anchor relevance scores.

For exhaustive questions such as "list all", perform a scoped complete scan where feasible. Top-k results cannot justify completeness; qualify the answer when complete coverage cannot be established.

### 5.4 Sufficiency and bounded repair retrieval

Classify each subquestion as supported, partially supported, conflicting, ambiguous, or unsupported. Allow one extra saved-knowledge retrieval round for a specified missing relation or source-grounded entity. No web fallback and no unbounded loops.

Answer supported parts, expose disagreements, clarify ambiguous intent, and report unsupported parts. A provider/search outage is an error, not evidence that the knowledge does not exist.

### 5.5 Answer draft and verification gate

Generate a complete structured draft internally with factual claims and explicit evidence IDs. Check valid references, source versions, support for each claim, numbers/units/dates, polarity, qualifications, attribution, requested question coverage, and unresolved contradictions.

Allow one bounded semantic repair, distinct from one JSON-format repair. Verify the repaired draft again. If it remains unsupported, return supported portions only when independently verifiable, otherwise report inability to answer reliably. Remove citation fallback; a real source attached to an answer does not establish support.

The verifier is fallible. Using the same base model can produce correlated errors; measure verification quality against human labels. No model-based gate guarantees perfect correctness.

### 5.6 SSE and public interfaces

Keep ingestion/chat endpoints and existing SSE `status`, `token`, `citation`, `no_answer`, `error`, `done`. Add `clarification` and stages `understanding`, `retrieving`, `checking_evidence`, `generating`, `verifying`.

Add source revision, assertion evidence, extraction warnings, and analysis freshness to draft review. Add explicit correction operations. Citations carry source revision, chunk ID, original spans, and supported answer-claim IDs.

Emit status while processing, then approved answer text progressively through `token`. This is progressive delivery of a verified completed answer, not live upstream token streaming. Do not expose draft text or private reasoning. Persist only approved answers, retaining temporary-chat non-persistence semantics.

## 6. Runtime and operational design

Use existing provider Protocols and repositories. Code, not prompts, controls permissions, workflow transitions, retrieval bounds, and publication. Reuse PostgreSQL leased jobs/heartbeats and checkpoints keyed to source revision and processing version. Resume completed stages safely rather than repeating every call.

Structured calls use low temperature and schema validation; preserve the existing single JSON repair limit. Retry transient rate-limit/network/provider failures within bounded deadlines, not invalid credentials or invalid user input. Cancel provider work on chat cancellation. Keep ingestion queued so large jobs do not monopolize active-chat capacity; use the existing concurrency limit as the baseline to measure.

Record stage latency, model/prompt versions, token usage, candidate counts, evidence coverage, index build, verification outcomes, and typed errors. Do not log source text, full prompts, or hidden reasoning by default. Use consented diagnostic samples for quality investigations.

Do not require Redis, GraphRAG, a graph database, fine-tuning, semantic answer caching, or an agent framework initially. Retain all tenant/ownership checks for assertions, source lookup, exact-term retrieval, and verification, not just vectors.

## 7. Evaluation and acceptance

Keep mocks for deterministic control-flow and isolation tests. Add a separate real-provider benchmark with actual embeddings, reranking, generation, and human-reviewed evidence labels. Synthetic expected rankings/answers cannot establish accuracy.

Initial set: 300 questions, split by document family into development and held-out sets:

| Category | Count |
| --- | --- |
| Direct factual lookup | 80 |
| Paraphrase and English/Hinglish retrieval | 50 |
| Cross-note comparison/explanation | 50 |
| Temporal/correction/conflict | 40 |
| Unanswerable/partial evidence | 40 |
| Ambiguity/adversarial/exact identifiers | 40 |

Label required spans, acceptable answers, missing information, and forbidden assertions. Measure source coverage, extraction precision, evidence recall before/after reranking, multi-part coverage, answer correctness/completeness, citation support/coverage, unsupported claims, abstention and over-abstention, clarification usefulness, latency, and cost.

Initial held-out release targets (targets, not production guarantees):

- Zero deterministic source-loss and tenant-isolation failures.
- At least 95% direct-question evidence recall.
- At least 90% complete-evidence recall for multi-part questions.
- At least 95% supported factual claims and citation support.
- At least 95% correct abstention on unanswerable questions.
- At most 5% unnecessary abstention on answerable questions.

Report sample counts, uncertainty, and language/category breakdowns. Evaluate changes through ablations: baseline, contextual chunks, identifier retrieval, query variants, child routing, evidence coverage, then verification. Do not present synthetic or model-judged scores as human ground truth.

Regression scenarios: Unicode round trips; case/indentation distinctions; negation and units; same-name entities; late-document facts retrieved through summary matches; contradictions below document similarity thresholds; ambiguous follow-ups; valid-but-unsupportive citations; absent citations; prompt injection in notes; stale/deleted versions; cross-user access; interrupted indexing; correction between analysis and confirmation; no answer tokens before verification; provider failure versus missing knowledge.

## 8. Implementation sequence and migration

The [V1_053 assistant rebuild plan](../plans/ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md) and [ingestion rebuild plan](../plans/ongoing/plan_v1_053_ingestion_rebuild.md) supersede the prior [master execution plan](../plans/completed/plan_v1_053_master_execution.md). The original 13-phase checklist remains available in Git history. Keep the v2 flag disabled until the documented gates pass.

### Implemented `V1_053` foundations

- **Three-layer schema (migrations `0012`–`0013`):**
  - **Layer 1 (`knowledge_sections`):** canonical source-derived parent sections with exact character/line provenance, `heading_path`/`sibling_headings`, structural honesty JSON (`links_json`, `strikethrough_json`, `empty_slots_json`, `list_items_json`), and dual `simple` + `english` heading `tsvector`s.
  - **Layer 2 (`knowledge_units`):** source-linked units (`deterministic_structural`, `bounded_ai`, `user_correction`) with strict `subject_scope`, `epistemic_status`, 4-way temporal separation (`stated_source_date`, `event_at`, `due_at`, `valid_from`/`valid_to`, unknown dates `NULL`), and review `publication_state`.
  - **Layer 3 (`knowledge_section_summaries`):** retrieval-only navigation summaries enforcing `is_retrieval_aid = TRUE` (`chk_kss_retrieval_aid_only`); never citable evidence.
- **Knowledge-First answering runtime (`KnowledgeAssistantPipeline`):** orchestrates `ConditionalQueryPlanner`, multi-route `SourceRetriever`, `EvidenceAssembler` (structural honesty flags + max 1 bounded corrective round), `GroundedAnswerer`, and the **4-layer verification gate** (`syntax`, authoritative PG `freshness`, per-citation `invariant`, optional `semantic` entailment with bounded repair / safe verbatim extract). On healthy general misses, it performs an **automatic labeled general fallback** prefixed with `"I didn’t find this in your saved knowledge."` (`knowledge_status="general_fallback"`, `outside_notes=True`); personal misses return strict refusal without outside knowledge.
- **Qdrant generation cutover target:** target collection generation `wikime_memories_kf_bge_m3_1024` (1,024-dim `@cf/baai/bge-m3`), keeping the prior rollback generation `wikime_memories_cf_bge_m3_1024` intact until validation and activation complete.

The remaining runtime and acceptance work is tracked in the active master sprint; this design continues to specify the target behavior.

1. Establish real-model baseline and focused reproductions; reconcile documentation.
2. Fix Unicode loss, inconsistent hashing, summary-to-first-chunk mapping, and citation fallback.
3. Add source provenance, verified assertions, correction semantics, and safe merging.
4. Add contextual indexing, identifier retrieval, bounded query planning, document-child retrieval, and coverage-aware assembly.
5. Add clarification, sufficiency checks, one-round retrieval repair, pre-display verification, and UI events.
6. Backfill from original sources into a separate index generation; never invent missing provenance or overwrite approved content with regenerated summaries.
7. Evaluate held-out data, run consented shadow queries, then enable per workspace behind a feature flag. Retain the prior generation until validation and activation succeed.

Use forward-only, backward-compatible migrations through the database service. Historical sources with unavailable provenance must be labeled accordingly. Index rebuilds are derived operations; historical task completion records remain intact. No live deployment status changes are implied.

## 9. Research and deferred experiments

- [Contextual retrieval](https://www.anthropic.com/research/contextual-retrieval): indexing chunk context is a candidate improvement, not a guaranteed transferable benchmark gain.
- [Structure-aware chunking](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/rag/rag-chunking-phase): size and boundaries should reflect the content and evaluation set.
- [Lost in the Middle](https://arxiv.org/abs/2307.03172): context size alone does not guarantee effective evidence use.
- [Corrective RAG](https://arxiv.org/abs/2401.15884): use bounded evidence assessment/retrieval repair here, without external web retrieval.
- [RAGAS](https://arxiv.org/abs/2309.15217): automated evaluation can assist, but human evidence labels remain the reference.
- [HyDE](https://arxiv.org/abs/2212.10496): conventional HyDE generates a hypothetical answer document at query time. Ingestion-time synthetic question indexing is a different technique. Both remain experiments; neither is authoritative evidence.

Benchmark alternate embedding/rerank/generation models on English/Hinglish and exact technical recall before changing them. Rebuild vectors and recalibrate thresholds when embedding representations change. Defer BM25 infrastructure changes, graph retrieval, fine-tuning, and answer caching until measured failures justify them.
