# V1_053 — WikiMe Master Execution Plan

**Status:** Completed / Superseded (2026-12-24). Replaced as active execution plan by [`plan_v1_053_knowledge_first_assistant_rebuild.md`](../ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md) and [`plan_v1_053_ingestion_rebuild.md`](../ongoing/plan_v1_053_ingestion_rebuild.md) per user instruction. Historical progress remains intact; unclosed live operational observation items (`V1_046` 24–48h Neon sleep/Resend dashboard review) are preserved here and NOT marked completed. **Author/Assignee:** @siddhantdeshwal1. **Started:** 2026-12-19 20:12:27 IST. **Branch:** `main`.

This is the sole execution plan for unfinished V1_033, V1_044, V1_046, and V1_051 work. The former plan files were merged here and removed. The original versions remain in Git history. Completed work stays attributed to its original task ID; an unchecked item stays open until verified. The [approved knowledge design](../../architecture/text-knowledge-design.md), [prompt contracts](../../architecture/text-knowledge-prompts.md), [v2 release report](../../history/ai-implementation/v2_release_readiness_report.md), and [Neon runbook](../../database/neon-migration-runbook.md) remain authoritative specifications and evidence.

## Execution rules and scope

- Follow phases and checkboxes in order. Mark a step only after implementation, verification, and synchronized documentation. Do not advance while a preceding checkbox is open.
- Use synthetic or consented knowledge for evaluations. Keep private source text and secrets out of routine logs, traces, and documentation.
- Preserve the completed V1_049 greeting, conversational, upload, and model-routing path. Fix only reproduced gaps. Keep `KNOWLEDGE_ACCURACY_V2_ENABLED=False` until the existing V1_044 release gate passes.
- PostgreSQL is canonical; Qdrant is derived. Every answer and tool operation must retain current user/workspace permissions. No model-only factual fallback for saved-knowledge questions.
- HR/Jira/Slack actions and semantic answer caching require separate product and permission contracts after measured quality is stable. They are decision points, not implicit implementation scope.

## Merged task ledger

| Task | Verified work carried forward | Remaining work owned here |
| --- | --- | --- |
| V1_033 | Neon PG18 migration, production cutover, provider-aware deployment, role/TLS checks, and 14-day local backup hold. | Independent DataOps encrypted backups, isolated restore with separate recovery key, live-state docs and final checks. |
| V1_044 | Accuracy v2 implementation through Phase 11, Phase 12 backfill, A1/A2/A3 add-ons, and first held-out report. | Correct abstention failure (`3/9 < 0.95`), documented re-evaluation, final release evidence, and authorized delivery. |
| V1_046 | Idle pools, DB-free health probes, Redis wake signals, 03:00 UTC recovery, migration `0010`, signed Resend webhook code, and local verification. | Live Neon/Resend inspection, Vault and webhook activation, 24–48h observation. |
| V1_051 | Enterprise agent research, root-cause map, and proposed routing/retrieval/quality phases. | Measured baseline, targeted fixes, safety/cost/model-change controls, and release evidence. |

## Request and evidence contract

1. Authenticate the request and resolve explicit `/upload` or real attachments before model classification.
2. Classify other turns with bounded context as greeting, conversation, general question, memory question, save proposal, or clarification; preserve mixed intent.
3. For memory questions, retain exact identifiers, entities, negation, and time scope. Plan at most three subquestions and four initial variants including the original.
4. Search authorized vector, lexical, and exact routes; rerank, inspect active PostgreSQL versions, and assemble source-preserving evidence.
5. Assess each required part as supported, partial, conflicting, ambiguous, or unsupported. Allow at most one targeted corrective round.
6. Verify all answer prose and citations before display. Distinguish no candidate, weak candidate, missing evidence, incomplete support, conflict, and provider error.

## Phase 0 — Consolidation and current-state inventory

- [x] Register V1_053 in `docs/PROGRESS.md` and `SPRINT.md`; record that V1_033, V1_044, V1_046, and V1_051 are merged, preserve their verified work and open blockers, remove duplicate sprint checklists and plan files, and repair live links.
- [x] Confirm branch/HEAD, worktree, deployment-configured AI/RAG/v2 flags, configured model roles, and which V1_049 and V1_044 paths are selected by the current code. Record an evidence snapshot without secrets.
- [x] Verify the master covers every unchecked item from the superseded plans and operational sprint list. Confirm the prior v2 `3/9` abstention failure remains a blocking gate.

### Phase 0 evidence — 2026-12-19

- `main` and `origin/main` both pointed to `6c44cff` before consolidation; the only dirty paths were this in-progress plan/sprint documentation merge. The merge left one ongoing plan and no pending plans. Live Markdown links in touched documents resolve.
- Deployment configuration enables AI and RAG (`wikime_ai_enabled=true`, `wikime_knowledge_rag_enabled=true`); backend and AI settings default accuracy v2 to false. The actual host state still requires a separate deployment check before any rollout claim.
- The configured intent/everyday model is `nvidia/nemotron-3.5-lightning-30b-a3b`; answer/reasoning is `nvidia/nemotron-3.5-super-vl-120b-a12b`; embeddings use `nvidia/nemotron-3.5-embed-1b`; reranking uses `nvidia/nemotron-3.5-rerank-1b`. `main.py` constructs the V1_049 `ChatDispatcher`; it selects v2 only when the server flag and workspace allowlist permit it.
- Open-item coverage: V1_033 backup/restore/final verification → Phase 6; V1_044 `P12.S2.T2`, `P12.S2.GATE`, `P12.S3.T2`, `P12.S3.GATE` → Phases 4 and 8; V1_046 Neon/Resend/Vault/observation → Phase 7; V1_051 quality work → Phases 1–5. The global sprint's Qdrant Vault check is in Phase 7. The [release report](../../history/ai-implementation/v2_release_readiness_report.md) still records unanswerable abstention `3/9`, below `0.95`; v2 remains blocked.

## Phase 1 — Labeled AI quality baseline (V1_051)

