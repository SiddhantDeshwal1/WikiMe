# V1_053 — WikiMe Ingestion Rebuild (Three-Layer Source-Preserving Pipeline)

**Status:** Ongoing — Local Implementation Complete & Verified (2026-12-24). **Author/Assignee:** @siddhantdeshwal1.  
**Task ID:** `V1_053` (continues registered task in [`docs/PROGRESS.md`](../../PROGRESS.md); interlocked with [`plan_v1_053_knowledge_first_assistant_rebuild.md`](plan_v1_053_knowledge_first_assistant_rebuild.md) so schema migrations `0012` + `0013` and Qdrant backfill run once).  
**Branch:** `main` (implemented on `feat/v1-053-knowledge-first-rebuild`).

---

## Executive Context & Verified Root Causes

WikiMe's current knowledge-first ingestion worker creates an outline from headings, leaves extracted claims empty, checks mainly for exact duplicates, and concatenates multiple uploaded sources into one flat text stream. A line-by-line audit across `wikime-backend`, `wikime-db`, `wikime-ai`, `wikime-web`, and `infra/` confirmed the exact gaps that must be closed before demo and production cutover:

| Area | Verified Codebase Evidence | Consequence |
| --- | --- | --- |
| Multi-source concatenation | `services/wikime-ai/app/worker.py` (`L725`) joins pasted text and all uploaded files into `combined_raw = "\n\n".join(...)` under one `ingest_drafts` row. | Destroys per-file identity, hashes, attribution, and partial failure isolation. |
| Empty interpretation & exact-hash-only overlap | `services/wikime-ai/app/extraction/deterministic_ingest.py` (`L129-L141`) returns `claims=[]`; `worker.py` (`L782`) passes only exact content-hash matches. | Retrieval lacks speaker attribution, planned-vs-completed status, 4-way dates, and near-duplicate comparisons. |
| Silent partial PDF loss & flattened DOCX structure | `services/wikime-ai/app/extraction/pdf.py` (`L100-L101`) skips blank/image-only pages silently. `app/extraction/docx.py` (`L210-L218`) flattens tables into `" | "` text and drops heading levels, links, strikethroughs, and list markers. `app/extraction/runner.py` (`L103`) caps subprocesses at `512 MiB RLIMIT_AS` / `30s`. | Partially scanned PDFs appear fully searchable; Docling requires an isolated ARM64 benchmark before adoption. |
| Upload security & hygiene gaps | Solid reusable checks exist (allowlist, UUID storage, traversal containment, magic-byte MIME detection, stream-read DOCX ZIP-bomb guard in `wikime-ai`). Gaps: unbounded pasted `text` at `POST /api/v1/ingest`, pre-validation `request.form()` spooling (`router.py:147`), central-directory-only DOCX size check in backend `storage.py:295-302`, sync disk I/O on event loop, `sanitize_filename[:200]` truncating extensions, `confirm`/`resolve` idempotency keys wedging `in_progress` on 409/error, and **on-disk file leak on expired drafts** (`ingest.py:1048-1102` marks `deleted_at` before returning drafts without `sources`, so `worker.py:1612-1648` never unlinks files or cancels jobs). | Security edge cases, stuck idempotency keys, and leaked temp uploads on disk. |
| `/upload` & 3-layer UX gaps | Bare `/upload` silently clears the composer in active chats (`ChatWorkspace.tsx:341-355`). `validateIngestFiles` (`commands.ts:74-149`) rejects an entire drop on one bad file. Four call sites duplicate upload logic; `useIngest` polls sequentially and only refreshes memories at final `INDEXED`. `IngestReviewCard` hides `extraction_error_message`, partial extraction, editable tags, personal-fact triage, and `claim_pairs`. `LibraryDrawer` is read-only (`submitMemoryCorrection` has zero callers). | Confusing multi-file and review UX with no visibility into partial extraction, uncertain personal facts, or corrections. |

---

## Core Three-Layer Knowledge Model & Policies

