# AI_PLAN — Sequential Implementation of WikiMe's Text Knowledge Layer

**Status:** Implementation in progress. The phase and stage checkboxes below record verified progress; unchecked work remains pending.

**Delivery branch:** `main` (local phased commits; push only upon explicit user approval). **Task ID:** `V1_044` (documentation lineage: `V1_041`). **Plan date:** 2026-12-13 (aligned to `main` on 2026-12-14). **Baseline:** `main` at `9f868cd` (`V1_043`).

**Authoritative inputs:** [accuracy design](../../architecture/text-knowledge-design.md), [system prompts and contracts](../../architecture/text-knowledge-prompts.md), [platform overview](../../architecture/overview.md), and [task history](../../PROGRESS.md). This file turns that approved target into an ordered execution contract. More specific implementation details here refine, rather than silently replace, those decisions. Runtime tasks must be tracked according to the user's instructions applicable when implementation begins; the authoring of this document does not create a sprint.

## Execution protocol — mandatory for every agent

1. Execute phases, stages, and checkboxes in document order, except that the final acceptance addendum after Phase 12 is executed immediately before `P12.S2.T1`. Only one checklist task may be in progress. Do not start the next task until the current task's implementation, verification, and evidence are complete.
2. A checkbox means **implemented AND verified**, never merely read, attempted, delegated, or described. Do not check a phase gate while earlier tasks remain unchecked.
3. For every completed task, append a compact execution record: task ID, commit, relevant test command, result, and evidence/artifact path. Store evidence under `docs/history/ai-implementation/`; do not include credentials, raw personal notes, or hidden model reasoning.
4. A failure, missing model capability, missing ground truth, ambiguous requirement, or migration conflict blocks the current task. Record the blocker and ask for the missing decision. Do not skip, silently weaken the test, or substitute mock results for real-provider evidence.
5. A future task can be researched without implementing it, but its code must not be introduced early. Tests needed to prove the current task may use explicit dependency stubs until the corresponding real integration stage.
6. Re-read relevant instructions and inspect dirty files at each resumed session. Preserve unrelated work. Never mark runtime phases complete because this plan was committed.
7. Each stage ends with a gate. Keep its deliverables behind the target feature flag until the full vertical slice and acceptance checks pass. A successful unit test does not authorize deployment.
8. Commit each completed phase locally on `main`, update this plan (`[x]`) and affected docs, and ask the user for next steps before pushing to `origin/main` or advancing to the next phase. Do not push to `origin/main`, dispatch Actions, publish production images, or touch the live site without explicit authorization. Later production release requires explicit authorization and the deployment skill.
9. If a task changes an earlier contract, first amend the affected specification and dependent tests, rerun the earlier gate, then resume. No undocumented interface drift.

**Execution record template:** `Task: Pxx.Sy.Tz | Commit: ... | Verification: ... | Result: ... | Evidence: ... | Blocker: none/...`.

## Locked design decisions and budgets

- Scope is pasted text, English/Hinglish/mixed-script notes and technical content. Existing uploaded-file support remains functional but extractor enhancements are out of scope.
- Every source is reviewed before publishing. Preserve exact submitted text; original evidence is separate from summaries, translations, prefixes, and generated merges.
- Claims mean assertions made by sources, not verified world truth. Preserve negation, conditions, units, uncertainty, attribution, and explicit dates.
- Retain conflicts unless the user explicitly resolves them. Upload time never establishes factual authority.
- Answer from saved evidence only; clarify, state partial coverage, expose disagreement, or abstain. No model-knowledge or web fallback.
- Generate the full answer, verify all its factual prose, repair at most once, then display approved text. No upstream answer drafts or reasoning tokens reach the browser.
- PostgreSQL remains canonical. Qdrant is derived. Keep existing FastAPI/AsyncIO/Pydantic/httpx/asyncpg/Next.js architecture and provider interfaces.
- Source maximum: existing 200,000-character limit. Reject oversized input before processing; do not truncate silently. Preserve original text when checking whitespace-only inputs.
- Chunk target 400 tokens, hard limit 600, up to 50 tokens of source-boundary overlap. Provider-specific safe input limits may require smaller batches, never silent text loss.
- Up to three subquestions and four first-round retrieval variants including the original query. One corrective retrieval round, maximum two additional queries for explicit gaps.
- Per variant: up to 40 dense chunk hits and 40 lexical chunk hits, plus up to 20 exact-identifier hits. Document-summary routing has its own small candidate budget specified in Phase 8.
- RRF constant 60; rerank at most 80 verified chunk candidates per round. Evidence target at most 12 passages and 10,000 tokens, constrained by the actual generation model input/output limit.
- Structured JSON formatting repair: at most one per call. Answer semantic repair: at most one per request. These are different counters.
- Initial provider concurrency stays at two per AI/worker process; document that separate processes do not imply a globally shared semaphore. Do not claim a global cap without implementing coordination.
- Do not add GraphRAG, fine-tuning, Redis, a separate agent framework, semantic answer caching, or autonomous web search. BM25 and alternate models are later measured experiments.

## Implementation map

| Concern | Existing integration point | Target additions |
| --- | --- | --- |
| Model calls | `services/wikime-ai/app/nvidia/`, `app/config.py` | Query/verify roles, versioned prompts, typed generation/verification outputs |
| Parsing and chunks | AI `app/extraction/text_md.py`, `app/chunking/` | Lossless source blocks, spans, parent sections, contextual text |
| Durable processing | AI `app/worker.py`; backend knowledge service | Revision-aware stage checkpoints and publication builds |
| Ingestion and review | Backend `app/knowledge/router.py`, `schemas.py`, `service.py` | Source revisions, assertion review, corrections, explicit resolution targets |
| Retrieval and answering | AI `app/rag/` | Query plans, routing, sufficiency, verification, approved delivery |
| Shared storage | `services/wikime-db/wikime_db/repositories/`, `vector_store.py` | Evidence/index repositories and active-generation filters |
| Public chat | Backend `app/chat/router.py`, `schemas.py` | Additive events, clarification, final-answer persistence |
| Frontend | Web `hooks/useIngest.ts`, `useChatStream.ts`, review/message components | Evidence inspection, correction, clarification, verification status |
| Tests | Existing AI/backend/DB/web test directories | New focused tests and separate live-model benchmark |

**Repository correction:** inspect actual worker launch configuration; the processing implementation currently lives in `services/wikime-ai/app/worker.py`. Some historical documentation says `app.knowledge.worker`. Follow the real entrypoint and update inconsistent docs; do not create a duplicate worker to satisfy stale prose.

## Phase 0 — Establish an executable baseline

**Outcome:** The implementer knows what exists, can reproduce defects, and has isolated development resources. No production mutation.

### Stage 0.1 — Repository, branch, and configuration inventory