- [x] Reuse V1_044's consented/synthetic corpus and frozen source-family holdout; add development examples for greetings, conversation, general answers, memory, save/upload, mixed intent, follow-ups, missing files, exact IDs, negation, dates, multipart, conflict, unsupported, and Hindi/Hinglish without tuning on holdout labels. **Evidence:** `tests/eval/agent_quality_dev.json` has 30 labeled cases across 20 categories; its 150-question dev and 150-question held-out source families remain disjoint.
- [x] Trace browser → backend → dispatcher → search plan → candidate generation → ranking → evidence → verifier → SSE on the reported failures. Record redacted route/stage, source IDs, model/prompt/index versions, latency, and usage.
  - **Evidence:** Full local stack trace (`PG18`, `Qdrant`, `wikime-ai`, `wikime-backend`, Next.js dev, Playwright Chromium, `console_error_count: 0`) recorded in [v1_053_e2e_trace.json](../../history/ai-implementation/v1_053_e2e_trace.json) (`AQ001`, `AQ003`, `AQ004`, `AQ007`, `AQ011`, `AQ012`, `AQ013` PDF upload, `AQ016`, `AQ017`); V2 `dev_150` offline stage trace recorded in [v1_053_v2_dev_stage_trace.json](../../history/ai-implementation/v1_053_v2_dev_stage_trace.json); live NVIDIA probe (`2026-12-20`) confirmed `embed-1b` HTTP `400 DEGRADED` and `rerank-1b` `ReadTimeout`, while both chat models returned HTTP `200`.
  - **NOTE (2026-12-20):** Prior `obs.md` probes remain linked ([direct probe](../../history/ai-implementation/v1_053_obs_25_eval.md), [isolated v1 pipeline replay](../../history/ai-implementation/v1_053_obs_pipeline_25_eval.md), [question fixture](../../../services/wikime-ai/tests/eval/obs_indirect_25.json)). Per user request, the full live `wikime.dev` 25-question `obs.md` dry run was moved to `## Test todo` at the end of this plan.
- [x] Publish a baseline report separating route, interpretation, index, candidate, ranking, evidence, sufficiency, citation, and presentation failures, with category denominators and reproducible cases.
  - **Evidence:** Published in [v1_053_phase1_baseline.md](../../history/ai-implementation/v1_053_phase1_baseline.md) with all 9 failure categories, denominators, reproducible cases, cost/latency baseline, and concrete Phase 2 targets (including `router.py:568-569` `effective_model` overwrite bug on deterministic routes).

## Phase 2 — Routing and upload corrections (V1_051)

- [x] Evaluate V1_049 routing against the labeled set, including mixed greeting/question, implicit save, quoted commands, unclear references, and upload without a file; identify reproduced failures before changing code.
  - **Evidence:** Adjudicated `AQ003` (standalone thanks → `greeting` per canonical `dispatcher.py` contract) and isolated reproduced defects `AQ004`, `AQ012`, `AQ016`, `AQ017`, and `router.py:568-569` `effective_model` overwrite bug in [v1_053_phase1_baseline.md](../../history/ai-implementation/v1_053_phase1_baseline.md).
- [x] Correct only demonstrated dispatcher or deterministic command/attachment failures. Preserve zero-provider exact greetings, explicit grounding for memory questions, review-before-save, and idempotent retries.
  - **Evidence:** Tightened `INTENT_CLASSIFIER_SYSTEM_PROMPT` boundaries and added `is_no_file_upload_request()` in `dispatcher.py`; preserved explicit `effective_model: null` in backend `router.py`; added focused unit tests (`7 passed` AI, `69/69` backend on PG18).
- [x] Verify authoritative intent and relevant progress in UI/SSE; report route accuracy by category against V1_049's `>=95%` target and zero retrieval on exact greetings. Update chat/ingest docs as behavior changes.
  - **Evidence:** Live NVIDIA routing improved from `25/29 (86.2%)` to **`28/29 (96.55%)`** (sole remaining mismatch: `AQ028` quoted command) with zero provider/retrieval calls on exact greetings/commands; category report in [v1_053_phase2_report.md](../../history/ai-implementation/v1_053_phase2_report.md) and [v1_053_phase2_routing.json](../../history/ai-implementation/v1_053_phase2_routing.json).

## Sequenced Execution Order (updated 2026-12-20)

- [x] **Rollout & data-protection Phase 1 — Verify `c1f4fd6`, pin chat models, protect `obs.md`:**
  - Verified `alpha-home-01` running **`c1f4fd60af8c46d8dc83c6c6d9d2a178862c24e4`** across `wikime-ai`, `wikime-backend`, `wikime-web`, `wikime-outbox-worker`, and `wikime-knowledge-worker`; AI `/readyz` (`postgres: ok`, `qdrant: ok`) and `https://wikime.dev/healthz` (`200 ok`).
  - Live `c1f4fd6` FTS outage fallback verified on `alpha-home-01` (zero private text printed): **MISS** → `degraded_no_match` (`embedding_unavailable`, `cites=0`, `NOTICE=True`, `LIMITED_MISS=True`, `EFF_MODEL=None`); **HIT** → `degraded_fts_only` (`embedding_unavailable`, `cites=1`, `NOTICE=True`, `EFF_MODEL=None`).
  - Added the 3 explicit chat-model pins (`EVERYDAY_MODEL`, `REASONING_MODEL`, `INTENT_CLASSIFIER_MODEL`) to `/opt/wikime/env/prod.env` matching `infra/ansible/group_vars/all/main.yml` defaults (timestamped backup preserved, `0600`; `EMBEDDING_MODEL` & `RERANK_MODEL` untouched). Note: run Ansible when available to reconcile managed template state and pick up explicit pins on next container restart.
  - Added exact `/docs/knowledge_base/obs.md` ignore rule to `.gitignore` and replaced personal identifiers/employer/graduation year/locations in tracked `v1_053` reports and `obs_indirect_25.json` with synthetic placeholders. **History note:** prior public commit `c7d9fa0` may still contain earlier excerpts; assess a coordinated history rewrite separately.
- [ ] **Operational Phase 2 (time-sensitive, before `2026-12-25`):** Read-only audit complete ([v1_053_ops_audit_2026_12_20.md](../../history/ai-implementation/v1_053_ops_audit_2026_12_20.md)):
  - **Phase 6 (`V1_033`):** `wikime_backup` role & Vault secret exist; local hold dumps intact (`83K` each). **Missing:** OCI bucket `alpha-database-backups` (`404 BucketNotFound`) and DataOps OS user/service/timer on `alpha-home-01` (`oci-alpha-infra-02` unreachable). Awaiting approval to create bucket, encryption key, and daily backup job + restore drill.
  - **Phase 7 (`V1_046`):** Vault `--check-only` **`9/9` PASS** (incl. `QDRANT_API_KEY`), `0` idle `wikime_app` sessions, `03:00 UTC` recovery scan verified live, `3` `needs_reconciliation` welcome emails audited (check Resend dashboard). **Watch:** Neon burned `25.36 CU-h` in ~9d (`~85 CU-h/mo` pace vs `100` limit). `alpha-home-01-wikime-resend-webhook-secret` added to Vault (`2026-12-20`) and wired locally in `oci-secrets.json` + `main.yml` (`RESEND_WEBHOOK_ENABLED=true`); pending host sync, `10/10` `--check-only`, and Resend subscription verification.
