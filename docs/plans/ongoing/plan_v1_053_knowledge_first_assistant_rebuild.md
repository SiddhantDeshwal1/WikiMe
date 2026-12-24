# V1_053 — Rebuild WikiMe as a Knowledge-First Assistant

**Status:** Ongoing (2026-12-24). **Author/Assignee:** @siddhantdeshwal1.  
**Task ID:** `V1_053` (continues registered task in [`docs/PROGRESS.md`](../../PROGRESS.md); supersedes the legacy `V1_044` v2 release path while preserving all prior reports in [`docs/history/ai-implementation/`](../../history/ai-implementation/) and archived [`plan_v1_053_master_execution.md`](../completed/plan_v1_053_master_execution.md)).  
**Active Branch:** `feat/v1-053-knowledge-first-rebuild` (interlocked with [`plan_v1_053_ingestion_rebuild.md`](plan_v1_053_ingestion_rebuild.md)).

---

## Executive Context & Verified Root Causes

Production (`alpha-home-01`) currently runs the Dec 22 knowledge-first code with passing public health checks, and the Dec 22 isolated dry run scored `25/25` ([live report](../../history/ai-implementation/v1_053_knowledge_first_25_live_report.md)). However, 24 of those 25 responses were raw deterministic extracts rather than natural-language answers, and a full-stack audit across `wikime-ai`, `wikime-backend`, `wikime-db`, `wikime-web`, and `infra/` confirmed six structural defects that require a disciplined rebuild:

| Area | Verified Codebase Evidence | Consequence |
| --- | --- | --- |
| Search-dump answers | `services/wikime-ai/app/rag/deterministic_evidence.py` (`L317-L334`) short-circuits `lookup` and list queries into verbatim bullet dumps whenever `avg_len <= 160`. | Questions like *"How do I become a GenAI engineer?"* get a raw section dump instead of useful, cited guidance. |
| Brittle query analysis | `services/wikime-ai/app/rag/knowledge_query_analyzer.py` (`L76-L151`) uses closed `obs.md`-shaped regex allowlists and ignores `history` outside empty-history demonstratives. | Natural personal questions (*"Any places in Bangalore I had wishlisted?"*) fail personal-scope detection (`is_personal_question=False`), and natural role comparisons fail to split. |
| Retrieval limits & dual-write index pollution | `services/wikime-ai/app/rag/knowledge_first_retriever.py` (`L605-L693`, `L886-L901`) loads up to 500 headings / 100 items with N+1 fetches and re-parses full sources per request, drops legacy v1 items when any v2 revision exists, ignores `retrieval_variants`, crowds out body-only dense/FTS hits before reranking, and has a threshold mismatch (`0.02` default vs `0.35` injected by `app/main.py:296`). `app/worker.py` (`L1044-L1485`) dual-writes v1 + v2 points directly as `status="INDEXED"` without staging or Qdrant parity checks. | Non-scalable latency, silent drops on mixed/larger workspaces, unmeasured threshold cliffs, and no guarantee that every published source section is searchable. |
| Incomplete grounding verification | `services/wikime-ai/app/rag/buffered_grounded_synthesizer.py` (`L62-L137`) checks `[E#]` syntax, prompt-injection regex, and identifiers/numbers against the union of cited sections only. | Ordinary prose hallucinations, cross-section citation misattribution, omitted question parts, and mid-flight source deletions/edits are not caught. |
| Multi-path runtime ambiguity | `services/wikime-ai/app/rag/dispatcher.py` (`L1051-L1635`) still routes across knowledge-first, legacy LLM intent classification, v1 `RagPipeline`, and v2 `V2RagPipeline`, silently falling back to legacy routing if `knowledge_first_retriever` is `None`. Over 15 unwired v2 assertion/comparator/publisher modules remain. | Hard-to-audit production behavior and maintenance drag. |
| Disappearing submitted messages | Audited 6 concrete triggers in `services/wikime-web`: (1) `useChatStream.ts` clears `chatStore.isStreaming` on `done` while `isStreamingRef.current` stays `true` until HTTP EOF; (2) `Sidebar`/`HistoryDrawer`/`SearchModal` switch chats mid-stream without calling `cancelActiveStream()`; (3) `loadConversation` calls `setMessages()` unconditionally, overwriting pending turns submitted during hydration; (4) `apiClient.ts` 401 refresh failure calls `clearAuth() -> resetChat()` silently; (5) `window.history.replaceState(window.history.state, ...)` bypasses Next.js 15 App Router (`__NA`) sync; (6) unmount mid-stream wedges `isStreaming=true`, StrictMode double-effect stalls `isLoadingRouteChat`, and empty `200 OK` EOF drops turns silently. | Both composer text and the submitted user message vanish from view with no recovery or retry. |