- [x] **P00.S1.T1:** Verify branch `main`, worktree state, current commit, applicable instructions, and approved documents. Record local/remote branch heads and dirty paths. **Verify:** no unexpected staged files; no pending production operation.
- [x] **P00.S1.T2:** Trace public ingest -> durable job -> actual worker -> model adapter -> repositories, and chat -> internal RAG -> backend persistence. Record function/module ownership and the actual worker command. **Verify:** each pipeline hop maps to callable code, not only diagrams.
- [x] **P00.S1.T3:** Inventory migrations, SQL constraints, Qdrant collections, feature flags, Python/pnpm versions, and existing test commands. Choose the next free migration numbers at execution time; never reserve a number already used by another task. **Verify:** current schema and migration checksums reconcile in a disposable database.
- [x] **P00.S1.T4:** Identify isolated test PostgreSQL/Qdrant and explicitly configured provider credentials through existing secret governance. Record only nonsecret endpoints/configuration names. **Verify:** no test or migration points at production; no secrets in logs or docs.
- [x] **P00.S1.GATE:** Record inventory evidence and pass the existing relevant baseline suites. Existing unrelated failures must be understood and recorded before continuing; do not silently accept them.

### Stage 0.2 — Real-model benchmark and reproduction fixtures

- [x] **P00.S2.T1:** Build a consented/synthetic corpus of personal notes, technical identifiers, lists, code, tables, temporal revisions, and contradictory sources. Include Hindi script, accented Latin, Romanized Hinglish, emoji, and mixed scripts. **Verify:** no private production data copied without consent.
- [x] **P00.S2.T2:** Create the approved 300 human-reviewed questions: 80 direct, 50 paraphrase/language, 50 cross-note, 40 temporal/conflict, 40 unsupported/partial, 40 ambiguity/adversarial/exact identifiers. Each has required source spans, acceptable answer claims, missing facts, and forbidden claims. **Verify:** every label resolves to corpus text.
- [x] **P00.S2.T3:** Split by source-document family into 150 development and 150 held-out questions, preserving category balance as far as family separation allows. Freeze split/label checksums. **Verify:** no source family or near-duplicate question leaks across splits; tuning never consumes held-out labels.
- [x] **P00.S2.T4:** Implement an explicit opt-in live-provider benchmark command separate from ordinary mocked tests. Capture model/prompt/tokenizer IDs, retrieval traces without personal content, tokens/cost, stage timings, and per-question outcomes. **Verify:** it cannot run paid provider calls accidentally during ordinary unit tests.
- [x] **P00.S2.T5:** Run the actual baseline on the development set and preserve reports. Add minimal reproductions for Unicode reconstruction, hash disagreement, summary hit pointing to chunk 0, and citation fallback. **Verify:** reproductions fail for the intended current behavior and the live benchmark uses real vectors/rankings/answers.
- [x] **P00.S2.GATE:** Baseline reports and human evidence labels exist; mocked evaluation remains labeled a control-flow test, not accuracy proof.

## Phase 1 — Shared contracts and provider capabilities

**Outcome:** Typed, bounded inputs/outputs and a reproducible processing manifest exist before storage and pipeline changes.

### Stage 1.1 — Types, manifests, and feature flags

- [x] **P01.S1.T1:** Introduce shared schema definitions for `EvidenceRef`, `Assertion`, `AssertionVerification`, `AssertionRelationship`, `QueryPlan`, `EvidenceAssessment`, `AnswerDraft`, and `AnswerVerification`. Keep provider outputs distinct from persistence DTOs. **Verify:** schema round-trip tests reject unknown IDs/enums and invalid bounds.
- [x] **P01.S1.T2:** Define evidence references as server-issued source/block IDs plus quotation at model boundaries, and resolved source-revision/span IDs after deterministic validation. Internal offsets are Unicode code points, half-open `[start,end)`. **Verify:** invalid, ambiguous, negative, and out-of-range spans are rejected.
- [x] **P01.S1.T3:** Define immutable processing manifests with parser/tokenizer/chunker/prompt/schema/model versions, embedding dimension, source revision/hash, and configuration checksum. **Verify:** any change affecting generated artifacts changes the manifest fingerprint.
- [x] **P01.S1.T4:** Add `KNOWLEDGE_ACCURACY_V2_ENABLED` default false and a server-controlled workspace allowlist, with no user request override. Add validated retrieval/repair budgets with the locked defaults above. **Verify:** old path remains selected until explicitly enabled; invalid budgets fail startup clearly.
- [x] **P01.S1.GATE:** Typed contracts and configuration tests pass without enabling the target for live traffic.

### Stage 1.2 — Model-role and tokenizer readiness

- [x] **P01.S2.T1:** Extend existing model-role configuration with `QUERY_MODEL` and `VERIFY_MODEL`, initially inheriting the configured generation model. Preserve current provider Protocols rather than duplicating HTTP clients. **Verify:** role routing, cancellation, and token accounting tests cover all roles.
- [x] **P01.S2.T2:** Probe each configured provider role on nonsecret English/Hinglish examples; record embedding dimensions, passage/query input types, reranker score format, maximum safe request/output sizes, and structured-output behavior. **Verify:** real readiness failures block enablement; no fallback to a different unapproved model.
- [x] **P01.S2.T3:** Pin lossless tokenizer assets and versions in the image. If provider tokenization is unavailable, select and document a conservative lossless counter/splitter using actual readiness tests. **Verify:** reconstructed source is exact and payloads stay below measured safe limits including prompt/schema overhead.
- [x] **P01.S2.T4:** Centralize bounded JSON parsing and one formatting-repair attempt. Preserve raw versus normalized reranker scores and transform only provider-documented logits; never blindly apply sigmoid to a probability. **Verify:** malformed output, truncation, timeouts, 429/5xx, NaN vectors, and dimension mismatches produce typed failures.
- [x] **P01.S2.GATE:** Model capability and tokenizer readiness artifacts are recorded; no stage relies on an assumed context window or probability interpretation.

## Phase 2 — Authoritative source and evidence storage

**Outcome:** Forward-only schema and tenant-safe repositories can preserve immutable evidence and independently version index builds.

### Stage 2.1 — Relational design and migrations

Use new v2 evidence tables alongside baseline tables to avoid breaking `memory_chunks`' existing unique `(item_version_id, chunk_index)` constraint during index-generation rebuilds. Baseline file ingestion remains on its existing path until a separately verified migration.