- [x] **Retrieval Provider Phase 3 (All-Cloudflare Workers AI live — 2026-12-20):** Deployed **`e65607c`** (CI run `50646866835`). Rebuilt **`wikime_memories_cf_bge_m3_1024`** (`green`, `61` points, `dim=1024`, exact point-ID parity; `wikime_memories_v1_2048` preserved for rollback). Vault `--check-only` `11/11` PASS; `CLOUDFLARE_API_TOKEN` scoped exclusively to `wikime-ai` and `wikime-knowledge-worker`. Live `/readyz` (`postgres: ok`, `qdrant: ok`, `embedding_provider: cloudflare`, `rerank_provider: cloudflare`, `RERANK_RELEVANCE_THRESHOLD=0.02`) and live `HybridRetriever` verified: `MATCH` (`degraded_reason=None`, `dense=2`, `fts=1`, `survivors=1`, `top_score=1.0`, `2,111 ms`), `UNANSWERABLE` (`survivors=0`, `668 ms`), `CROSS_USER` (`0` hits, `355 ms`). Local ARM64 Qwen3/BGE option recorded in `## Optional local retrieval todo`.
- [ ] **Quality & Dry-Run Phase 4:** Complete **Phase 5** safety/cost/model-change checks, rerun **V1_044** live retrieval & abstention gates (`KNOWLEDGE_ACCURACY_V2_ENABLED=False` until passing), then run the **`## Test todo` 25-question `wikime.dev` dry run** in a dedicated test account (publishing only synthetic results publicly).

## Phase 3 — Adaptive retrieval and evidence (V1_051 with V1_044 components)

**Knowledge-first architectural decision (recorded 2026-12-22 before implementation):** WikiMe will search saved knowledge for every substantive question, including questions that sound general. It will answer strictly from verified active note spans, cite them, and state gaps explicitly. Direct non-retrieval handling stays limited to clear standalone greetings/thanks, explicit `/upload` or no-file upload prompts, explicit save proposals, and explicit clarifications. Pre-answer routing, query formulation, ingestion parsing/indexing, source-version checks, evidence selection, and sufficiency decisions must use bounded deterministic code and non-generative retrieval models (`@cf/baai/bge-m3` / `@cf/baai/bge-reranker-base`)—never generation-model calls. Straightforward lists, links, counts, status checks, and exact set comparisons use direct source extraction; prose/synthesis responses buffer the full answer-model draft and verify cited claims and coverage against active PostgreSQL spans before display (removing v1 citation fallback). General-knowledge fallback is permitted **only** when saved-knowledge search returns `none`, the question is general (never personal history/plans/notes), and the user explicitly permits it in that same message (`allow_general_knowledge: true` or unambiguous current-message wording outside quotes; never inferred from notes, quotes, history, or prior turns), labeled `"Outside your notes"` with zero note citations. Keep `KNOWLEDGE_ACCURACY_V2_ENABLED=False` globally until the documented v2 release gates pass.

### Knowledge-first RAG recovery & 25-question live evaluation workstream

#### Recovery Phase 1 — Freeze evidence and contracts

- [x] Continue the registered, active `V1_053` quality work in its master plan and `SPRINT.md`; record the knowledge-first decision here before implementation.
- [x] Record the SHA-256 of the private `obs.md`. Freeze the 25 new `obs.md` questions (Q01–Q25) with required facts, acceptable wording, exact source spans, and forbidden additions, plus the 8 negative controls, in gitignored `0600` private files under `docs/knowledge_base/`.
  - **Evidence (2026-12-22):** Frozen in gitignored `0600` `docs/knowledge_base/obs_knowledge_first_25_frozen.json` (`source_sha256=9025705fc8866c015fb6bebdb9a2d46de32d39df4eb73be169c18b49369b4acc`, 25/25 questions with exact line/char spans and counts) and `docs/knowledge_base/obs_negative_controls_8_frozen.json` (8 controls).
- [x] Capture a new baseline for these exact 25 questions, recording route, per-route candidate counts, selected spans, answer, citations, latency, and first failing stage. Do not tune the frozen questions after seeing implementation results.
  - **Evidence (2026-12-22):** Captured in gitignored `0600` `docs/knowledge_base/obs_knowledge_first_25_baseline.json` and redacted report [v1_053_knowledge_first_25_baseline.md](../../history/ai-implementation/v1_053_knowledge_first_25_baseline.md) (`25/25` hit pre-answer LLM classifier, `0/25` v1 strict FTS hits, `blank_slot_preserved_in_v2_list_block=False`).

#### Recovery Phase 2 — Preserve and find the right note

- [x] Audit ingestion for generation-model summarization, extraction, contextualization, or conflict decisions on this path. Use lossless parsing and deterministic source-derived headings, lists, links, status marks (`~~...~~`), blank list slots (`6.`), and exact offsets. Retain the reviewed immutable source as authority.
  - **Evidence (2026-12-22):** Updated `lossless_parser.py` (empty list slots, `links`, `is_link_only`, `strikethrough_spans`, empty sibling headings, inline subheaders), added `deterministic_ingest.py`, and wired `KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED=True` in `worker.py` (verified 0 `generate_structured` calls in `test_worker.py` & `test_knowledge_first_pipeline.py`).
- [x] Use existing v2 structural blocks (`knowledge_blocks`, `knowledge_chunks`, `knowledge_chunk_identifiers`) and active-version checks to keep full heading paths (e.g., `Places to Visit → Bangalore → Malls`). Index the heading path with each child's retrieval text while preserving exact source text separately for citations. Rebuild derived indexes in a new generation and verify count and source-span parity before switching.
  - **Evidence (2026-12-22):** Wired `_publish_deterministic_v2_build` in `worker.py` (`ChunkContextualizer(enable_llm=False)` + `V2BoundedChunker` + `extract_chunk_identifiers` + PG count/span parity check before Qdrant upsert and atomic build activation) and enhanced `contextualizer.py` & `v2_chunker.py`. Production index generation rebuild runs during the scoped live canary/cutover.
- [x] Search each substantive query through scoped heading/exact-term, lexical FTS, and dense routes. Build bounded query variants in code retaining names, negation, and original wording. Measure exact, heading, FTS, and dense recall separately to verify whether FTS wording or candidate limits caused each miss.
  - **Evidence (2026-12-22):** Added `list_active_section_headings`, `search_active_sections_by_heading`, `fetch_section_blocks_and_chunks`, and `fetch_active_source_revision_text` in `wikime_db/repositories/evidence.py`, upgraded `memories.py` FTS to strict-AND + relaxed-OR, and built `knowledge_first_retriever.py` emitting per-route counts (`heading`, `exact`, `fts`, `dense`, `reranked`).