| Layer | Stored Information | Role |
| --- | --- | --- |
| **Original source** | Exact pasted text or file, origin/author, file identity, `exact_sha256`, `uploaded_at`, immutable revision chain, extraction completeness | Authoritative record of what was saved |
| **Source-linked units** | Sections, list items, tables, links, and candidate `fact`, `plan`, `preference`, `decision`, `task`, `event`, `reference`, or `quote` units tied to exact `[char_start, char_end)` / `line_start..line_end` / `page_number` spans | Searchable, attributed, temporally typed interpretation |
| **Retrieval aids** | Lexical FTS, embeddings, contextual prefixes, optional source-linked summaries, suggested editable tags, entity links | Regenerable search hints; **never** citable evidence by themselves |

### Non-Negotiable Behavioral Invariants

1. **Two-stage immediate searchability:** Validated, complete source text becomes **`source_searchable`** immediately after deterministic extraction, lossless section parsing, and PG/Qdrant parity verification (`0` LLM calls). Bounded AI runs asynchronously in **`organizing`**.
2. **Five canonical UX states:** `received` → `source_searchable` → `organizing` → `needs_review` (or `failed`). Only concrete human-judgment triggers enter `needs_review`: partial extraction, exact duplicate, near-duplicate/conflict, or uncertain inferred personal facts.
3. **Strict attribution & epistemic status:** Classify **sections and units**, not just whole files. Separate `subject_scope` (`self_personal | third_party | general_reference | unknown`), `attributed_speaker`, and `epistemic_status` (`planned | completed | suggested | quoted | active | struck_through | disputed | historical | unknown`). Third-party articles/quotes never become facts about the user. *"Places to Visit"* is `plan` / `planned`, never `completed`.
4. **Strict 4-way temporal separation (LongMemEval / Zep pattern):** Keep `uploaded_at`, `stated_source_date`, `event_at`/`due_at`, and `valid_from`/`valid_to` separate. Unknown dates stay **`NULL`** (relative phrases like *"next Friday"* stay in `raw_time_expression` with `date_precision='relative_unresolved'`). Answering *"When did I plan that trip?"* must disclose that no date was saved when none exists.
5. **Non-destructive versioning:** Exact duplicates deduplicate by hash (no duplicate vectors). Near-duplicates present side-by-side comparison; similarity alone **never** merges knowledge. Corrections create immutable revisions; older units remain `historical` or `disputed` (`valid_to` set) until resolved.
6. **Zero-downtime expand-and-contract rollback:** Additive migrations only (no destructive drops). Backfill from immutable originals into a separate Qdrant generation (`wikime_memories_kf_bge_m3_1024`), keeping prior image digests (`/opt/wikime/releases/previous.env`) and `wikime_memories_cf_bge_m3_1024` intact through rollback verification.

---

## Adopted Implementation Defaults (Production Cutover Still Gated)

- **D1 — Task ID & Schema Unification:** Unified under `V1_053` on branch `feat/v1-053-knowledge-first-rebuild` with additive migrations `0012_knowledge_sections_and_parity.sql` + `0013_ingestion_three_layer_model.sql` and single Qdrant generation `wikime_memories_kf_bge_m3_1024`.
- **D2 — Docling Deployment Topology on `alpha-home-01`:** Default `DOCLING_ENABLED=False` until ARM64 benchmark passes on target hardware; keep `pypdf` fast path for digital PDFs with honest per-page partial extraction.
- **D3 — Exact Duplicate Default UX:** Surface exact-hash duplicates explicitly as `needs_review` (`EXACT_DUPLICATE`: *View existing / Keep separate copy / Discard*) with zero duplicate vectors.
- **D4 — Backfill Enrichment Rollout:** Run deterministic Layer 1 + structural Layer 2 backfill first (`0` LLM cost, instant parity), followed by rate-limited Stage 2 bounded-AI enrichment gated by personal-fact review.

---

## Phase 0 — Freeze Ingestion Fixtures, Security Contract & ARM64 Docling Benchmark