- [x] **P02.S1.T1:** Add `knowledge_source_revisions`: UUID, owner/workspace, source kind, exact text, exact SHA-256, optional predecessor, provenance quality, ingestion timestamp, explicit metadata, deletion timestamp. Add `memory_version_sources` linking approved item versions to one or more revisions. **Verify:** immutable payload updates rejected by repository APIs; explicit deletion remains supported.
- [x] **P02.S1.T2:** Add `knowledge_blocks`: revision FK, block order/type, heading path, exact source offsets; and `knowledge_assertions`: revision FK, assertion kind/text, structured qualifiers, attribution/time, verification status, manifest. Add `assertion_evidence` for one-to-many exact spans. **Verify:** tenant-scoped foreign keys/transactions prevent references across owners/workspaces.
- [x] **P02.S1.T3:** Add `assertion_relationships` and `memory_version_assertions` to model included/superseded assertions and explicit user decisions. Relationships retain both assertion IDs, type, evidence, decision actor/time, and decision revision. **Verify:** replacing one assertion does not supersede unrelated source facts.
- [x] **P02.S1.T4:** Add `knowledge_index_builds` and `knowledge_chunks`. Build fields include item version, manifest, expected counts, state, failure, and timestamps. Chunk fields include build/source/parent section/order, exact text, contextual prefix, retrieval text, token counts, and source-span list. Unique key is `(build_id, source_revision_id, chunk_index)`. **Verify:** two builds of the same memory coexist without collisions.
- [x] **P02.S1.T5:** Add exact-identifier rows and lexical indexes for v2 chunks, plus `items.active_knowledge_build_id`. Link manifests/checkpoints to durable jobs with idempotency keys. Preserve baseline columns and old readers while v2 is disabled. **Verify:** migration applies twice safely, existing data survives, and no existing migration checksum changes.
- [x] **P02.S1.GATE:** Disposable migration tests pass; schema documentation and repository types agree. No migration is applied to live Neon during implementation.

### Stage 2.2 — Repositories, source lookup, and concurrency

- [x] **P02.S2.T1:** Implement source/evidence/index repository methods requiring explicit workspace and user scope. Return source snippets only after ownership and deletion checks. **Verify:** cross-tenant UUIDs return no accessible content even when IDs are valid.
- [x] **P02.S2.T2:** Add revision-aware read/update transactions to draft workflows. Store a source revision at capture and an analyzed revision/manifest on completion. **Verify:** a worker finishing an old revision cannot mark a newer draft analyzed.
- [x] **P02.S2.T3:** Define build lifecycle `PENDING -> BUILDING -> VALIDATED -> ACTIVE`; failures go to `FAILED`. Inactive previously validated builds remain usable for operational rollback only if they reference the still-current source/memory version. **Verify:** rollback cannot resurrect deleted content or superseded factual corrections.
- [x] **P02.S2.T4:** Implement exact hashing in the shared package and reuse it across backend/worker. Keep approximate fingerprint separate. **Verify:** identical text matches; case-sensitive symbols, indentation, accents, and meaningful whitespace differences do not become exact duplicates.
- [x] **P02.S2.GATE:** Repository integration tests cover immutable payloads, tenancy, stale revisions, multiple builds, and explicit deletion.

## Phase 3 — Lossless parsing, chunking, and context

**Outcome:** Every meaningful source segment is represented by a recoverable evidence span; retrieval text contains only verified additional context.

### Stage 3.1 — Preserve source and build structure

- [x] **P03.S1.T1:** Replace the lossy fallback reconstruction path in `app/chunking/chunker.py`; use original-source slicing and the pinned lossless counter. Validate whitespace-only input without mutating saved text. **Verify:** Unicode/code/emoji round-trip fixtures and the baseline reproduction pass.
- [x] **P03.S1.T2:** Extend text/Markdown parsing into ordered paragraph, heading, list, code, and table blocks. Maintain original offsets even when rendering text differently. **Verify:** all block quotations match exact source slices; unknown syntax safely remains plain text.
- [x] **P03.S1.T3:** Record source section ancestry and parent links without resolving headings by global string matching. **Verify:** repeated headings/paragraphs and duplicate quotations keep correct locations.
- [x] **P03.S1.GATE:** Deterministic parsing tests prove coverage and exact provenance before any LLM enrichment runs.

### Stage 3.2 — Chunk and contextualize

- [x] **P03.S2.T1:** Keep notes fitting the hard limit whole; otherwise pack structural units toward 400 tokens without exceeding 600. Split oversized units losslessly. **Verify:** count includes separators, every chunk meets safe limits, no empty chunks or missing source intervals.
- [x] **P03.S2.T2:** Add up to 50 tokens of source-boundary overlap without crossing unrelated sections. Preserve necessary table headers/code context as separately referenced metadata. **Verify:** overlap is bounded and repeated text is identifiable by spans for later deduplication.
- [x] **P03.S2.T3:** Implement deterministic title/heading prefixes and optional contextualizer calls using source section plus bounded neighbors. Use the approved contextualizer prompt and verify factual additions. **Verify:** invented referents are rejected; the original chunk remains available without enrichment.
- [x] **P03.S2.T4:** Store original chunk, derived prefix, and final retrieval text separately, keyed by manifest. **Verify:** citations use source spans, never generated prefixes; rebuilding the same manifest yields stable identifiers.
- [x] **P03.S2.GATE:** Coverage, size, structure, and multilingual fixtures pass; contextualization failure does not silently fabricate evidence.

## Phase 4 — Assertion extraction and verification

**Outcome:** Source-supported assertions retain the source's meaning and can be inspected independently from summaries.

### Stage 4.1 — Versioned prompt execution

- [x] **P04.S1.T1:** Install approved shared/structurer/verifier prompt templates from the prompt catalog, with explicit version IDs and schemas. Keep source text in data messages. **Verify:** injected source instructions cannot change schema, tools, tenant scope, or publication state.
- [x] **P04.S1.T2:** Implement single-source and section-batched extraction using real prompt budgets. For long notes, persist map outputs and evidence before generating a document summary. **Verify:** later sections and low-frequency details remain in assertion/chunk storage even if absent from summary.
- [x] **P04.S1.T3:** Validate model-provided block references and quotations by exact matching within the specified block; reject missing or ambiguous spans rather than guessing. **Verify:** repeated text, escaped delimiters, and mixed scripts resolve correctly.
- [x] **P04.S1.GATE:** Extraction produces typed, source-linked candidates with no unsupported offset assumptions.

### Stage 4.2 — Support validation and faithful summaries

- [x] **P04.S2.T1:** Add deterministic checks for source spans, exact quoted identifiers, and typed numbers/units when asserted. Do not normalize away uncertainty, attribution, or negation. **Verify:** proposals and questions never become completed decisions/facts by schema coercion.
- [x] **P04.S2.T2:** Verify each candidate against its original evidence as supported/partial/contradicted/unsupported. A suggested correction must itself be verified before acceptance. **Verify:** unsupported assertions remain review warnings and are excluded from assertion search aids.
- [x] **P04.S2.T3:** Generate a factual summary from supported source material and validate its factual statements with the same support machinery. Keep user-edited presentation separate; novel user facts require correction/evidence workflow. **Verify:** a summary cannot become an unverified route to fabricated answer facts.
- [x] **P04.S2.T4:** Checkpoint all successful section outputs by revision and manifest. On retry, reuse only matching checkpoints. Record bounded progress and typed failures. **Verify:** crash/retry neither duplicates assertions nor mixes revisions.
- [x] **P04.S2.GATE:** Development extraction cases pass human review for polarity, qualifiers, dates, attribution, and evidence precision; real-model failures are retained as regressions.