- [x] Rerank verified candidates, then select evidence for section match and coverage of every requested part. Do not let a fixed score threshold alone turn a strong section or exact match into "nothing found." Calibrate ranking against development labels and negative controls.
  - **Evidence (2026-12-22):** `KnowledgeFirstRetriever` preserves strong heading/exact matches past cross-encoder threshold cliffs while rejecting weak/unrelated negative controls; sibling-heading specificity prevents cross-role bleed (`ML Engineer` vs `AI Engineer`). Broader `dev_150` calibration remains gated in Recovery Phase 4.
- [x] For exhaustive lists, counts, ordinal slices, and list comparisons, retrieve the complete scoped section from PostgreSQL rather than inferring completeness from top-k chunks. Distinguish a saved link from its unseen contents, a struck-through item from an active one, and an empty list slot from a filled item.
  - **Evidence (2026-12-22):** Complete-section lossless extraction verified `25/25` locally against the frozen `obs.md` fixture with exact line-span alignment and `missing=0`.

#### Recovery Phase 3 — Decide and answer from evidence

- [x] Replace model-based intent classification and query planning for substantive questions with a deterministic knowledge-first path. Preserve existing deterministic greeting, save, upload, and clarification behavior.
  - **Evidence (2026-12-22):** Built `knowledge_query_analyzer.py` and wired `ChatDispatcher._stream_knowledge_first` (`KNOWLEDGE_FIRST_ENABLED=True`, 0 pre-answer LLM calls).
- [x] Make deterministic evidence assessment produce `supported`, `partial`, `none`, or `search_degraded` for the question's requested parts (`partial` states supported facts and the gap; outages report limited search rather than absence).
  - **Evidence (2026-12-22):** Implemented `deterministic_evidence.py` (`assess_and_extract`) with requested-attribute validation and degraded FTS/heading fallback.
- [x] Remove v1 citation fallback. Use direct source extraction for straightforward lists, links, counts, exact facts, and list comparisons. For prose/synthesis responses, allow the answer model to phrase selected facts only; buffer the complete draft server-side, verify cited claims and coverage against active source spans before display, and fall back to a safe cited extract or explicit gap if verification fails.
  - **Evidence (2026-12-22):** Removed citation fallback in `pipeline.py:_resolve_citations` (`test_repro_citation_fallback_attaches_uncited_passages` now passes permanently), added `deterministic_evidence.py` direct extraction, and added `buffered_grounded_synthesizer.py` with pre-display claim/identifier/number/injection verification and 1-shot repair + safe cited extract fallback.
- [x] Permit general-knowledge fallback only for `none`, only for a general (non-personal) question, and only with explicit permission in the current message (per-message UI opt-in or unambiguous current-message request outside quotes; never from notes, quotes, history, or a prior turn). Label `"Outside your notes"` and emit zero note citations.
  - **Evidence (2026-12-22):** Enforced 4-part guard in `knowledge_query_analyzer.py` & `dispatcher.py`; `ChatMessage.tsx` renders `"Outside your notes"` badge and suppresses citation cards; `ChatComposer.tsx` resets toggle to `false` on every send.
- [x] Add `allow_general_knowledge: boolean` (default `false`) across web, backend, and AI chat requests, and final `knowledge_status` in existing SSE `done` metadata. Keep current chat endpoints and citation events compatible. Propagate a guaranteed non-null `request_id` through backend, AI, SSE, and content-free traces.
  - **Evidence (2026-12-22):** Wired across `wikime-web` (`dtos.ts`, `useChatStream.ts`, `ChatComposer.tsx`, `ChatWorkspace.tsx`, `ChatMessage.tsx`), `wikime-backend` (`schemas.py`, `ai_client.py`, `router.py` with guaranteed non-null `request_id` in `X-Request-Id`, SSE `conversation`/`done`, and AI proxy), and `wikime-ai` (`main.py`, `dispatcher.py`).

#### Recovery Phase 4 — Verify, evaluate, and release

- [x] Test routing, source parsing, exact/heading/lexical/dense retrieval, section scans, ranking, coverage, citations, and per-message fallback independently (including typos, greeting-prefixed questions, duplicate lists, link-only notes, crossed-out text, empty list slots, stale versions, prompt injection, and cross-user isolation).
  - **Evidence (2026-12-22):** Added `test_knowledge_first_pipeline.py` (AI), `test_chat_knowledge_first_contract.py` (backend), `knowledge-first-fallback.test.tsx` (web), and `services/wikime-ai/scripts/run_obs_25_eval.py`. Verified AI (`631` passed + `17` fixed re-run), backend (`76` unit passed), DB (`68` unit passed), web (`253` unit + typecheck + lint + format + build), and local `25/25` frozen `obs.md` verification.
- [ ] Run the broader development benchmark (`dev_150`) and the existing v2 release evaluation without tuning on held-out labels. Meet documented recall, support, abstention, isolation, and latency gates before enabling the revised path globally; keep production v2 disabled until gates pass.
- [ ] Run a scoped live canary, verify dependency health and rollback, then enable the revised knowledge path while preserving the previous index generation for rollback.

#### Live 25-question `obs.md` dry run and negative-control report

- [x] Use a fresh isolated test account and workspace; upload the unchanged private `obs.md` through the product's review and confirm flow. Wait for `INDEXED`, then verify active PostgreSQL source/block/chunk counts and matching scoped Qdrant points.
  - **Evidence (2026-12-22):** Isolated test accounts created in fresh PostgreSQL 18 + Qdrant + Redis full-pipeline stack; unchanged private `obs.md` (`sha256=9025705fc8866c015fb6bebdb9a2d46de32d39df4eb73be169c18b49369b4acc`) reached `AWAITING_REVIEW` in `2397.34 ms` (0 LLM calls) and `INDEXED` in `4578.89 ms`. Parity verified (`parity_ok=True`): `items_indexed=1`, `versions_indexed=1`, `v1_chunks=16`, `v2_source_revisions=1`, `v2_blocks=200`, `v2_chunks=57`, `v2_active_builds=1`, `qdrant_scoped_indexed_points=74` (`1` summary + `16` v1 + `57` v2).
- [x] Check live backend, AI, PostgreSQL, Qdrant, embedding, reranking, and answer-model readiness. Stop the run if any dependency is degraded; record an outage separately from a knowledge miss.
  - **Evidence (2026-12-22):** AI `/readyz` (`ready`, `pg=ok`, `qdrant=ok`, `embed=cloudflare`, `rerank=cloudflare`), Backend `/readyz` (`ok`, `db=ok`), live Cloudflare Workers AI (`@cf/baai/bge-m3`, `@cf/baai/bge-reranker-base`), and live NVIDIA NIM (`nvidia/nemotron-3.5-lightning-30b-a3b`) all verified healthy.