Lock every ground-truth fixture and hardware measurement before modifying runtime code.

- [x] **0.1 Move plan to `ongoing/` and cut branch:** Moved both plans to `docs/plans/ongoing/` and branched `feat/v1-053-knowledge-first-rebuild` from `main` (production rollback digest capture remains gated on host access before canary).
- [x] **0.2 Freeze the 12 synthetic ingestion fixtures (`services/wikime-ai/tests/eval/ingestion_fixtures/`):** Created & validated 12 fixtures (`manifest.json` SHA-256 verified, 27 sources, 52 exact char/line spans, 49 units, zero personal data).
  1. `01_bare_text.json` (unstructured bare text)
  2. `02_heading_free_mixed_lists.json` (mixed unordered/ordered/nested/blank `6.`/struck-through lists without headings)
  3. `03_plans_vs_completed.json` (*"Places to Visit"* / *"Wishlisted in Bangalore"* as `planned` vs completed events)
  4. `04_third_party_articles_quotes.json` (author attribution, zero promotion to personal facts)
  5. `05_link_only_notes.json` (`is_link_only=True`, unseen external contents never invented)
  6. `06_explicit_and_ambiguous_dates.json` (explicit ISO, relative unresolved, and missing dates — testing *"When did I plan that trip?"*)
  7. `07_corrections_and_conflicts.json` (non-destructive revision chain, `historical`/`disputed`)
  8. `08_exact_and_near_duplicates.json` (exact hash dedup + near-duplicate comparison, never auto-merged)
  9. `09_multi_file_plus_pasted_batch.json` (1 pasted note + 3 distinct files + 1 invalid file in one submission)
  10. `10_code_and_tables.json` (Python/SQL code whitespace/line preservation + Markdown/DOCX tables)
  11. `11_pdfs_readable_scanned_partial.json` (digital, multi-column table, scanned image-only, and mixed 2-text + 2-scanned partial PDFs)
  12. `12_prompt_injection_in_source.json` (adversarial instructions embedded in uploaded text attempting to forge personal facts, invent dates, or auto-merge)
  Each fixture freezes expected `source_count`, `extraction_completeness`, exact `source_spans`, `unit_type`, `subject_scope`, `attributed_speaker`, `epistemic_status`, 4-way temporal fields, `review_required`, `index_parity`, and natural QA assertions.
- [x] **0.3 Benchmark Docling vs `pypdf` on ARM64 (`services/wikime-ai/scripts/benchmark_docling_arm64.py`):** Script built & ruff-checked; baseline `pypdf 7.4.2` measured on local `x86_64` host (`docling` not installed; `DOCLING_ENABLED=False` default per D2 recorded in `docs/history/ai-implementation/ingestion_docling_arm64_benchmark.md`).
- [x] **0.4 Freeze security & private `obs.md` validation contracts:** Confirmed reusable checks vs security fixes via Phase 0 audit; private `0600` gitignored `obs_natural_20_frozen.json` and `obs_negative_controls_v2_frozen.json` frozen against unchanged `obs.md` (`sha256: 11a9c3f965b3...`).

---

## Phase 1 — Three-Layer PostgreSQL Schema & Storage Contracts (`wikime-db`)

Establish authoritative, forward-only additive tables for multi-source batches, Layer 2 units, Layer 3 retrieval aids, and strict 4-count parity checks.

- [x] **1.1 Add additive migration `0013_ingestion_three_layer_model.sql`:** Added & replayed idempotently twice on PG16; `schemas/schema.sql` synchronized; `test_migrations.py` updated.
- [x] **1.2 Update `ingest.py` for independent batch sources & fix expired-draft file leak:** Added `create_batch_with_separate_sources`, `transition_source_state`, `update_draft_suggested_tags`, `update_source_completeness`, fixed `expire_stale_drafts` (returns `storage_keys` + cancels jobs), and fixed `retry_draft` expiry reset.
- [x] **1.3 Update `evidence.py`, `jobs.py`, and `vector_store.py`:** Added `sections_and_units.py` (`KnowledgeSectionsRepository`, `KnowledgeUnitsRepository`, 4-count `verify_build_parity_pg`), extended `jobs.py:enqueue_job` with v2 idempotency/build columns, added Qdrant payload indexes + `verify_build_vector_parity`. Full DB suite **172/172** passing.