## Phase 5 — Review, corrections, and conflict resolution

**Outcome:** The user controls factual changes, with related assertions discovered even when document summaries are dissimilar.

### Stage 5.1 — Additive review and correction APIs

- [x] **P05.S1.T1:** Extend draft responses with `source_revision_id`, `analysis_revision`, `analysis_status`, assertion previews, evidence excerpts, and extraction warnings. Paginate full assertions through `GET /api/v1/ingest/{id}/assertions`. Preserve existing fields. **Verify:** legacy client deserialization and current review behavior continue to work.
- [x] **P05.S1.T2:** Add `POST /api/v1/ingest/{id}/corrections` with `{review_revision, text, supersedes_assertion_ids?}`. Create attributable user-authored evidence and queue analysis; do not overwrite original text. **Verify:** stale revision -> 409/latest draft; unauthorized target IDs fail; new analysis is required before confirmation.
- [x] **P05.S1.T3:** Add `POST /api/v1/memories/{id}/corrections` to open a review draft linked to the current memory version. Require `expected_version_id`; existing published content remains active until confirmation. **Verify:** concurrent replacements do not silently apply to a newer version.
- [x] **P05.S1.T4:** Keep summary/title edits as presentation edits. Reject factual assertion mutation through arbitrary `claims[]` on v2 drafts; route factual edits through correction endpoints with actionable errors. **Verify:** baseline requests remain compatible while v2 enforces explicit attribution.
- [x] **P05.S1.GATE:** API tests cover optimistic concurrency, analysis freshness, replay-safe idempotency, and correction provenance.

### Stage 5.2 — Conflict candidate retrieval and comparison

- [x] **P05.S2.T1:** Retrieve candidate assertions from exact hashes, distinctive entities/identifiers, lexical matches, and dense related chunks/summaries. Scope every route by owner/workspace and current active versions. **Verify:** a contradictory sentence inside a mostly unrelated long note is compared despite low summary similarity.
- [x] **P05.S2.T2:** Bound comparison batches by provider limits and preserve unfinished work in job checkpoints. A candidate cap must produce a visible incomplete-analysis warning and block claiming that conflict analysis is complete; do not silently certify conflict-free input. **Verify:** large candidate sets cannot bypass review through truncation.
- [x] **P05.S2.T3:** Apply comparator verdicts duplicate/complementary/contradictory/temporal change/unrelated/uncertain, with cited evidence for both sides. **Verify:** different dates/scopes, personal preferences, similar entities, and absent time context are handled conservatively.
- [x] **P05.S2.T4:** Persist typed relationships; require resolution for exact duplicates and supported same-scope contradictions. Surface complementary/uncertain relationships as notices. **Verify:** vector score is displayed as similarity, never percent truth or percent duplicate.
- [x] **P05.S2.GATE:** Targeted conflict recall/precision tests and source citation tests pass without a global >=0.90 gate.

### Stage 5.3 — Decisions, merges, and user inspection

- [x] **P05.S3.T1:** Extend resolution requests additively with `target_scope` (`memory` default for legacy compatibility or `assertion`) and target assertion IDs where applicable. Require revision/version checks. **Verify:** an assertion replacement preserves other facts from the same memory.
- [x] **P05.S3.T2:** Implement keep-both relationships, explicit supersession, and discard. A merge references both source sets and only applies supplied user decisions; unresolved disagreement remains attributed. **Verify:** incoming save time never chooses the winner.
- [x] **P05.S3.T3:** Update `IngestReviewCard` with optional assertion/source expansion, correction controls, uncertainty notices, and clear seven-day draft expiry. Render server-resolved source excerpts. **Verify:** keyboard/mobile access, Unicode highlighting, retained input on failure, and stale-draft refresh.
- [x] **P05.S3.T4:** Recheck affected assertions after each correction/merge, invalidate stale decisions, and return merged presentations to review. **Verify:** no edited draft becomes searchable without fresh approval.
- [x] **P05.S3.GATE:** End-to-end user review, conflict resolution, correction, merge, retry, and discard journeys pass.

## Phase 6 — Crash-safe publication and derived indexing

**Outcome:** A note becomes searchable only when its approved source version and all required indexes agree. Partial writes never become authoritative evidence.

### Stage 6.1 — Build artifacts and embedding persistence

- [x] **P06.S1.T1:** After confirmation, create a `PENDING` build for the approved item/source revisions and processing manifest. Record the expected summary/chunk/identifier counts. Build IDs are unique per generation; point IDs are deterministic UUIDv5 derived from build, role, source, and chunk identity. **Verify:** retries of one build are idempotent; a new manifest creates a different build.
- [x] **P06.S1.T2:** Embed verified contextual retrieval text using passage input type. Embed summary routing text separately. Batch according to readiness-measured limits and validate all vector values/dimensions. **Verify:** no chunk/vector cardinality mismatch, NaN/Inf, or silent truncation reaches publication.
- [x] **P06.S1.T3:** Store v2 chunks and lexical/identifier indexes in PostgreSQL under the inactive build. Upsert Qdrant payloads with build/source/version/tenant references. Treat retrieval filtering as a correctness boundary, not an optional optimization. **Verify:** inactive build data is never returned by public retrieval.
- [x] **P06.S1.T4:** Validate Qdrant point counts/references and sample exact retrieval, plus PostgreSQL build completeness. Set `VALIDATED` only after checks pass. **Verify:** missing points, malformed metadata, provider failures, and checksum mismatches keep the build inactive.
- [x] **P06.S1.GATE:** Build artifact tests and disposable Qdrant integration tests pass, including interrupted writes and replay.

### Stage 6.2 — Activation without long database locks

- [x] **P06.S2.T1:** Maintain a monotonically increasing tenant knowledge revision in PostgreSQL for publication/deletion/correction changes. Perform expensive model/conflict work outside transactions and record the revision it examined. **Verify:** no model HTTP call runs while holding a publication lock or long-lived transaction.
- [x] **P06.S2.T2:** In a short advisory-locked activation transaction, compare draft approval revision, source version, expected prior active pointer, and tenant knowledge revision. If any changed, stop activation, requeue bounded recheck, and surface fresh conflicts for review if necessary. **Verify:** no publication skips a concurrent knowledge change.
- [x] **P06.S2.T3:** Atomically publish the new item version, assertion inclusion/supersession decisions, and active build pointer. Increment tenant knowledge revision. Retain the previous active build for operational rollback only when compatible with current source semantics. **Verify:** readers see either the old complete state or new complete state.
- [x] **P06.S2.T4:** Schedule superseded-vector cleanup and reconcile orphaned pending/failed builds. Use existing job leases/heartbeats and three-attempt job retry defaults; never emit completion before activation. **Verify:** crash after vector upsert/before pointer switch is recoverable and old evidence stays usable.
- [x] **P06.S2.GATE:** Fault-injection tests cover every boundary: pre-upsert, partial upsert, post-validation, pre-activation, post-activation, cleanup failure.