---

## Core Architectural Principles & Research Decisions

1. **PostgreSQL Authoritative, Qdrant Derived:** PostgreSQL holds immutable uploaded text, heading hierarchy, sibling/inline subheaders, list membership, links, struck-through entries, blank slots, exact offsets/line ranges, ownership, and active-version identity. Qdrant is strictly derived, fingerprinted, staged (`BUILDING -> INDEXED`), parity-verified, and rebuildable.
2. **Contextual Hybrid Retrieval + Selective Parent-Section Expansion:** Use scoped exact/identifier, lexical FTS (`simple` + `english` on chunks and section headings), and dense child-chunk searches over source-derived heading-prefixed chunks (Anthropic contextual retrieval / Azure AI Search hybrid guidance), fused with RRF and cross-encoder reranking over a measured candidate pool, then selectively fetch only matching authoritative parent sections from PostgreSQL (RAGFlow parent-section pattern) within a compact token budget (*Lost in the Middle* protection).
3. **Bounded, Inspectable Pipeline + Saved-Knowledge Corrective Repair:** Use an explicit pipeline (Haystack pipeline-vs-agent guidance) — no LangGraph, no knowledge graph, no external RAG framework swap unless a measured failure demands it. Assess evidence per requested part before generation and allow at most **one** targeted saved-knowledge corrective retrieval round (Corrective RAG adapted exclusively to saved notes).
4. **Separate Retrieval, Coverage, and Faithfulness Evaluation:** Evaluate retrieval recall, answer coverage, and claim faithfulness independently (RAGAS separation), gated by source-annotated human review of natural-language answer quality (not raw keyword/list overlap).
5. **Automatic, Strictly Labeled General Fallback Policy:**
   - Healthy miss (`knowledge_status="none"`) on a **general** question -> automatically preface with **`I didn’t find this in your saved knowledge.`**, mark `knowledge_status="general_fallback"` (`outside_notes=true`), and emit **zero** note citations.
   - Healthy miss on a **personal** question (user history, preferences, wishlist, plans, saved links/notes) -> state unavailability honestly (`knowledge_status="none"`, `0` citations, never invent personal facts, never fall back to general knowledge).
   - **Partial** note answers stay strictly limited to saved notes (explicit gaps, no blended general knowledge).
   - **Search outages** (`search_degraded`) stay strictly distinct from healthy misses and never trigger general fallback.
6. **Expand-and-Contract Rollback Safety:** All schema additions are forward-only and additive (no destructive table drops during rollout). Preserve the previous production image digests (`/opt/wikime/releases/previous.env`) and previous Qdrant collection (`wikime_memories_cf_bge_m3_1024`) while building the new source-section generation (`wikime_memories_kf_bge_m3_1024`).

---

## Adopted Implementation Defaults (Production Cutover Still Gated)

- **D1 — Qdrant Cloud Collection Quota:** Preserve `wikime_memories_cf_bge_m3_1024` as rollback and target `wikime_memories_kf_bge_m3_1024` as the new generation; do not delete `wikime_memories_v1_2048` on Qdrant Cloud until cutover sign-off.
- **D2 — Internal Stage Model Roles:** Default `QUERY_MODEL` = `EVERYDAY_MODEL` (`nvidia/nemotron-3.5-lightning-30b-a3b`) and `VERIFY_MODEL` = `REASONING_MODEL` (`nvidia/nemotron-3.5-super-vl-120b-a12b`), honoring the user's chosen profile/effort for answer synthesis, validated on `dev_150`.
- **D3 — Legacy Backend Assertion/Correction Endpoints:** Keep `/api/v1/memories/{id}/corrections` backed by `knowledge_source_revisions`; return an empty list + `Deprecation: true` header on `/api/v1/ingest/{id}/assertions` during rollout (non-destructive expand-and-contract).
- **D4 — Production Cutover Pacing (`alpha-home-01`):** Complete local implementation + isolated full-stack verification first; pause for explicit authorization before production reindex/canary on `alpha-home-01`.

---