---

## Phase 2 — Hardened Multi-Source Ingress & Security Gate (`wikime-backend`)

Keep pasted text and every uploaded file as independent sources within one batch; save originals first; close all audited security and idempotency gaps.

- [x] **2.1 Harden `services/wikime-backend/app/knowledge/storage.py`:** Enforced `MAX_SOURCE_CHARS` (`413 TEXT_TOO_LARGE`), full stream-read DOCX ZIP-bomb/ratio/entry/traversal/XXE guards, `%PDF-`/NUL/UTF-8 rejection, `asyncio.to_thread` off-loop disk I/O, extension-preserving `sanitize_filename`, and partial-batch validation helper.
- [x] **2.2 Update `POST /api/v1/ingest` for independent multi-source batches (`router.py`, `service.py`, `schemas.py`):** Added `Content-Length` + bounded `request.form()` limits, `MAX_SOURCE_CHARS` enforcement on JSON/multipart/service paths, opt-in partial batch mode, and `IngestBatchSubmitResponse` DTOs.
- [x] **2.3 Fix idempotency lockups & expose 5-state + unit review endpoints:** Fixed `confirm_draft`/`resolve_conflict` uncommitted reservation release + `IDEMPOTENCY_IN_PROGRESS`, extended `project_ingest_display` for 5 states, added `Deprecation: true` on `/assertions`, and added `/units`, `/units/{unit_id}/decision`, and `PATCH` `tags` (`test_v1_053_ingress_and_idempotency.py`: `8/8`, regressions `101/101`, `ruff` clean).

---

## Phase 3 — Structural Preservation Extractors & Partial-Extraction Reporting (`wikime-ai`)

Retain full document structure across all supported formats and honestly report partial/unreadable documents.

- [x] **3.1 Extend `ExtractionResult` completeness contract (`app/extraction/protocols.py`):** Added backward-compatible `extraction_completeness`, `extracted_page_count`, `unreadable_pages`, `image_only_pages`, `extraction_warnings`, `extractor_engine`, and `EXTRACTION_UNAVAILABLE`.
- [x] **3.2 Upgrade `PdfExtractor` (`app/extraction/pdf.py`) for per-page partial extraction:** Per-page tracking returns `extraction_completeness="partial"` on mixed PDFs with exact `unreadable_pages`/`image_only_pages`/`extraction_warnings` and preserves `EXTRACTION_SCANNED_PDF` on 100% scanned PDFs.
- [x] **3.3 Upgrade `DocxExtractor` (`app/extraction/docx.py`) for rich lossless structure:** Preserves Heading 1–6/`outlineLvl`, ordered/unordered nested lists, safe hyperlinks (blocks `javascript:`/`data:`/`vbscript:`), strikethrough runs, Markdown pipe tables, and full XXE/DTD/traversal/entry-cap hardening.
- [x] **3.4 Conditionally integrate Docling (`app/extraction/docling_pdf.py`):** Lazy-imported `DoclingPdfExtractor` gated on `DOCLING_ENABLED=False` default per D2.
- [x] **3.5 Verify lossless parsing across all structural edge cases (`app/extraction/lossless_parser.py`):** Verified via `test_v1_053_extractors.py` (`83` total extraction tests passed, `ruff` clean).

---

## Phase 4 — Decoupled Two-Stage Orchestrator, Bounded AI Enrichment & Parity Gate (`wikime-ai`)

Make validated sources immediately searchable (Stage 1), enrich meaning/attribution/dates safely in the background (Stage 2), and enforce non-destructive overlap/revision handling and strict parity.