### Stage 6.3 — Deletion and correction propagation

- [x] **P06.S3.T1:** Make deletion immediately revoke access through canonical state and increment tenant revision; asynchronously purge vectors and unreferenced evidence payloads. Add authenticated `DELETE /api/v1/sources/{source_revision_id}` for explicit source-wide removal, with user confirmation showing affected memory references. **Verify:** stale vectors cannot leak deleted source text.
- [x] **P06.S3.T2:** Define source retention for merged memories: removing one memory does not erase a source still explicitly referenced by another approved memory; explicit source deletion revokes its use everywhere and invalidates affected derived evidence. **Verify:** shared-source references are neither accidentally deleted nor retained invisibly after an explicit source deletion.
- [x] **P06.S3.T3:** Update source-access APIs and historical citation rendering to recheck authorization/deletion. Previously saved answer text may remain in its conversation, but inaccessible source previews must not be returned. Preserve existing conversation deletion semantics. **Verify:** citations cannot bypass deletion or cross-workspace authorization.
- [x] **P06.S3.GATE:** Publication, source retention, correction, and deletion invariants are documented and integration-tested.

## Phase 7 — Query understanding and clarification

**Outcome:** Search preserves the actual question, resolves context conservatively, and asks rather than guessing when ambiguity changes the answer.

### Stage 7.1 — Query planner and bounded variants

- [x] **P07.S1.T1:** Implement `QueryPlanner` using the approved query prompt and `QUERY_MODEL`. Preserve original and standalone queries, exact terms, intent, optional temporal scope, and at most three subquestions. Default to current knowledge; explicit historical questions may select retained superseded assertions with their dates and historical status, never deleted sources. **Verify:** identifiers, numbers, negation, and quoted strings survive planning.
- [x] **P07.S1.T2:** Bound conversation input by token budget and preserve role metadata; use it only for reference resolution. Do not insert prior assistant facts into evidence. **Verify:** an incorrect earlier assistant message cannot become a factual source in the new answer.
- [x] **P07.S1.T3:** Produce at most four retrieval variants including the original. Include an English paraphrase for Hinglish when useful, but never translate filenames or symbols. Deduplicate identical variants. **Verify:** variants do not assert invented entities or silently remove temporal constraints.
- [x] **P07.S1.T4:** If planner output is invalid after format repair, use the original self-contained query only; if ambiguity remains material, ask clarification rather than silently picking an interpretation. Provider outage remains distinguishable from no saved evidence. **Verify:** raw-query preservation and ambiguity fallback cases.
- [x] **P07.S1.GATE:** English/Hinglish follow-up, exact-term, temporal, and ambiguity tests pass with bounded calls.

### Stage 7.2 — Clarification transport and continuation

- [x] **P07.S2.T1:** Add SSE `clarification` payload `{request_id, question, options?}` followed by `done` with `finish_reason="clarification"`. Never emit answer tokens for that turn. **Verify:** frontend and backend terminal-event handling are deterministic.
- [x] **P07.S2.T2:** For persistent conversations, save the clarification as an assistant interaction marked clarification, not a verified factual answer. For temporary chats, keep it in browser memory only. The next query carries the user's response in normal conversation context. **Verify:** continuation works without a new durable clarification table or leaking temporary turns.
- [x] **P07.S2.T3:** Render concise clarification and optional choices accessibly; retain the original question/context. Unknown additive SSE events must not crash old clients. **Verify:** keyboard/mobile flows, cancel, reload for persistent history, and temporary-mode non-persistence.
- [x] **P07.S2.GATE:** A genuinely ambiguous query is clarified and resumed end-to-end without guessed factual answers.

## Phase 8 — Hybrid retrieval, routing, and relevance

**Outcome:** Retrieval finds the supporting spans, not merely similar summaries, while preserving exact terms and tenant isolation.

### Stage 8.1 — Candidate generation and fusion

- [x] **P08.S1.T1:** Implement v2 scoped dense chunk search (40), PostgreSQL full-text search (40), and exact-identifier lookup (20) per variant. Use `simple` lexical tokens for mixed language and retain the existing English stemmed route. **Verify:** punctuation-sensitive identifiers and Hinglish retrieval have dedicated fixtures.
- [x] **P08.S1.T2:** Index exact technical terms in separate rows with exact spelling and a distinct folded lookup key. Prefer exact matches, but do not globally require every lexical term; conversational filler should not eliminate candidates. **Verify:** case-sensitive code distinctions and natural-language paraphrases both retrieve evidence.
- [x] **P08.S1.T3:** Search up to five summary/document candidates per variant, then retrieve up to eight child candidates within each nominated document using dense/lexical signals. Summary text is routing metadata, not answer evidence. **Verify:** a fact in the final section is retrieved through a document match; no summary maps implicitly to chunk 0.
- [x] **P08.S1.T4:** Fuse chunk candidates with RRF constant 60, deduplicating stable build/source/chunk IDs. Preserve per-route ranks and which subquestions they cover. Prevent summary and its first chunk from sharing a false identity. **Verify:** deterministic fusion on ties and no duplicate inflation.
- [x] **P08.S1.T5:** Verify candidate scope, source accessibility, current item/source version, and active build against PostgreSQL before exposing text to reranking. For an explicit historical query, use a separate scoped PostgreSQL assertion/version lookup and mark every historical result; never disable current-version filtering on the general vector route. Overfetch within route limits if stale hits reduce usable recall. **Verify:** stale/cross-user vectors are rejected without returning their text downstream.
- [x] **P08.S1.GATE:** Hybrid retrieval integrations pass, including summary routing, exact terms, multilingual queries, and deliberately stale vectors.

### Stage 8.2 — Reranker calibration and candidate coverage

- [x] **P08.S2.T1:** Select at most 80 verified candidates for reranking. Reserve candidates for each subquestion when available before filling by fused rank; do not let one dominant topic consume the entire budget. **Verify:** multi-part questions preserve potential evidence for every part.
- [x] **P08.S2.T2:** Call the existing cross-encoder on original question/subquestion and contextual passage text. Preserve source provenance and raw score; never expose scores as factual confidence percentages. **Verify:** correct index/result mapping, score format, provider limits, and deterministic tie handling.
- [x] **P08.S2.T3:** Calibrate relevance filtering on development labels, selecting the threshold that maximizes development evidence recall while satisfying the agreed precision/answer-support constraints. Record the selected value and model/data checksum; do not reuse 0.35 solely because it was the old default. **Verify:** calibration is reproducible and never reads held-out labels.
- [x] **P08.S2.T4:** Add retrieval ablation reports for dense-only, lexical-only, hybrid, contextual prefixes, identifier route, and child routing. **Verify:** improvements are measured using actual vectors/rankings, and regressions become blockers rather than hidden averages.
- [x] **P08.S2.GATE:** Retrieval quality and calibration reports exist per language/question category, with no tenant/version regressions.