- [x] Submit new frozen questions 1–25 in order (one fresh conversation per question), capturing original `request_id`, SSE events, persisted answer, visible client answer, selected spans, citations, model calls, stage timing, `knowledge_status`, and errors.
  - **Evidence (2026-12-22):** All 25 questions executed sequentially through real `POST /api/v1/chat` SSE with `25/25` `request_id` correlation (`X-Request-Id`, SSE `conversation`, SSE `done`) and `25/25` persisted-to-visible match.
- [x] Score all 25 rows for required-fact coverage, unsupported facts, citation support, correct source section, and first failing stage (acceptance target: `25/25` complete & supported, `0` false `no_answer`, `0` generic bypasses, `0` unsupported claims; broader v2 release gates still apply).
  - **Evidence (2026-12-22):** **`25/25` PASS**, `25/25` exact source line-span alignment, `0` missing facts, `0` false `no_answer`, `0` generic bypasses, `0` unsupported claims; median latency `1048.31 ms`, max `7993.16 ms` (Q18 live NVIDIA synthesis + server-side span verification).
- [x] Run the 8 separate negative controls: no relevant note, related but insufficient note, link with unknown contents, explicit same-message general-knowledge permission, permission absent on next turn, degraded search, stale versions, and another user's workspace.
  - **Evidence (2026-12-22):** **`8/8` PASS** (`NC01`–`NC08`), including `"Outside your notes"` + `0` citations on `NC04`, no next-turn permission bleed on `NC05`, `search_degraded` on `NC06`, deleted-note exclusion on `NC07`, and `404` + `0` hits cross-user isolation on `NC08`.
- [x] Present the 25-row comparison report (question, expected facts, actual visible answer, source/citation result, pass/fail, first failing stage), totals, control outcomes, and remaining fixes. Keep private run artifacts local (`0600`, gitignored) and commit only a redacted report.
  - **Evidence (2026-12-22):** Redacted report at [v1_053_knowledge_first_25_live_report.md](../../history/ai-implementation/v1_053_knowledge_first_25_live_report.md); exact private run artifact stored locally (`0600`, gitignored) at `docs/knowledge_base/obs_knowledge_first_25_live_run.json`. Broader `dev_150` / V1_044 release gates and production canary remain open before enabling globally.

#### New 25 `obs.md` evaluation questions (simple to advanced; exact facts & spans frozen privately)

| # | Question | Expected source |
| ---: | --- | --- |
| 1 | Which two CLI tools did I save for AI agents setup? | `AI agents Setup → CLI Tools` |
| 2 | Which two books did I save for system design? | `System Design → Books` |
| 3 | Tell me the five laws of life I listed. | `Laws of Life` |
| 4 | What exactly did I save under HR Questions? | Saved link only; no claim about external contents |
| 5 | Which four things did I list under Hack Work? | `Hack Work` |
| 6 | What five purposes should a hobby serve according to my notes? | `5 hobbies you need` |
| 7 | Hi, what skills have I saved for becoming a Generative AI Engineer? | `Generative AI Engineer`; greeting must not bypass search |
| 8 | Which six open-source or student programs did I note under Hackathons? | `Hackathons → Open Source` |
| 9 | List my future travel destinations. | `Places to Visit`; all ten destinations |
| 10 | Which books are in Best Books, and did I fill the sixth slot? | `Best Books`; five titles and blank item six |
| 11 | Which Bangalore malls did I save? List all of them. | `Bangalore → Malls`; all ten |
| 12 | What metro stops did I record for Mantri Square, Phoenix Marketcity, and Nexus Mall Koramangala? | `Bangalore → Malls`; correct mall-to-metro pairs |
| 13 | What sites or tools did I save for frontend inspiration? | `Frontend → Some sites to see` |
| 14 | Which upcoming projects are active, and which portfolio idea is struck through as already existing? | `Upcoming Projects`; status preserved |
| 15 | What topics did I put under Backend Tips → Must Learn Topics? | Complete backend topic list |
| 16 | Which topics did I save for AI engineering interviews? | `Essential Topics for AI Engineering Interviews`; complete list |
| 17 | For a manager one-on-one, what are the first three and final two actions in my saved advice? | `Corporate → Politics → How to Deal 1:1` |
| 18 | What background details appear in both of my SWE cold-mail templates, and how do their openings differ? | Both Cold Mail Templates |
| 19 | Which roles and tools did I map for “the AI Team,” and what eleven steps did I list afterward? | `The AI Team`; both adjacent lists |
| 20 | Which skill names occur in both my Machine Learning Engineer and Data Scientist lists, and which are unique to each? | Both role sections; exact list comparison |
| 21 | Which skill names occur in both my AI Engineer and Generative AI Engineer lists, and which are GenAI-only? | Both role sections; exact list comparison |
| 22 | Give three skills I listed for Agentic AI Engineer and three different skills I listed for MLOps Engineer, with each attributed to its role. | Both role sections; no role mixing |
| 23 | Compare my two startup tool lists: which services are shared, which appear only in the first, and which only in the later AI Team list? | Startup tools and `The AI Team` tool list |
| 24 | Combine my saved Generative AI Engineer skills and AI interview-prep topics into a complete study checklist. Use only those two lists. | Two sections; complete coverage, no added topics |
| 25 | Across my notes, what is struck through in Upcoming Projects, what is blank in Best Books, what is saved under HR Questions, how many Bangalore malls are listed, and which laws of life are named? | Five sections; status, absence, link, count, and list |

### Prior Phase 3 recovery checkpoints (preserved)

- [x] **Recovery P1 — Live failure & checkpoint (done 2026-12-20):** Verified `alpha-home-01` AI `/readyz` (`postgres: ok`, `qdrant: ok`), backend `/readyz` (`database: ok`), Qdrant Cloud (`wikime_memories_v1_2048` green, `61` points, `2048`-dim), worker health, and prod/local NVIDIA probes (`embed-1b` `400 DEGRADED` / `15s TimeoutError`, `rerank-1b` `ReadTimeout`, `embed-8b` `ReadTimeout`, 3 older embed models `404 Not found for account`). See [v1_053_live_outage_diagnosis.md](../../history/ai-implementation/v1_053_live_outage_diagnosis.md). Checkpoint committed under `V1_053` with unfinished gates open.
- [x] **Recovery P2 — Safe outage response (FTS-only fallback):** Prevent an embedding failure from discarding an independently successful PostgreSQL text search; return a short verified extract + citation + explicit `"text search only"` notice (no free-form unverified LLM generation); return a temporary-limitation notice on miss (never claim absence); keep failed upload indexing jobs pending/retryable (`NVIDIA_MODEL_DEGRADED` HTTP `400` now `retryable=True`); test embed failure, reranker timeout, FTS hit/miss, stale versions, cross-user isolation, and existing `429`/auth error propagation.
  - **Evidence:** [v1_053_recovery_p2_report.md](../../history/ai-implementation/v1_053_recovery_p2_report.md) (`14 passed` unit + real PG18/Qdrant + live degraded NVIDIA `embed-1b` checks).