## Phase 0 — Governance Alignment, Evidence Freeze, Baseline Capture & Bug Reproduction

Execute all freeze, baseline, and reproduction steps before modifying application code.

- [x] **0.1 Move plan to `ongoing/` and cut replacement branch:** Moved both plans to `docs/plans/ongoing/`, archived `plan_v1_053_master_execution.md` as superseded in `docs/plans/completed/`, recorded that legacy `V1_044` v2 release path is superseded while preserving historical reports, and branched `feat/v1-053-knowledge-first-rebuild` from `main`.
- [ ] **0.2 Capture read-only production (`alpha-home-01`) baseline & rollback snapshot:** Record current deployed `@sha256:` image digests (`/opt/wikime/releases/current.env`), non-secret `prod.env` flags, Qdrant Cloud collection names/point counts/dimensions, Neon PostgreSQL table counts (`items`, `item_versions`, `knowledge_source_revisions`, `knowledge_blocks`, `knowledge_chunks`, `memory_chunks`), and sample redacted request traces with zero secrets or private note text.
- [x] **0.3 Freeze the new 20-question natural `obs.md` evaluation set:** Frozen in gitignored `0600` `docs/knowledge_base/obs_natural_20_frozen.json` against `obs.md` (`sha256: 11a9c3f965b3...`, 20 source-annotated natural questions + human quality rubric).
- [x] **0.4 Freeze updated negative & outage controls + align 25-question regression set:** Frozen in gitignored `0600` `docs/knowledge_base/obs_negative_controls_v2_frozen.json` (8 v2 controls separating `general_fallback`, personal miss, partial, link-only, `search_degraded`, stale/deleted, cross-user, and prompt injection).
- [ ] **0.5 Measure current retrieval-limit impact and reproduce browser message loss:** Measure current candidate limits, section limits, threshold mismatch (`0.02` vs `0.35`), and N+1 latency on baseline data; run Playwright against current `wikime-web` to reproduce and log all 6 audited disappearing-message triggers; publish redacted baseline report at `docs/history/ai-implementation/v1_053_rebuild_baseline.md`.

---

## Phase 1 — Runtime Consolidation & Obsolete Path Removal

Build one explicit, fail-loud knowledge-answer entry point and remove obsolete routing and dead v1/v2 model infrastructure from the replacement branch.

- [ ] **1.1 Complete consumer & model-call inventory verification:** Cross-check every internal endpoint consumer in `wikime-backend` (`/internal/v1/rag/stream`, `/internal/v1/ingest/recheck`, `/internal/v1/conflicts/merge-draft`, `/internal/v1/search/semantic`, `/internal/v1/audio/transcribe`), every worker job type, and every rollback dependency before deleting obsolete files.
- [x] **1.2 Extract canonical SSE events & build single entry point (`KnowledgeAssistantPipeline`):** Created `events.py`, `safety.py`, and `assistant_pipeline.py`; wired fail-loud `503 KNOWLEDGE_RUNTIME_UNAVAILABLE` route in `app/main.py` (`test_single_entry_point_fail_loud.py`: `2/2` passed).
- [ ] **1.3 Clean `wikime-ai` runtime wiring and config:** Update `services/wikime-ai/app/main.py` and `app/config.py` to remove multi-path `KNOWLEDGE_ACCURACY_V2_ENABLED` / `KNOWLEDGE_FIRST_ENABLED` runtime branching, wire deterministic `ingest/recheck` (exact hash + embedding similarity, 0 LLM calls) while preserving explicit user-initiated `conflicts/merge-draft`, and add clean typed settings (`QUERY_PLANNER_MODE`, `RERANK_CANDIDATE_POOL_SIZE`, `MAX_CORRECTIVE_ROUNDS`, `MAX_EVIDENCE_SECTIONS`, `MAX_EVIDENCE_TOKENS`, `MAX_ANSWER_SEMANTIC_REPAIRS`).
- [ ] **1.4 Remove obsolete v1 and legacy v2 modules from `wikime-ai`:** Delete unwired/superseded files on the replacement branch (`app/rag/{dispatcher,pipeline,retriever,condenser,v2_pipeline,v2_retriever,v2_reranker,v2_evidence_pack,v2_sufficiency,v2_answer_composer,v2_answer_verifier,legacy_mixed_adapter,v2_calibration,v2_release_eval}.py` after extracting reusable prompt-injection/citation helpers; `app/extraction/{v2_structurer,assertion_verifier,v2_span_resolver,v2_summary,v2_checkpoints,v2_prompts}.py`; `app/conflicts/{v2_comparator,v2_merge_composer}.py`; `app/publication/{v2_publisher,legacy_backfill}.py`; `app/chunking/summarizer.py`) and reconcile `app/rag/__init__.py` and tests.
- [ ] **1.5 Clean `wikime-backend` flags and verify fail-loud contract:** Remove unused v2 budget flags and `is_accuracy_v2_enabled_for_workspace` branching in `services/wikime-backend/app/config.py` and `app/knowledge/service.py`; verify `/api/v1/chat` propagates `503`/`DEPENDENCY_UNAVAILABLE` cleanly; add `test_single_entry_point_fail_loud.py` and verify AI + backend test suites pass.