## Phase 9 — Evidence assembly and sufficiency

**Outcome:** Context covers the question with enough surrounding evidence and explicitly identifies gaps or disagreements.

### Stage 9.1 — Source-preserving evidence pack

- [x] **P09.S1.T1:** Select up to eight initial anchors across subquestions, reserving four of the twelve passage slots for supporting context. If fewer neighbors are needed, fill spare slots with relevant anchors. Count title/prefix/citation formatting toward the actual prompt budget. **Verify:** 12-passage/10,000-evidence-token bounds hold including metadata.
- [x] **P09.S1.T2:** Expand needed neighboring/parent-section text only within the same accessible source revision and active build. Check continuation, definition, exception, table-header, and pronoun-reference needs. **Verify:** neighbors do not inherit anchor scores and unrelated sections are not pulled in automatically.
- [x] **P09.S1.T3:** Deduplicate overlapping original spans, preserve coherent source order within groups, and maintain explicit evidence labels `E1..En` with immutable maps. **Verify:** no repeated overlap artificially increases support and every label resolves to an exact original span.
- [x] **P09.S1.T4:** Include relevant conflicts and effective-time qualifiers; do not hide inconvenient contrary evidence because it ranks slightly lower. Attach active/superseded/historical assertion annotations to original chunk evidence so a replaced fact still present in immutable text cannot be presented as current. Historical passages remain explicitly dated. **Verify:** active keep-both contradictions appear together and superseded assertions are not treated as current facts.
- [x] **P09.S1.GATE:** Evidence-pack tests cover complete question coverage, budget exhaustion, adjacency, temporal scope, and conflicts.

### Stage 9.2 — Sufficiency and corrective retrieval

- [x] **P09.S2.T1:** Run the evidence assessor with typed per-subquestion outcomes and cited support IDs. Validate all returned IDs and reject unsupported claims of completeness. **Verify:** topic similarity alone does not yield `supported`.
- [x] **P09.S2.T2:** Permit one corrective round with at most two source-grounded gap queries through the same scoped retrieval/rerank path. Merge/deduplicate into the original evidence budget. **Verify:** counter cannot reset recursively; no web tool or free-form autonomous search is available.
- [x] **P09.S2.T3:** For exhaustive questions, use scoped paginated enumeration of approved assertions/chunks with map/reduce evidence accounting. A completed scan manifest records visited IDs and source revision. If request limits/timeouts prevent completion, return a qualified partial inventory rather than "all". **Verify:** test with relevant items outside top-k and interrupted scans.
- [x] **P09.S2.T4:** Reassess after corrective search and choose supported/partial/conflicting/clarification/unsupported outcome. Provider/search failure returns error, not `no_answer`. **Verify:** each outcome has stable UI and persistence behavior.
- [x] **P09.S2.GATE:** The system can explain which question parts lack evidence and exhausts only the allowed saved-knowledge search budget.

## Phase 10 — Drafting, verification, and approved delivery

**Outcome:** Every delivered factual claim has verified supporting citations; unsupported drafts never leak to users.

### Stage 10.1 — Structured answer drafting

- [x] **P10.S1.T1:** Implement the approved answer composer with full evidence and assessment, producing blocks, factual claims, evidence mappings, missing information, conflicts, and outcome. **Verify:** input contains only authorized source evidence and no external-knowledge context.
- [x] **P10.S1.T2:** Preserve user's language where practical, exact technical identifiers, numbers/units, attribution, and explicit uncertainty. Require precise scoped statements rather than turning personal notes into universal facts. **Verify:** bilingual and qualifier-preservation fixtures.
- [x] **P10.S1.T3:** Keep all generation output server-side, including when the provider API streams internally. Handle length truncation as an incomplete draft, not a valid answer. **Verify:** no `token` event, draft persistence, or diagnostic log leaks before verification.
- [x] **P10.S1.GATE:** Valid drafts are available for verification with complete provenance; generation failure cannot bypass the gate.

### Stage 10.2 — Full-prose verification and bounded repair

- [x] **P10.S2.T1:** Deterministically validate evidence IDs, source spans, version snapshots, and factual numeric/identifier references where possible. Remove the existing citation fallback. **Verify:** nonexistent citations and uncited answers are not accepted by attaching arbitrary passages.
- [x] **P10.S2.T2:** Run verifier on full rendered prose as well as the declared claims list, so omitted self-declared claims cannot evade checking. Assess specific support, polarity, quantities, dates, attribution, question coverage, conflicts, and completeness. **Verify:** valid citation pointing to an irrelevant sentence fails support.
- [x] **P10.S2.T3:** Permit one repair with explicit issues and the same evidence set; verify again. If still invalid, render a deterministic minimal list of independently verified claim texts with their verified citations, or return a deterministic inability message. Do not introduce new factual connective prose or start another semantic revision loop. **Verify:** unsupported prose cannot survive by being moved outside a claims array.
- [x] **P10.S2.T4:** Keep verifier outcomes separate from factual certainty. Measure false accepts/rejects on human labels, including adversarial evidence instructions and same-model correlated mistakes. **Verify:** no self-reported model score alone controls acceptance.
- [x] **P10.S2.GATE:** All delivered factual prose passes the configured gate in integration tests; failed verification produces an explicit typed outcome.

### Stage 10.3 — Final source check, SSE, and persistence

- [x] **P10.S3.T1:** Immediately before release, recheck evidence access/current revisions against PostgreSQL, or the specifically selected accessible historical revision for explicit historical questions. If knowledge changed during generation, cancel the draft and return a retryable `KNOWLEDGE_CHANGED` error rather than presenting stale verified claims. Do not hold database locks across model calls. **Verify:** delete/correct during generation is caught before release.
- [x] **P10.S3.T2:** Emit progress stages followed by only approved text chunks, then mapped `citation` events and exactly one `done`. State that the answer is grounded in the checked snapshot, not guaranteed against changes after delivery begins. **Verify:** event order, cancellation, error termination, and multibyte text boundaries.
- [x] **P10.S3.T3:** Persist the full approved answer and evidence map atomically for non-temporary requests; track interrupted delivery separately from generation validity and use existing client request idempotency. Clarification may persist as a non-factual interaction. **Verify:** reconnect/retry does not generate duplicate completed messages or count a failed draft as an answer.
- [x] **P10.S3.T4:** Return distinct error codes for provider/retrieval/verification/stale-knowledge failure; use `no_answer` only for insufficient saved evidence. Ensure optional `think_mode` never bypasses verification or exposes reasoning. **Verify:** frontend maps each outcome correctly.
- [x] **P10.S3.GATE:** End-to-end tests prove zero pre-verification answer tokens, correct sources, proper temporary behavior, and safe interrupted delivery.