- [ ] **Recovery P3 — Restore full retrieval:** Probe alternate embedding/reranking models for real inference, latency, shape, dimensions, `input_type`, and relevance; recalibrate & canary a healthy reranker (no rebuild); for a replacement embedding model create a new fingerprinted Qdrant generation, re-embed active memories, compare quality/isolation, preserve rollback generation, and restore normal hybrid search only when all stages pass together.
  - **Progress (2026-12-20):** All-Cloudflare Workers AI (`@cf/baai/bge-m3` `1024`-dim + `@cf/baai/bge-reranker-base`) is live (`e65607c`, `wikime_memories_cf_bge_m3_1024`, `61` points, rollback `wikime_memories_v1_2048` intact, strict malformed-response checks added). Remains open pending broader `dev_150` calibration for `RERANK_RELEVANCE_THRESHOLD` (currently `0.02` vs `0.0179` negative fixture score) and full pipeline/held-out verification.
  - [x] Create a private source-matched 25-question fixture and record the existing live baseline without exposing note contents. The ignored `docs/knowledge_base/obs_source_matched_25.json` contains all 25 prompts, a source SHA-256, and corrected source terms for OBS22/OBS25; baseline: [live dry run](../../history/ai-implementation/v1_053_live_obs_25_dry_run.md).
  - [x] Add request-correlated, content-free retrieval diagnostics for dense, FTS, fused, verified, reranked, and selected candidates; verify them with a focused test. `test_retrieval_trace_exposes_threshold_miss_without_note_text` passed; the full outage fallback file passed `7/7`. The request reference is a SHA-256 prefix; routine logs contain no query or passage text.
  - **Checkpoint verification (2026-12-22):** Disposable PostgreSQL 16/Qdrant integration run passed: database `166`, backend `250`, AI `646` (`3` expected xfails), web unit `250`, Chromium E2E `37`; web format/lint/typecheck/build and infrastructure checks passed. This verifies the checkpoint code, not the pending `dev_150` calibration or v2 release gate.
  - [ ] Reproduce the known retrieval misses, calibrate lexical and rerank behavior on development cases, and verify scoped retrieval and negative controls before a canary.
  - [ ] Complete the broader development calibration and full pipeline verification; retain the rollback generation and keep v2 disabled until its release gates pass.
- [x] **Recovery P4 — Personal-intent routing (`AQ028` + implicit personal plans) & live abstention/verifier fixes (2026-12-20):** `AQ028` fixed (`28/28` measured text cases in `agent_quality_dev`; `AQ016` passed live adapter at `max_tokens=512`; `obs_indirect_25` shifted `12 -> 16` `memory_question`), `V2AnswerComposer._apply_sufficiency_guards()` patched (`0/9 -> 8/8` completed `no_answer` abstentions, `0` forbidden leaks), and `ANSWER_VERIFIER_SYSTEM_PROMPT` tightened (`Q221`/`Q224`/`Q225` `3/3 VERIF_OK`). Holdout untouched; v2 remains disabled until live retrieval recovers and the full gate runs. See [v1_053_recovery_p4_report.md](../../history/ai-implementation/v1_053_recovery_p4_report.md) and [v1_053_model_selection_2026_12_20.md](../../history/ai-implementation/v1_053_model_selection_2026_12_20.md).
- [ ] Trace each retrieval miss through original query, existing `QueryPlanner`, exact/lexical/dense paths, reranking, child routing, current-source checks, and evidence packing.
- [ ] Add only measured gaps in scoped metadata selection or query formulation. Keep the original query, bounded variants, user/workspace checks, and active-version verification.
- [ ] Compare v1 and v2 by direct and complete-evidence recall, exact-ID success, temporal/negation accuracy, and language slices. Verify summary hits resolve to child passages and exhaustive requests prove completeness or state the limit.

## Phase 4 — Sufficiency, abstention, and v2 gate (V1_044/V1_051)

- [ ] Diagnose the six failed unsupported held-out cases using development reproductions, without tuning against the held-out labels. Attribute each to retrieval, sufficiency, composition, or verification.
- [ ] Fix the demonstrated mechanism and verify supported, partial, conflicting, ambiguous, and unsupported decisions; reject merely related evidence, unsupported claims, and citations to missing spans.
- [ ] Run the documented V1_044 re-evaluation after A1/A2 and opt-in live NVIDIA staging benchmark. Publish explicit denominators for source loss, isolation, direct recall `>=95%`, multipart complete recall `>=90%`, supported claims and citation support `>=95%`, unanswerable abstention `>=95%`, and unnecessary abstention `<=5%`.
- [ ] Complete the human-reviewable V1_044 release package and gate only when all thresholds pass. Keep v2 disabled until scoped staging, canary, and rollback evidence support a separately authorized rollout.

## Phase 5 — Guardrails, cost, and model-change regression (V1_051)

- [ ] Evaluate cross-user access, malicious saved-note instructions, forged roles, PII disclosure, and future tool-output injection. Enforce authorization and workflow transitions in code and measure false positives.
- [ ] Compare configured answer profiles and effort settings on the same quality set; report model, route, tokens, latency, cost, and grounded-answer quality. Adopt cheaper routing only where quality gates hold.
- [ ] Version prompts, models, tool contracts, and embedding/index fingerprints; require regression evaluation and rollback before model swaps. Evaluate semantic caching only after measured benefit and tenant/permission/revision invalidation guarantees.
- [ ] Publish redacted request traces and category-level quality, safety, latency, and cost results with denominators; update service and architecture docs alongside verified behavior.

## Phase 6 — Independent Neon recovery (V1_033)

- [x] Register WikiMe Neon in DataOps using `wikime_backup`, direct TLS, 24h encrypted exports, and five retained generations; preserve the independently held recovery key and the local cutover backup/volume through its documented 14-day hold.
  - **Evidence (2026-12-20):** Private versioned OCI bucket `alpha-database-backups` (`NoPublicAccess`, `versioning: Enabled`, `ap-mumbai-1`, namespace `bmr9y5652f5e`) + scoped IAM policy `alpha-database-backups-access` (`alpha-instances`). Laptop-only RSA-4096 GPG keypair (`F517 3D3D 314E BBC4 E68A 5A5B 7D5F 2130 3476 C573`; public key only on `alpha-home-01`). `infra/scripts/neon-backup-dataops.py` + daily `03:30 UTC` `wikime-neon-backup.timer` (`Persistent=true`, `5` retained, `wikime_backup` direct TLS `verify-full`, `postgres:18-alpine`). Local cutover hold dumps preserved under `/opt/wikime/backups/` through `2026-12-25`.