---

## Phase 2 — Source-Centric Knowledge Index, Parity Gate & Multi-Route Retrieval

Rebuild indexing around authoritative PostgreSQL sources/sections with derived, parity-verified Qdrant child chunks and selective section retrieval.

- [x] **2.1 Add additive migration `0012_knowledge_sections_and_parity.sql`:** Added & replayed idempotently twice on PG16; `schemas/schema.sql` synchronized; **172/172** DB tests passing.
- [x] **2.2 Implement section persistence, selective retrieval & parity repositories (`wikime-db`):** Added `KnowledgeSectionsRepository`, `verify_build_parity_pg`, Qdrant `"section_id"` index, and `verify_build_vector_parity` (`sections_and_units.py` + `vector_store.py`).
- [x] **2.3 Build section-aware child chunker & staged parity-gated publisher (`wikime-ai`):** Implemented `section_chunker.py` and `index_publisher.py` (core modules & unit tests verified; live worker switchover remains gated on Phase 6 reindex/canary).
- [x] **2.4 Implement measured multi-route retriever (`source_retriever.py`):** Implemented exact-identifier + heading FTS + chunk FTS + Qdrant dense + RRF (`k=60`) + bounded rerank + batch PG parent-section fetch with explicit `route_counts` and `degraded` state.
- [ ] **2.5 Update backend search/memory reads & create generation reindex CLI:** Update `wikime-backend` `MemorySearchService.search`, `list_memories`, `get_memory`, and `wikime-ai` `/internal/v1/search/semantic` to read active `knowledge_chunks`/`knowledge_sections` cleanly (graceful fallback for pre-reindex items). Build idempotent `services/wikime-ai/scripts/reindex_generation.py` to reindex existing `INDEXED` notes into a clean Qdrant generation (`wikime_memories_kf_bge_m3_1024`) with 100% parity verification. Verify DB, worker, retriever, and parity tests pass.

---

## Phase 3 — Question Understanding, Conditional Query Planner & Corrective Evidence Assembly

Handle direct commands deterministically, improve natural/personal/multipart understanding, evaluate conditional LLM query planning via blind ablation, and assemble evidence per requested part with at most one saved-knowledge repair round.

- [x] **3.1 Build general question analyzer & personal-scope classifier (`question_planner.py`):** Self-contained zero-legacy deterministic routing + general linguistic `is_personal_question`.
- [x] **3.2 Implement conditional LLM query planner (`ConditionalQueryPlanner`) strictly as search hints:** XML-isolated, max 1 repair, verbatim `original_query`, capped `requested_parts[1..5]` / `variants <= 4`, `is_hints_only=True`.
- [x] **3.3 Implement per-part evidence assessor & single bounded corrective retrieval (`evidence_assembler.py`):** Implemented per-part coverage assessment, structural honesty flags, `CorrectiveRoundBudget(max_rounds=1, max_queries=2)`, and `[E1]..[Ek]` packets.
- [ ] **3.4 Run blind planner ablation on `dev_150` + synthetic indirect/comparison set:** Compare `QUERY_PLANNER_MODE=off` vs `conditional` on `dev_150` and synthetic indirect/multipart/personal cases; confirm recall improves without increasing unsupported answers or false personal fallbacks, and record ablation metrics in unit tests + redacted diagnostics.

---

## Phase 4 — Natural Grounded Answer Synthesis, Semantic Verification Gate & Automatic Labeled Fallback

Generate direct, natural-language note-grounded answers, verify semantic entailment and source freshness before display, and enforce the new automatic labeled fallback policy.