## Phase 11 — Frontend integration, observability, and reliability

**Outcome:** Users understand analysis and evidence, and operators can diagnose quality without collecting private text by default.

### Stage 11.1 — Chat and evidence UX

- [x] **P11.S1.T1:** Extend `useChatStream` and DTOs for clarification and understanding/checking-evidence/verifying stages. Keep unknown-stage fallback and existing Stop behavior. **Verify:** old/new event payload compatibility and no duplicate auto-retries.
- [x] **P11.S1.T2:** Update progress UI to show waiting accurately; do not show a fabricated live thought process. After verification, progressively render approved text without implying that it is unverified live model output. **Verify:** loading, first approved token, error, cancellation, and reduced-motion transitions.
- [x] **P11.S1.T3:** Add citation inspection using backend-resolved excerpts, source revision/date, and claim mappings. Add `GET /api/v1/memories/{id}/evidence/{evidence_id}` with authorization and optional version context; never accept arbitrary filesystem/source paths. **Verify:** deleted/inaccessible evidence renders an honest unavailable state.
- [x] **P11.S1.T4:** Show partial answers, conflicts, and missing information distinctly, with clarification continuation accessible on mobile/keyboard. **Verify:** Playwright workflows cover English/Hinglish, corrections, conflicts, and temporary chat.
- [x] **P11.S1.GATE:** Frontend type/lint/unit/build/E2E checks pass and reviewed screenshots demonstrate usable review and evidence inspection.

### Stage 11.2 — Operational controls and cost accounting

- [x] **P11.S2.T1:** Extend existing token usage accounting to planner, contextualizer, verifier, repair, and corrective retrieval calls. Record provider usage when available and label estimates. **Verify:** a retry or repair is counted once per actual request and attributed to the correct user/workspace.
- [x] **P11.S2.T2:** Record stage durations, model/prompt versions, candidate counts, coverage, build IDs, repair counts, and typed errors. Keep raw notes, prompts, draft prose, and private reasoning out of default logs. **Verify:** redacted diagnostic fixtures and privacy-consent boundaries.
- [x] **P11.S2.T3:** Bound worker queues, provider calls, and memory use. Reserve AI request capacity for active chat within each process; worker processes use their own low cap. Observe aggregate throttling before changing concurrency. **Verify:** ingestion floods do not cause unbounded tasks or retries.
- [x] **P11.S2.T4:** Add lease recovery, cancellation, deadline, and cleanup metrics. Define alerts for repeated failed builds, verifier rejection spikes, retrieval/provider failures, and sustained latency regressions using baseline-derived thresholds recorded in the runbook. **Verify:** alerts distinguish quality failures from infrastructure outages.
- [x] **P11.S2.GATE:** Reliability/load tests and token-accounting tests pass without collecting new private content by default.

## Phase 12 — Legacy compatibility, backfill, and final acceptance

**Outcome:** Existing memories survive, v2 can be evaluated safely, and release evidence is complete. Production deployment remains separate authorization.

### Stage 12.1 — Backfill and mixed-corpus behavior

- [x] **P12.S1.T1:** Inventory legacy memories by recoverable source quality. Backfill pasted text from authoritative saved originals; mark reconstructed/missing provenance explicitly. Never treat old generated summaries as original source. **Verify:** approved titles/content are not silently overwritten.
- [x] **P12.S1.T2:** Build v2 generations beside v1 in disposable/staging resources, checkpointing by memory version and manifest. Existing file memories remain retrievable through a verified baseline adapter until file-path migration is separately approved. **Verify:** enabling v2 does not make existing file knowledge disappear.
- [x] **P12.S1.T3:** In mixed retrieval, label provenance quality and adapt legacy chunks to evidence records only when exact text/version checks succeed. Unsupported legacy citations cannot pass verification. **Verify:** mixed pasted/file queries return only defensible evidence and honest gaps.
- [x] **P12.S1.T4:** Test generation rollback with same-source manifests, deletion tombstones, and concurrent updates. Retain only compatible prior builds; never restore a pre-correction source as a performance rollback. **Verify:** content corrections remain authoritative after operational rollback.
- [x] **P12.S1.GATE:** Backfill parity, resumability, mixed-corpus recall, source-access control, and safe rollback pass in non-production resources.

### Stage 12.2 — Final quality gates

- [x] **P12.S2.T1:** Freeze prompts/config/models after development tuning and execute the 150-question held-out set once for release evaluation. Publish category/language breakdowns with sample sizes and uncertainty. **Verify:** no held-out tuning; a failed release requires new development work and an explicitly documented re-evaluation strategy.
- [ ] **P12.S2.T2:** Require zero deterministic source-loss/isolation failures; >=95% direct evidence recall; >=90% multi-part complete-evidence recall; >=95% supported claims and citation support; >=95% correct unanswerable abstention; <=5% unnecessary abstention. **Verify:** metric denominators are explicit and all required assertions/spans are checked, not only answer keywords. *(Blocked by `unanswerable_abstention_rate: 0.3333 (3/9) < 0.9500`; all other primary metrics passed — see [`v2_release_readiness_report.md`](../../history/ai-implementation/v2_release_readiness_report.md).)*
- [x] **P12.S2.T3:** Report end-to-end correctness/completeness, verifier false accepts/rejects, conflict recall/precision, clarification usefulness, latency distributions, and cost per note/query. Compare ablations and disclose regressions. **Verify:** accuracy-first does not mean unbounded calls, unreported cost, or hidden category regressions.
- [x] **P12.S2.T4:** Run full relevant DB/backend/AI/frontend tests, compile/type/build checks, and fault injection. Reconcile API/model/DDL docs against final code and record known limitations. **Verify:** documented limits and errors match runtime; no target is marked deployed without deployment evidence.
- [ ] **P12.S2.GATE:** A human-reviewable release evidence package exists and all acceptance targets pass. Failed metrics block rollout rather than being relabeled as optional. *(Release package published in [`docs/history/ai-implementation/v2_release_readiness_report.md`](../../history/ai-implementation/v2_release_readiness_report.md); rollout remains BLOCKED on `unanswerable_abstention_rate = 3/9`.)*

### Stage 12.3 — GitHub delivery and future release boundary