- [x] **4.1 Build Stage 1 immediate indexer (`app/ingestion/source_stage1_indexer.py`):** Implemented zero-LLM single-source `Stage1SourceIndexer` (exact dedup zero vectors, partial-extraction honesty, parity-gated `source_searchable`) + `section_builder.py`; verified via `test_v1_053_ingestion_pipeline.py` (`30 passed`, `ruff` clean).
  - Extract and parse single source independently (never merging sibling sources).
  - Compute `exact_sha256`, `normalized_content_hash`, and `approx_fingerprint`.
  - Check exact duplicates (`EXACT_HASH_DUPLICATE` → `needs_review`, zero duplicate vectors).
  - Persist immutable `knowledge_source_revisions`, `knowledge_blocks`, `knowledge_sections`, and deterministic Layer 2 structural units (`list_item`, `table_row`, `reference`, preserving `struck_through` and blank slots).
  - Chunk per section with heading prefixes, embed, stage Qdrant points as `BUILDING`, pass strict PG+Qdrant+sample-search parity gate, promote `BUILDING -> INDEXED`, and activate atomically.
  - Mark complete sources `source_searchable` + enqueue `ENRICH_SOURCE_UNITS`; mark partial sources `needs_review` (`partial_extraction`) while keeping extracted pages searchable with explicit partial disclosure.
- [x] **4.2 Build Stage 2 bounded-AI enricher (`app/ingestion/bounded_enricher.py`) & code validator (`app/ingestion/span_and_policy_validator.py`):** Implemented XML-escaped `<untrusted_source_text>`, `<=2500` token splitting, `<=1` repair, exact span/attribution/4-way temporal/personal-fact gating, and `degraded_unknown` outage handling.
  - Enforce exact verbatim quote-to-span verification (reject ungrounded candidates; section remains searchable as `unknown`).
  - Enforce prompt-injection sanitization.
  - Enforce third-party/quotation attribution (`subject_scope != 'self_personal'`, preserve `attributed_speaker`).
  - Enforce **temporal hallucination guard**: reject any `stated_source_date`/`event_at`/`due_at`/`valid_from`/`valid_to` not present in verified span/header; keep relative expressions strictly in `raw_time_expression` with `date_precision='relative_unresolved'` and `event_at=NULL`.
  - Enforce **personal-fact publication gate**: uncertain or inferred `self_personal` candidates enter `publication_state='NEEDS_REVIEW'` (never auto-published).
- [x] **4.3 Build near-duplicate & non-destructive conflict detector (`app/ingestion/overlap_detector.py`):** Implemented exact/warning/near-duplicate detection (`auto_merge_allowed=False` always) and non-destructive `HISTORICAL` supersession plan builder.
- [x] **4.4 Add selective summaries & suggested editable tags (`app/ingestion/retrieval_aids.py`):** Implemented `should_generate_section_summary`, `normalize_suggested_tags` (max 5), `extract_deterministic_tags`, and `build_section_summary_record` enforcing `is_retrieval_aid=True`.
- [x] **4.5 Wire worker, cleanup leak fix & retriever integration:** Wired `INGEST_SOURCE_INDEX`, `ENRICH_SOURCE_UNITS`, and `BACKFILL_GENERATION` in `app/worker.py` (fixed `source_header_text` to first line only so sibling body text never leaks into header context) + expired-draft `storage_keys` unlink fix (`test_v1_053_worker_three_layer.py`: `6/6` passed, `test_worker.py`: `6/6` passed on real PG16 + Qdrant).

---

## Phase 5 — `/upload` Focused Capture, 5-State Batch Progress & Review UI (`wikime-web`)

Unify all upload entry points, fix active-chat `/upload`, surface all 5 states and partial-extraction honesty, and wire personal-fact triage, near-duplicate comparisons, editable tags, and memory corrections.