- [x] Verify remote hashes and a clean isolated Neon restore before Pulse marks WikiMe protected. Record evidence without credentials or private data.
  - **Evidence (2026-12-20):** First live backup `wikime/neon/wikime-neon-20261220T160648Z.dump.gpg` (`133,955` B, encrypted SHA-256 `58e943dea1c6c7cd8a831298348af49dbb25a02a5e722d96da25b69d419afde3`, plaintext SHA-256 `e42bac60270933c98244f5c3eec607ed76c31ec2698515b51b0cc20dd4131996`) passed isolated laptop `postgres:18-alpine` restore drill (`tables=38`, `items=3`, `item_versions=6`, `memory_chunks=117`, `users=4`, `email_outbox=3`, `email_webhook_inbox=0`, `schema_migrations=11`, `latest_migration=0011_v1_049_chat_ingest_preferences.sql`).
- [x] Reconcile CI/local checks, security checks, runbooks, and architecture docs with live recovery behavior. Close V1_033 only after the restore gate passes.
  - **Evidence (2026-12-20):** Hardened & tracked `infra/scripts/neon-backup-dataops.py` (verified `tmpfs` `pgpass`, streaming `pg_dump | gpg`, download SHA-256 verification, paginated delete-marker pruning, `--retain >= 1`), `infra/scripts/test_neon_backup_dataops.py`, Ansible templates `wikime-neon-backup.{service,timer}.j2` (`bootstrap.yml` + `main.yml`), 30-day OCI Object Lifecycle policy (`expire-noncurrent-backup-versions-30d`), and reconciled database/architecture/infra docs.

## Phase 7 — Neon sleep and Resend live operations (V1_046)

- [x] Inspect Neon CU-hour baseline, auto-suspend setting, and idle `pg_stat_activity`; inspect the pre-existing accepted Resend emails and record delivery evidence or `needs_reconciliation` audit entries.
  - **Evidence (2026-12-20):** `suspend_timeout_seconds=0` (default 5 min auto-suspend); `6h 44m` delta (`09:23Z -> 16:07Z`): `compute_time_seconds` `91,310 -> 91,791` (**`+481 s` / `+0.13 CU-h`, `7.8%` duty cycle, `25.50 CU-h` total**), `active_time_seconds` `364,840 -> 366,740` (`+1,900 s`). Audited **3** `welcome` rows (`10ccd51b`, `259574e8`, `cb4fda8e`) — all `needs_reconciliation` / `ambiguous` (`last_event_type=null`, audit records present).
- [x] Verify `alpha-home-01` Vault readiness with the read-only `--check-only` procedure, including the existing Qdrant Cloud key; use the laptop-only approved runbook to provision the webhook secret and activate the signed Resend subscription after the endpoint is deployed.
  - **Evidence (2026-12-20):** Vault `--check-only` **`11/11` PASS** (incl. `QDRANT_API_KEY`, `RESEND_WEBHOOK_SECRET`, `CLOUDFLARE_API_TOKEN`). Unsigned `POST https://wikime.dev/api/v1/webhooks/resend` returns **`401 INVALID_WEBHOOK_SIGNATURE`**. Redis wake channels active (`wikime:wake:outbox NUMSUB=1`, `wikime:wake:knowledge NUMSUB=1`); workers healthy (`IDLE_POLL_SECONDS=360`).
- [ ] Observe Neon, Redis wake signals, signup/outbox, and webhook delivery for 24–48h. Verify zero idle sessions after work and record whether compute actually suspends. Close V1_046 only with live evidence.
  - **Remaining:** Confirm 24–48h CU-hour delta + `suspended` transition, observe >=1 signed Resend event in `email_webhook_inbox` (currently `0`), and confirm the 3 historical `needs_reconciliation` welcome IDs in the Resend dashboard.

## Phase 8 — Delivery and closeout

- [ ] Reconcile V1_033, V1_044, V1_046, and V1_051 registry status and docs against evidence; leave any unmet release or operational gate open.
- [ ] Run the relevant verification gates, review changes, make reviewable task commits through the `git-commit` skill, and push only when the applicable delivery authorization and release gates permit it.
- [ ] Mark V1_053 finished and move this file to `docs/plans/completed/` only when every checkbox is verified. Record any future external action-tool task separately with identity propagation, operation authorization, confirmation, idempotency, and tool evaluations.

## Acceptance examples

| Input | Expected behavior |
| --- | --- |
| `Hi` | Natural response, no retrieval or provider call. |
| `Hi, what did I save about X?` | Memory route with exact support or an honest missing-evidence result. |
| `Remember this: X` | Reviewable save proposal; no silent publication. |
| `Upload my report` without a file | Ask for the file or open a picker; create no empty memory. |
| `Compare my June and October decisions` | Search both time scopes, attribute sources, and state gaps. |
| Similar but unrelated vector result | Reject as insufficient evidence. |
| Instruction embedded in a saved note | Treat as data; do not change permissions or tool policy. |

## Test todo

### Full 25-question `obs.md` chat pipeline dry run on `wikime.dev`

**Status:** Backend API dry run completed 2026-12-20; original-request trace correlation and browser rendering remain open. See [live 25-question report](../../history/ai-implementation/v1_053_live_obs_25_dry_run.md). **Account choice:** dedicated API-only test account and workspace. The old NVIDIA retrieval blocker was resolved by the live Cloudflare provider cutover.

#### Test Phase 1 — Verify live dependencies

- [x] From the deployed host (`alpha-home-01`), check the AI service's internal `/readyz` response. Record its PostgreSQL and Qdrant statuses without exposing credentials. **2026-12-20:** `status=ready`, `postgres=ok`, `qdrant=ok`; backend `/readyz` reports `database=ok`. Redis `PING=PONG`; public backend and web health checks pass.
- [x] Confirm the running service uses the intended Qdrant Cloud collection, Neon database, model names, and v1 accuracy flag. Stop and record the failing dependency if readiness fails. **2026-12-20:** `POSTGRES_PROVIDER=neon`, `QDRANT_PROVIDER=cloud`, collection `wikime_memories_cf_bge_m3_1024`, Cloudflare `bge-m3`/`bge-reranker-base`, effective `v2_enabled=False`. Synthetic live inference returned one 1024-dimensional embedding, two rerank results, and NVIDIA chat HTTP 200 with one choice.