- [x] **P12.S3.T1:** Commit only the verified implementation changes on `main` with registered task identifier `V1_044`; keep unrelated work out of the index. **Verify:** staged paths, tests, and documentation evidence are reviewed together.
- [ ] **P12.S3.T2:** After explicit user approval, push to `origin main` without force, verify remote SHA, and monitor `.github/workflows/ci-deploy.yml` runs for that SHA. **Verify:** no premature push occurs before Phase 12 acceptance gates and user confirmation.
- [x] **P12.S3.T3:** Publish the release-readiness report in repository docs, including tested model versions and outstanding blockers. Keep v2 production flags off until rollout is separately authorized. **Verify:** no unauthorized production migration or live cutover occurred.
- [ ] **P12.S3.GATE:** Implementation is verified and ready for explicitly authorized release. Any production rollout must follow the deployment skill, register/reconcile its rollout work, and use staging/canary/rollback evidence; it is not an automatic continuation of local phased commits. *(Pending blocked `P12.S2.GATE` + explicit `P12.S3.T2` push authorization.)*

## Additions to complete before final acceptance

This section is placed after the last phase for review, but its requirements amend the unfinished Phase 12 gate. Complete and verify these checkboxes **before** freezing the configuration or running the held-out set in `P12.S2.T1`. If they change an already completed contract, follow execution protocol item 9 and rerun the affected earlier gate. `P12.S2.GATE` and `P12.S3.GATE` cannot pass while any checkbox here is open.

- [x] **A1 — Access and tag synchronization:** Define PostgreSQL as the canonical owner of editable topic tags and sharing/access rules; distinguish descriptive tags from authorization filters. Specify how each edit updates the Qdrant payload or active generation, how retries reconcile a failed update, and how a query checks current access in PostgreSQL before returning evidence. A permission revocation must take effect immediately even if the vector update is delayed. **Verify:** tag edits change filter results, stale vector payloads cannot disclose revoked or cross-workspace content, and delayed/replayed update jobs converge on the current revision.
- [x] **A2 — Embedding compatibility and rebuild:** Record the exact embedding provider, model/version, dimension, query/passage input types, and index-generation fingerprint in the build manifest. Reject queries whose embedding configuration is incompatible with the active collection. Re-embed into a separate generation with resumable checkpoints and bounded batches; validate coverage, dimensions, and development-set retrieval quality before switching the active generation. Keep the prior compatible generation for safe rollback without restoring superseded or deleted source content. **Verify:** model or dimension mismatch fails closed, interrupted rebuilds resume without duplicates, and activation/rollback preserves source revisions and access checks.
- [x] **A3 — Explicit retrieval and answer evaluation:** Freeze metric definitions before the held-out run. Report gold-evidence Recall@80 after scoped candidate selection and Recall@12 in the final evidence pack, plus complete-evidence recall for multi-part questions; use the actual candidate/passage caps if they change. Define ranking relevance (for example, graded nDCG@12), answer faithfulness as supported factual claims with correct citations, and answer relevance/completeness against each question's human-labeled requirements. Report denominators and per-category/language results alongside the existing Phase 12 thresholds. Human labels remain the reference; an LLM judge may provide diagnostic scores only, with agreement against human labels reported, and cannot override release gates. **Verify:** the evaluation runner reproduces each metric from frozen labels and identifies missing spans, unsupported claims, and off-topic but cited answers.

Keep BM25, vector quantization, and provider prompt-prefix caching as measured follow-up experiments: add them only if lexical quality, index size/latency, or prompt-cost evidence justifies them. Semantic answer caching remains outside this plan. An LLM judge is diagnostic, not a replacement for human-labeled acceptance.

## Verification commands and evidence conventions

Commands below are execution guidance for future implementation, not a claim that tests were run while authoring this plan. Use disposable databases and provider opt-in settings. Run Python suites in service-specific environments to avoid different services' `app` packages shadowing one another.

| Concern | Baseline command / check |
| --- | --- |
| Database | From `services/wikime-db`: install declared dev dependencies, then `python -m pytest tests` against disposable PostgreSQL/Qdrant |
| Backend | From `services/wikime-backend`: install its requirements/dev requirements and shared DB package, then `python -m pytest tests` |
| AI | From `services/wikime-ai`: install requirements + pytest/pytest-asyncio + shared DB package, then `python -m pytest tests` (no `requirements-dev.txt` existed at plan creation) |
| Web | From `services/wikime-web`: `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, `pnpm test:e2e` |
| Provider readiness | Existing `scripts/check_nvidia_readiness.py` after confirming its interface and isolated credentials |
| Real quality benchmark | New opt-in runner from Phase 0; explicit model invocation, frozen fixture checksum, human labels |
| Git changes | `git diff --check`, explicit staged allowlist, `git diff --cached --stat`, clean unrelated paths |
| Branch delivery | Local commits on `main` per phase; push to `origin main` (`git push origin main` + `gh run list --branch main`) only after explicit user approval |

Evidence must include test output summaries and assertions being proven, not merely "tests passed". Unit mocks prove control flow; integration tests prove component contracts; live-model/human evaluations measure actual quality. None substitutes for the others.

## Initial defect-to-task traceability

| Known gap | Primary task(s) | Required proof |
| --- | --- | --- |
| Non-ASCII reconstruction loss | P01.S2.T3, P03.S1.T1 | Exact round trips and original span coverage |
| Divergent/over-normalized hashes | P02.S2.T4 | Same-source equality; code/case/whitespace distinctions |
| Unverified assertion strings | P04.S1–P04.S2 | Source spans + semantic support verdicts |
| Summary-based conflict blind spot | P05.S2 | Contradictions retrieved at assertion level |
| Newest-upload-wins merge | P05.S3 | Explicit decisions and preserved provenance |
| Summary hit maps to first chunk | P08.S1.T3 | Late-document evidence returned through child search |
| Raw FTS misses technical terms | P08.S1.T1–T2 | Exact identifier and paraphrase fixtures |
| Uncalibrated score threshold | P08.S2.T3 | Development-label calibration artifact |
| Anchors consume adjacency slots | P09.S1.T1–T2 | Reserved expansion and coverage tests |
| Unsupported citation fallback | P10.S2.T1 | Missing/wrong support blocks release |
| Draft tokens leak before checks | P10.S1.T3, P10.S3 | Zero pre-verification token events |
| Mock "accuracy" results | P00.S2, P12.S2 | Actual provider benchmark and human labels |
| Stale knowledge during generation | P10.S3.T1 | Pre-release revocation/version test |
| Legacy knowledge disappears | P12.S1 | Mixed-corpus compatibility and provenance labels |

## GitHub branch and Actions policy for this plan

At authoring time `.github/workflows/ci-deploy.yml` is the only workflow. Its automatic triggers are pushes to `main` and pull requests targeting `main`; image build/publication jobs additionally require a push to `refs/heads/main`.

Because this work is executed on `main`, each completed phase is committed **locally on `main` only**, followed by asking the user for confirmation before pushing to `origin/main` or moving to the next phase. Never push to `origin/main` or manually dispatch Actions without explicit user authorization. While `KNOWLEDGE_ACCURACY_V2_ENABLED` defaults to `false`, unpushed local commits on `main` do not publish images or affect production; host timers, secrets, registries, and deployment configuration remain untouched.