- [x] **5.1 Update `commands.ts`, `dtos.ts`, `ingestDisplay.ts`, `ingestStore.ts`, and `useIngest.ts`:** Added `validateIngestFilesPartial`, 5-state/batch/unit DTOs, `getSourceLifecycleDisplay` & `PARTIAL` badge, bounded concurrent polling with stale-poll guard, and immediate `['memories']`/`['search']` invalidation on `source_searchable`.
- [x] **5.2 Fix focused `/upload` capture view (`ChatWorkspace.tsx`, `ChatComposer.tsx`):** Bare `/upload` in active chats now opens the focused `UploadEntryHint` capture view instead of silently clearing the composer; Cancel returns to active messages. Verified in `chat-message-lifecycle.test.tsx`.
- [x] **5.3 Rebuild `IngestReviewCard.tsx` for 5 states, partial extraction, unit triage, near-duplicates & editable tags:** Added 5-state badge, persistent non-collapsible partial-extraction banner with exact unreadable pages, Uncertain Personal Facts triage (Confirm / Not about me / Edit / Reject), editable `suggested_tags` chips, and conflict comparison excerpts/`claim_pairs`.
- [x] **5.4 Upgrade `ConflictResolutionDrawer.tsx` & `LibraryDrawer.tsx`:** Added `target_scope`, side-by-side excerpts/filenames/dates/`claim_pairs` in `ConflictResolutionDrawer`, and inline Edit/Correction form wired to `submitMemoryCorrection` + lifecycle/partial badges in `LibraryDrawer` (`v1-053-ingestion-ui.test.tsx` + regressions: `42/42` passed, `format:check`/`lint`/`typecheck` clean).
- [x] **5.5 Add Vitest & real Chromium Playwright E2E coverage:** Built `e2e/ingestion-rebuild.spec.ts` (`6/6` passed in real Chromium) and switched all 3 upload entry points (`ai-chat-input.tsx`, `QuickCaptureBar.tsx`, `DataTransferView.tsx`) to `validateIngestFilesPartial`.

---

## Phase 6 — 12-Fixture Evaluation, Enrichment Ablation, Backfill, Canary & Cutover

Prove every invariant end-to-end, backfill existing notes into a clean index generation, canary on an isolated account, and keep rollback intact before retiring the old ingestion path.

- [x] **6.1 Run 12-fixture full-stack ingestion eval (`services/wikime-ai/scripts/run_ingestion_eval.py`):** Verified `12/12` fixtures passing both in-memory and on real PG16 + Qdrant (`manifest.json` SHA-256 verified, `100%` spans/parity, `0` invented dates, prompt-injection `event_at=2026-12-31` blocked after hardening `_INJECTION_MUTATION_RE`). *(Live-provider `obs.md` natural QA still pending authorized run.)*
- [x] **6.2 Run enrichment recall ablation on `obs.md` (25 existing + 20 natural questions):** Built `run_ablation_eval.py` and verified synthetic 4-way enrichment ablation (`chunks_only` `0.7143` -> `plus_section_summaries` `1.0`, `+0.2857` R@1/R@3/MRR lift). *(Live dense+rerank `obs.md` run still pending live provider keys.)*
- [x] **6.3 Build and run resumable backfill CLI (`services/wikime-ai/scripts/backfill_ingestion_generation.py`):** Built & verified on real PG16 + Qdrant (`test_v1_053_backfill_cli.py`: `6/6` passed — dry-run, same-collection safety refusal, 4-count PG/Qdrant parity, rollback preservation, checkpoint resume). *(Live production backfill on `alpha-home-01` remains gated on cutover authorization.)*
- [ ] **6.4 Run authorized production canary (`alpha-home-01` / `https://wikime.dev`):** Confirm Vault `--check-only` + fresh Neon backup + preserved `/opt/wikime/releases/previous.env`. Apply migration `0013`, complete backfill + parity check, deploy immutable `@sha256:` images, run isolated test-account canary (multi-file batch + `obs.md` + partial PDF + correction + natural QA in API and real Playwright Chromium), verify rollback readiness, then clean up canary data.
- [ ] **6.5 Retire old single-stream ingestion path & publish redacted report:** After canary + rollback verification pass, retire `deterministic_ingest.py` / legacy dual-write `memory_chunks` writes, synchronize architecture and service docs, publish redacted report under `docs/history/ai-implementation/v1_053_ingestion_rebuild_report.md`, and complete `git-commit` archival.