- [x] **4.1 Implement natural grounded answer synthesizer (`grounded_answerer.py`):** Buffers full natural-language draft server-side with structural honesty flags and explicit partial gap instructions.
- [x] **4.2 Implement multi-layer pre-display verification gate (`verification_gate.py`):** 4-layer gate (syntax/injection, authoritative PG `KNOWLEDGE_CHANGED` recheck, per-citation factual invariants, optional semantic `verify_model`, max 1 repair + safe verbatim extract fallback).
- [x] **4.3 Implement automatic labeled general-knowledge fallback & personal-miss refusal:** Implemented in `assistant_pipeline.py` (verified via `test_v1_053_assistant_pipeline.py`: `29/29` passed, `ruff` clean).
- [ ] **4.4 Align backend SSE contract & persistence (`wikime-backend`):** Enforce `citations.clear()` on `general_fallback`/`outside_notes` in `app/chat/router.py`; persist `knowledge_status`, `outside_notes`, `missing_information`, `verification_status`, `route_counts`, `model_calls`, and `request_id` in `retrieval_metadata`; expose `client_request_id` on `ChatMessageDTO`; hide empty in-progress `status='streaming'` ghost placeholders during `GET /api/v1/conversations/{id}` hydration and add a stale-streaming timeout guard against crashed streams; keep `allow_general_knowledge` backward-compatible on request schema. Verify AI + backend contract tests pass.

---

## Phase 5 — Fix the Browser Message Lifecycle & Fallback UI (`wikime-web`)

Eliminate all six audited disappearing-message triggers with a keyed pending-turn state machine, merge-safe hydration, accurate draft restoration/retry semantics, and real Chromium browser tests.

- [x] **5.1 Upgrade `dtos.ts` and `chatStore.ts` to keyed pending-turn state machine:** Implemented `client_request_id`, `delivery_state`, `error_message`, `retryable`, `restoredDraft`, `beginOptimisticTurn`, `markTurnAccepted`, `markTurnStreaming`, `rollbackUnacceptedTurn`, `failAcceptedTurn`, `mergeHydratedMessages`, and `patchLastAssistantMetadata`.
- [x] **5.2 Build store-coordinated `chatStreamManager.ts` & refactor `useChatStream.ts`:** Fixed all 6 disappearing-message triggers (immediate post-terminal lock release, `switchToConversation` across Sidebar/HistoryDrawer/SearchModal, `AbortController` + staleness guard in `loadConversation`, `401` draft preservation + auth-expired banner, Next.js `router.replace`, unmount/StrictMode/empty-EOF fixes).
- [x] **5.3 Update `ChatComposer.tsx`, `ChatMessage.tsx`, `ChatMessageList.tsx` & `StreamingMessage.tsx`:** Removed manual general-knowledge checkbox, added `restoredDraft` auto-restore, Retry button on failed accepted turns, strict `"Verified response"` pill gating, `"Outside your notes"` / `"I didn’t find this in your saved knowledge."` citation suppression, and distinct `search_degraded` notice. Verified via `chat-message-lifecycle.test.tsx` (`10/10`) and `knowledge-first-fallback.test.tsx` (`4/4`).
- [ ] **5.4 Add Vitest & real Chromium Playwright E2E lifecycle stress suite (`e2e/chat-message-lifecycle.spec.ts`):** Verify zero disappearing submitted messages across delayed SSE responses, immediate post-`done` pre-EOF Turn 2, first-message `/chat -> /chat/<chatId>` URL transition + page reload, mid-stream conversation switching, submission during slow `loadConversation`, Stop cancellation, auth `401` errors, pre-accept HTTP/network errors (draft restored), accepted mid-stream errors (message preserved + Retry succeeds), and mid-stream `/chat -> /triage -> /chat` navigation. Pass `format:check`, `lint`, `typecheck`, `test`, `build`, and `test:e2e`.

---

## Phase 6 — Full Evaluation, `dev_150` Benchmark, Reindex Migration & Scoped Production Canary

Verify every release gate before production activation and preserve full rollback capability.