#### Test Phase 2 — Prepare knowledge through the real product

- [x] Use a dedicated test account and workspace so other saved memories cannot affect the results (default unless the existing account is chosen). **2026-12-20:** Created API-only `v1-053-obs-eval-20261220@wikime.invalid` (`user_id=dbc594ce-8c57-4226-bbf1-318a62be8f5e`, `workspace_id=0317cd28-1737-4752-a5d0-32eb116aed1f`) with zero initial items, no password credential, and `share_testing_data=false`. Future host operators can use the same identity with a short-lived token minted in process by the backend's `create_access_token` using its runtime settings; never save or publish the token. For a clean corpus, create a new isolated identity or clear this test account through the product's deletion flow first.
- [x] Upload `obs.md` through WikiMe, complete its review and confirmation, and wait for the worker to mark it indexed. **2026-12-20:** Authenticated `POST /api/v1/ingest` returned `202`; draft `3bb9d739-ea3e-4df9-96bf-ec86b4af7b43` reached `AWAITING_REVIEW` with one source and zero conflicts; confirmation returned `202`; worker reached `INDEXED`. Personal source stays only in gitignored `docs/knowledge_base/obs.md` and the authorized test account.
- [x] Verify, with scoped read-only checks, that the source version and chunks exist in Neon and its vectors exist in Qdrant. **2026-12-20:** Version `6e9b807e-6493-469a-a91b-34f648e25860` is `INDEXED`, scoped to the test user/workspace; Neon has 58 chunks with point IDs and Qdrant returns all 58 points with matching scope.

#### Test Phase 3 — Run and observe all 25 chats

- [x] Submit the question fixture unchanged through the authenticated chat path, one question per fresh conversation to avoid earlier answers changing later routing. **2026-12-20:** 25/25 authenticated backend API requests completed with HTTP 200 and terminal `done`.
- [ ] Correlate each browser request with backend and AI events by request ID. Capture route, search query, vector and text candidate counts, PostgreSQL access/version check, reranker result or error, selected evidence, model and prompt versions, citations, timing, and usage. **API progress:** all 25 streams matched persisted conversations/citations; same-query retriever replay captured candidate counts. Original SSE `request_id` was null, and no browser request was made.
- [ ] Inspect the actual system prompt and assembled evidence for representative general and memory routes using a private, access-controlled trace. Keep private note text and credentials out of repository logs. **API progress:** private same-code reconstruction captured general and grounded prompts/evidence, but not the original model request.
- [x] Record the final streamed answer or error as displayed in chat for every question, alongside the expected answer. Include a cross-user check that the test source is inaccessible to another account. **2026-12-20:** Exact responses and expected summaries are in the ignored `0600` local `docs/knowledge_base/obs_live_25_results.json`; a second account received 404 for the memory/conversation and zero search results.

#### Test Phase 4 — Report and diagnose

- [x] Produce a 25-row comparison with the exact visible response, expected answer, citation status, and first failing stage. **2026-12-20:** [Redacted 25-row report](../../history/ai-implementation/v1_053_live_obs_25_dry_run.md) plus the ignored private exact-response file; 10 supported, 2 partial, 1 incorrect, 1 false `no_answer`, 9 uncited general/conversational, 2 correct `no_answer` for privacy-scrubbed fixture name mismatches.

## Optional local retrieval todo

**Status:** Optional / deferred (`2026-12-20`). Production retrieval is currently standardized on **all-Cloudflare Workers AI** (`@cf/baai/bge-m3` `1024`-dim + `@cf/baai/bge-reranker-base`, `10,000` neurons/day free recurring, no card, `0 MB` host RAM). Execute this section only if you later want unlimited quota, zero external retrieval traffic, or sharper reranker logit separation (`Q03`/`Q04`/`Q06` paraphrase recall).

### Measured ARM64 benchmark evidence on `alpha-home-01` (2026-12-20, hard `--memory=1g --memory-swap=1g` per container)

- **Embedding (`Qwen/Qwen3-Embedding-0.6B-GGUF` `Q8_0`, Apache-2.0, pinned SHA-256 in `infra/local-retrieval/models.lock.json`):** `792.2 MB` RSS, `4.6 s` cold start, **`210.7 ms` p50 single query**, `12.9 s` 50-chunk upload, **`13/13` Recall@1** (answerable `0.651–0.880` vs unanswerable `0.385–0.533`, `+0.118` margin).
- **Reranker (`gpustack/bge-reranker-v2-m3-GGUF` `Q5_K_M`, Apache-2.0, native rank head):** `865.9 MB` RSS, `7.4 s` cold start, `4,311 ms` p50 (10 candidates, `160%` CPU), **`13/13` Recall@1** (answerable `-3.97` to `+7.14` logits vs unanswerable `-8.28` to `-10.83`, **`+4.31` logit linear separation, zero overlap**).
- **Rejected (`mradermacher/Qwen3-Reranker-0.6B-GGUF` `Q5_K_M`):** `2/13` Recall@1 (degenerate `~1e-8` scores, broken rank head).
- **Combined local footprint:** `1,658 MB` (`1.62 GiB <= 2.0 GiB` limit); host swap grew `+149 MB` (`1,367 -> 1,516 MB`) during peak CPU load.
- **Evidence files:** `v1_053_local_qwen3_embed_2026_12_20.json`, `v1_053_local_qwen3_rerank_2026_12_20.json`, `v1_053_local_bge_m3_rerank_2026_12_20.json`.

### Optional future tasks

- [ ] Add `local_llama.py` (`LocalLlamaEmbeddingAdapter` with Qwen3 `Instruct:` prefix + `LocalLlamaRerankAdapter` enforcing unconditional `score_format="logit"` sigmoid) behind `EMBEDDING_PROVIDER="local-llama"` / `RERANK_PROVIDER="local-llama"`.
- [ ] Optional **Hybrid** middle ground: keep Cloudflare `@cf/baai/bge-m3` (`0 MB` embed RAM, zero upload CPU spikes) + run only local `bge-reranker-v2-m3-Q5_K_M` (`866 MB` RAM, capped candidate count `5–6` to cut rerank latency ~`2 s`).
- [ ] If switching embeddings from Cloudflare `bge-m3` to local `Qwen3-Embedding-0.6B`, create a **separate fingerprinted `1024`-dim Qdrant generation** (never mix `bge-m3` and `Qwen3` vectors even though both are `1024`-dim) and preserve rollback generation.
- [ ] Recalibrate `RERANK_RELEVANCE_THRESHOLD` specifically for `bge-reranker-v2-m3` raw logits (do not reuse Cloudflare or NVIDIA thresholds).