---

## Release Gates Summary

| Gate | Required Pass Bar | Current Status (2026-12-24) |
| --- | --- | --- |
| Full local monorepo suite | Zero failures across DB, Backend, AI, Web, E2E, Infra | **PASS:** DB `172/172`, Backend `263/263`, AI `750/750` (`2` xfails), Web Vitest `278/278`, Playwright Chromium `16/16`, `pnpm build` (`18/18`), Infra/Governance `42/42` |
| 12 frozen ingestion fixtures | **12/12** pass across preservation, identity, spans, attribution, type, status, 4-way time, review gating, parity, supersession, and isolation | **PASS:** `12/12` in-memory and on real PG16 + Qdrant (`run_ingestion_eval.py`) |
| Fabricated personal facts or dates | **0** invented personal facts, **0** invented dates (*"When did I plan that trip?"* explicitly discloses no date saved) | **PASS:** `0` invented dates, `relative_unresolved` keeps `event_at=NULL`, prompt-injection date mutation (`event_at=2026-12-31`) blocked |
| Attribution & partial-extraction honesty | **100%** third-party content attributed to source/author; **100%** partial/scanned PDFs flagged `partial` / `needs_review` with exact page numbers | **PASS** locally across extractors, worker, backend, and Chromium UI |
| Upload security & hygiene | Stream-read DOCX ZIP-bomb/XXE rejection, 200k text cap, partial batch acceptance, zero disk file leaks on expired/discarded drafts | **PASS** (`storage.py`, `docx.py`, `expire_stale_drafts`, `worker.py`, all 3 web upload entry points) |
| Retrieval recall & enrichment ablation | Measured lift on existing 25 + new 20 natural `obs.md` questions; every enabled enrichment justified by recall gain | Synthetic ablation: `0.7143 -> 1.0` (`+0.2857` R@1/R@3/MRR lift). **Pending:** live-provider `obs.md` run |
| Browser `/upload` & review E2E | Focused `/upload` works in idle and active chats; all 5 states, partial banner, personal-fact triage, near-duplicates, tags, and corrections verified in real Chromium | **PASS:** `6/6` real Chromium (`e2e/ingestion-rebuild.spec.ts`) |
| Backfill, canary & rollback | **100%** existing notes backfilled with PG/Qdrant parity; prior image digests & `wikime_memories_cf_bge_m3_1024` preserved intact | CLI verified (`6/6` on PG16 + Qdrant) & runbook at [`v1-053-cutover-and-rollback.md`](../../deployment/v1-053-cutover-and-rollback.md); **pending** authorized `alpha-home-01` execution (`6.4`) |

## Remaining Notes & External Follow-Ups

- **ARM64 Docling benchmark (`0.3`):** Local host is `x86_64` without `docling`; `DOCLING_ENABLED=False` remains the safe default until `benchmark_docling_arm64.py` runs on target ARM64 hardware (`alpha-home-01`).
- **Authorized production canary (`6.4`):** Execute additive migration `0013`, `backfill_ingestion_generation.py --dry-run` → `--stage1-only`, and isolated test-account canary strictly per [`docs/deployment/v1-053-cutover-and-rollback.md`](../../deployment/v1-053-cutover-and-rollback.md).
- **Post-soak legacy retirement (`6.5`):** Retire `deterministic_ingest.py` / legacy `memory_chunks` dual-writes and publish redacted `docs/history/ai-implementation/v1_053_ingestion_rebuild_report.md` only after canary + soak pass.
- **Minor follow-ups (non-blocking):** Upgrade deprecated Starlette `HTTP_413_REQUEST_ENTITY_TOO_LARGE` / `HTTP_422_UNPROCESSABLE_ENTITY` constants; set `asyncio_default_fixture_loop_scope = "function"` in AI/backend pytest configs; align `qdrant-client` vs test server version when bumping Docker image.