- [ ] **6.1 Run `dev_150` benchmark & calibrate retrieval parameters:** Update `services/wikime-ai/scripts/run_benchmark.py` to run `KnowledgeAssistantPipeline` against `tests/eval/v2_benchmark/dev_150.json`; calibrate `RERANK_RELEVANCE_THRESHOLD` and `RERANK_CANDIDATE_POOL_SIZE`; verify recall, coverage, faithfulness, latency, and `QUERY_PLANNER_MODE` ablation metrics; archive redacted benchmark summary under `docs/history/ai-implementation/`.
- [ ] **6.2 Run isolated full-stack `obs.md` dry run (20 natural + 25 regression + negative/outage controls + browser):** Using `services/wikime-ai/scripts/run_obs_rebuild_eval.py` against a fresh isolated test account:
  - Upload unchanged private `docs/knowledge_base/obs.md` -> review -> confirm -> wait for `INDEXED`,
  - Verify PostgreSQL/Qdrant parity (`sections`, `blocks`, `chunks`, `identifiers`, `qdrant_points`, `embedding_fingerprint`),
  - Run all **20 new natural questions**, **25 prior regression questions**, and **all negative/outage controls** sequentially via authenticated `POST /api/v1/chat`, recording `request_id`, selected spans, visible answer, citations, `knowledge_status`, model calls, latency, persisted turn parity, and first failing stage,
  - Repeat representative natural, indirect, personal-miss, general-fallback, and multi-part prompts in real Playwright Chromium,
  - Perform source-annotated human quality review verifying answers directly address the user's question rather than dumping raw sections.
  - **Hard local release gate:** `20/20` new natural questions answerable and fully supported, `25/25` prior regression questions, `100%` negative/outage controls, `0` unsupported note claims, `0` cross-user leaks, `0` disappearing messages in browser tests.
- [ ] **6.3 Reconcile infrastructure config, docs, and full CI gate suite:** Update `infra/ansible/group_vars/all/main.yml` and `prod.env.j2` (`wikime_qdrant_collection_name: "wikime_memories_kf_bge_m3_1024"`, calibrated `RERANK_RELEVANCE_THRESHOLD`, `QUERY_PLANNER_MODE`); synchronize [`docs/architecture/text-knowledge-design.md`](../../architecture/text-knowledge-design.md) and service docs (`wikime-ai`, `wikime-backend`, `wikime-db`, `wikime-web`); pass all 5 CI job equivalents locally (`infra-check`, `prepare-source`, `web-check`, `db-tests`, `backend-tests`, `ai-tests`).
- [ ] **6.4 Execute authorized production reindex & test-account canary (`alpha-home-01` / `https://wikime.dev`):**
  - Confirm read-only OCI Vault `--check-only` (`11/11` PASS) and verified Neon backup + preserved rollback image digests (`/opt/wikime/releases/previous.env`) and rollback Qdrant collection (`wikime_memories_cf_bge_m3_1024`).
  - Apply migration `0012`, run `reindex_generation.py` for existing saved notes into `wikime_memories_kf_bge_m3_1024` with 100% parity verification so existing user notes remain seamlessly available.
  - Deploy replacement images via immutable `@sha256:` digests; verify `/healthz` and `/readyz`.
  - Run isolated test-account production canary (upload `obs.md`, parity check, API + real browser verification), then clean up canary test data.
- [ ] **6.5 Publish redacted report & closeout:** Keep exact private `obs.md` responses local (`0600`, gitignored under `docs/knowledge_base/`); commit redacted row-by-row report with all failures and fixes under `docs/history/ai-implementation/v1_053_knowledge_first_rebuild_report.md`; update [`plan_v1_053_master_execution.md`](../completed/plan_v1_053_master_execution.md) and [`SPRINT.md`](../../../SPRINT.md); follow `git-commit` workflow.

---

## Release Gates Summary

| Gate | Required Pass Bar |
| --- | --- |
| New 20 natural `obs.md` questions | **20/20** natural, directly answering the prompt, fully supported with exact citations |
| Prior 25 `obs.md` regression questions | **25/25** complete and supported |
| Negative & outage controls | **100%** pass (automatic `"I didn’t find this in your saved knowledge."` + `0` citations on general miss; unavailability on personal miss; partial limited to notes; distinct `search_degraded`; stale exclusion; cross-user `0` hits; injection defense) |
| Unsupported note claims & isolation | **0** unsupported note claims, **0** cross-user/cross-workspace leaks |
| Browser message lifecycle | **0** disappearing submitted messages across all 6 stress scenarios |
| Broader `dev_150` benchmark | Completed before production canary; blind planner ablation verified |
| Rollback preservation | Previous production image digests and `wikime_memories_cf_bge_m3_1024` Qdrant collection preserved intact |
