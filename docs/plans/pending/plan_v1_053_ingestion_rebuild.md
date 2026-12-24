# V1_053 — WikiMe Ingestion Rebuild (Three-Layer Source-Preserving Pipeline)

**Status:** Pending (awaiting review and decision sign-off before execution).  
**Task ID:** `V1_053` (continues registered task in [`docs/PROGRESS.md`](../../PROGRESS.md); designed to interlock with [`plan_v1_053_knowledge_first_assistant_rebuild.md`](plan_v1_053_knowledge_first_assistant_rebuild.md) so schema migration and Qdrant backfill run once).  
**Target Replacement Branch:** `feat/v1-053-ingestion-rebuild` (or combined branch with the knowledge-first assistant rebuild, cut from `main` after Phase 0 baseline freeze).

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

## Decisions to Confirm Before Moving to `ongoing/`

- **D1 — Task ID & Schema Unification:** Confirm unifying migration `0013` + Qdrant generation (`wikime_memories_kf_bge_m3_1024`) with [`plan_v1_053_knowledge_first_assistant_rebuild.md`](plan_v1_053_knowledge_first_assistant_rebuild.md) so migration and backfill run once, under `V1_053` or a new task ID (e.g., `V1_055`).
- **D2 — Docling Deployment Topology on `alpha-home-01`:** If the Phase 0 ARM64 benchmark passes accuracy/latency gates, confirm isolating Docling in an optional dedicated OCR worker (`wikime-ocr-worker`) rather than bloating `wikime-ai` (`512 MiB` subprocess cap).
- **D3 — Exact Duplicate Default UX:** Confirm surfacing exact-hash duplicates explicitly as `needs_review` (`EXACT_DUPLICATE`: *View existing / Keep separate copy / Discard*) with zero duplicate vectors.
- **D4 — Backfill Enrichment Rollout:** Confirm running deterministic Layer 1 + structural Layer 2 backfill first (`0` LLM cost, instant parity), followed by a rate-limited Stage 2 bounded-AI enrichment pass gated by personal-fact review.

---

## Phase 0 — Freeze Ingestion Fixtures, Security Contract & ARM64 Docling Benchmark

Lock every ground-truth fixture and hardware measurement before modifying runtime code.

- [ ] **0.1 Move plan to `ongoing/` and cut branch:** After sign-off on `D1`–`D4`, move this plan to `docs/plans/ongoing/` and cut the implementation branch from `main` (preserving rollback image digests from `/opt/wikime/releases/current.env`).
- [ ] **0.2 Freeze the 12 synthetic ingestion fixtures (`services/wikime-ai/tests/eval/ingestion_fixtures/`):** Create ground-truth JSON fixtures covering:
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
- [ ] **0.3 Benchmark Docling vs `pypdf` on ARM64 (`services/wikime-ai/scripts/benchmark_docling_arm64.py`):** Measure cold-start time, sec/page, peak RSS, `VmPeak`, image footprint, table fidelity, and scanned-page recovery across digital, table, scanned, and mixed PDF fixtures on ARM64; record pass/fail adoption decision in `docs/history/ai-implementation/ingestion_docling_arm64_benchmark.md`.
- [ ] **0.4 Freeze security & private `obs.md` validation contracts:** Confirm reusable checks vs security fixes list and verify gitignored `0600` private `obs.md` natural QA fixtures (*"What had I wishlisted in Bangalore?"*, *"When did I plan that trip?"*).

---

## Phase 1 — Three-Layer PostgreSQL Schema & Storage Contracts (`wikime-db`)

Establish authoritative, forward-only additive tables for multi-source batches, Layer 2 units, Layer 3 retrieval aids, and strict 4-count parity checks.

- [ ] **1.1 Add additive migration `0013_ingestion_three_layer_model.sql`:** In `services/wikime-db/migrations/` (building on `0001`–`0012` cleanly):
  - Create `ingest_batches` (`workspace_id`, `user_id`, `conversation_id`, `source_count`, `rejected_files_json`).
  - Extend `ingest_drafts` (`batch_id`, `source_state`, `enrichment_status`, `needs_review_reasons`, `suggested_tags`).
  - Extend `upload_sources` (`extraction_completeness`, `extracted_page_count`, `unreadable_pages`, `extraction_warnings`, `extractor_engine`) and `knowledge_source_revisions` (`origin_type`, `attributed_author`, `stated_source_date`, `extraction_completeness`, `unreadable_pages`, `is_partial_source`).
  - Create `knowledge_units` (linked to `build_id`/`source_revision_id`/`section_id`, `extraction_origin`, `unit_type`, `subject`, `subject_scope`, `attributed_speaker`, `epistemic_status`, strictly separated `stated_source_date`/`event_at`/`due_at`/`valid_from`/`valid_to`/`date_precision`/`raw_time_expression`, `related_entities`, `source_spans`, `confidence`, `publication_state`, `review_reason`, `superseded_by_unit_id`, `qdrant_point_id`, `contextual_prefix`, `retrieval_text`, stored dual `tsv_simple` + `tsv_english` GIN indexes, composite tenant FKs).
  - Create `knowledge_section_summaries` (`is_retrieval_aid = TRUE` CHECK constraint — never citable proof).
  - Add `expected_unit_count` to `knowledge_index_builds` and extend `chk_knowledge_jobs_type` with `INGEST_SOURCE_INDEX`, `ENRICH_SOURCE_UNITS`, and `BACKFILL_GENERATION`.
  Verify replay idempotency across `0001`–`0013`.
- [ ] **1.2 Update `ingest.py` for independent batch sources & fix expired-draft file leak:** Add `create_batch_with_separate_sources(...)` and 5-state transition helpers (`received`, `source_searchable`, `organizing`, `needs_review`, `failed`). Fix `expire_stale_drafts` to return `storage_key`s BEFORE setting `deleted_at`, cancel queued/failed jobs for expired drafts, and extend `expires_at` on `retry_draft`.
- [ ] **1.3 Update `evidence.py`, `jobs.py`, and `vector_store.py`:** Add `insert_build_units`, `list_active_units_for_item`, `list_review_pending_units`, `decide_unit_review`, `mark_units_disputed_or_historical` (`valid_to` set, zero erasure), `search_active_units_fts` (filtering `AUTO_PUBLISHED`/`USER_CONFIRMED`), and `insert_section_summaries`. Upgrade `verify_build_parity_pg` to verify all 4 counts (`sections`, `chunks`, `units`, `identifiers`) + zero uncovered blocks/invalid spans. Expose `idempotency_key`/`build_id`/`source_revision_id`/`checkpoint_json` on `jobs.py:enqueue_job`. Extend Qdrant payload indexes & `verify_build_vector_parity` for `section_id`, `unit_id`, `subject_scope`, `publication_state`, and `vector_role` (`chunk`, `unit`, `summary_aid`). Verify `pytest services/wikime-db/tests` passes.

---

## Phase 2 — Hardened Multi-Source Ingress & Security Gate (`wikime-backend`)

Keep pasted text and every uploaded file as independent sources within one batch; save originals first; close all audited security and idempotency gaps.

- [ ] **2.1 Harden `services/wikime-backend/app/knowledge/storage.py`:**
  - Enforce `MAX_SOURCE_CHARS` (`200_000`) and byte cap on pasted text at ingress (`413 TEXT_TOO_LARGE`).
  - Port full stream-read DOCX ZIP-bomb guard (`20 MiB` `word/document.xml`, `50 MiB` total uncompressed, `100:1` ratio, `500` entry cap, `..` traversal check, XML `<!DOCTYPE`/`<!ENTITY` XXE check).
  - Reject `%PDF-` disguised as `.txt` and `0x7f` / NUL / invalid UTF-8 bytes; move sync disk I/O and ZIP checks off the event loop via `asyncio.to_thread`.
  - Fix `sanitize_filename` truncation to preserve file extensions.
  - Support per-file partial batch acceptance returning `accepted` + `rejected_files[]` with typed reason codes.
- [ ] **2.2 Update `POST /api/v1/ingest` for independent multi-source batches (`router.py`, `service.py`, `schemas.py`):** Add streaming Content-Length / body cap guard prior to `request.form()` spooling. Create `1` `ingest_batches` row + `N` separate `ingest_drafts` + `1` `upload_sources` per draft (originals persisted first), enqueuing one independent `INGEST_SOURCE_INDEX` job per source. Return backward-compatible `IngestBatchSubmitResponse` (`batch_id`, `items[]`, `rejected_files[]`).
- [ ] **2.3 Fix idempotency lockups & expose 5-state + unit review endpoints:** Move `get_or_reserve` inside PG transactions in `confirm_draft` and `resolve_conflict` so 409/exceptions never wedge keys in `in_progress` for 24h. Update `project_ingest_display(...)` to project `received`, `source_searchable`, `organizing`, `needs_review`, and `failed`. Add `GET /api/v1/ingest/{id}/units`, `POST /api/v1/ingest/{id}/units/{unit_id}/decision` (`confirm | reject | mark_not_personal | edit_correction`), and editable `tags` on `PATCH /api/v1/ingest/{id}`. Verify `pytest services/wikime-backend/tests` passes.

---

## Phase 3 — Structural Preservation Extractors & Partial-Extraction Reporting (`wikime-ai`)

Retain full document structure across all supported formats and honestly report partial/unreadable documents.

- [ ] **3.1 Extend `ExtractionResult` completeness contract (`app/extraction/protocols.py`):** Add `extraction_completeness` (`complete | partial | failed`), `extracted_page_count`, `unreadable_pages`, `image_only_pages`, `extraction_warnings`, and `extractor_engine`.
- [ ] **3.2 Upgrade `PdfExtractor` (`app/extraction/pdf.py`) for per-page partial extraction:** Replace silent empty-page skipping (`L100-L101`) with per-page outcome tracking so mixed digital+scanned PDFs return `extraction_completeness="partial"` with exact `unreadable_pages`/`image_only_pages` lists and accurate `page_number` offsets rather than silently losing pages or failing the entire file.
- [ ] **3.3 Upgrade `DocxExtractor` (`app/extraction/docx.py`) for rich lossless structure:** Preserve real Markdown heading levels (`Heading 1..6` / `outlineLvl`), ordered/unordered list markers (`w:numPr`), hyperlinks (`w:hyperlink` -> `[label](url)`), strikethrough runs (`w:strike` -> `~~text~~`), and intact Markdown pipe tables instead of flattened `" | "` text.
- [ ] **3.4 Conditionally integrate Docling (`app/extraction/docling_pdf.py`):** Keep `pypdf` as the fast path for digital PDFs. Add `DOCLING_ENABLED`-gated routing for scanned/partial/table-heavy PDFs **only** if Phase 0 ARM64 benchmark passed, isolating execution inside the approved memory/container envelope (`D2`).
- [ ] **3.5 Verify lossless parsing across all structural edge cases (`app/extraction/lossless_parser.py`):** Confirm bare text, heading-free mixed lists, nested lists, tables, code blocks, links, strikethroughs, blank slots (`6.`), and propagated PDF `page_number` preserve exact `[start, end)` Unicode offsets. Verify extractor unit tests pass.

---

## Phase 4 — Decoupled Two-Stage Orchestrator, Bounded AI Enrichment & Parity Gate (`wikime-ai`)

Make validated sources immediately searchable (Stage 1), enrich meaning/attribution/dates safely in the background (Stage 2), and enforce non-destructive overlap/revision handling and strict parity.

- [ ] **4.1 Build Stage 1 immediate indexer (`app/ingestion/source_stage1_indexer.py`):** Handle `INGEST_SOURCE_INDEX` per individual source (`0` LLM calls):
  - Extract and parse single source independently (never merging sibling sources).
  - Compute `exact_sha256`, `normalized_content_hash`, and `approx_fingerprint`.
  - Check exact duplicates (`EXACT_HASH_DUPLICATE` → `needs_review`, zero duplicate vectors).
  - Persist immutable `knowledge_source_revisions`, `knowledge_blocks`, `knowledge_sections`, and deterministic Layer 2 structural units (`list_item`, `table_row`, `reference`, preserving `struck_through` and blank slots).
  - Chunk per section with heading prefixes, embed, stage Qdrant points as `BUILDING`, pass strict PG+Qdrant+sample-search parity gate, promote `BUILDING -> INDEXED`, and activate atomically.
  - Mark complete sources `source_searchable` + enqueue `ENRICH_SOURCE_UNITS`; mark partial sources `needs_review` (`partial_extraction`) while keeping extracted pages searchable with explicit partial disclosure.
- [ ] **4.2 Build Stage 2 bounded-AI enricher (`app/ingestion/bounded_enricher.py`) & code validator (`app/ingestion/span_and_policy_validator.py`):** Handle `ENRICH_SOURCE_UNITS` per section (`<= 2,500` tokens/call, XML-escaped `<untrusted_source_text>`, `temperature=0.0`, `<= 1` schema repair) while Stage 1 stays searchable:
  - Enforce exact verbatim quote-to-span verification (reject ungrounded candidates; section remains searchable as `unknown`).
  - Enforce prompt-injection sanitization.
  - Enforce third-party/quotation attribution (`subject_scope != 'self_personal'`, preserve `attributed_speaker`).
  - Enforce **temporal hallucination guard**: reject any `stated_source_date`/`event_at`/`due_at`/`valid_from`/`valid_to` not present in verified span/header; keep relative expressions strictly in `raw_time_expression` with `date_precision='relative_unresolved'` and `event_at=NULL`.
  - Enforce **personal-fact publication gate**: uncertain or inferred `self_personal` candidates enter `publication_state='NEEDS_REVIEW'` (never auto-published).
- [ ] **4.3 Build near-duplicate & non-destructive conflict detector (`app/ingestion/overlap_detector.py`):** Probe active chunks/units via dense embedding similarity (`0.80..0.99`) and `approx_fingerprint` overlap; create reviewable `NEAR_DUPLICATE` or `CONTRADICTION` items without ever auto-merging. On user correction / `REPLACE_EXISTING`, create immutable revision and mark older units `historical` (`valid_to=now`, `superseded_by_unit_id=...`) with zero erasure.
- [ ] **4.4 Add selective summaries & suggested editable tags (`app/ingestion/retrieval_aids.py`):** Generate source-linked summaries (`is_retrieval_aid=TRUE`, never citable as proof) only for long (`> 1,500` tokens) or mixed (`>= 4` sections) documents, plus `<= 5` normalized `suggested_tags` for browsing (never required for retrieval).
- [ ] **4.5 Wire worker, cleanup leak fix & retriever integration:** Dispatch `INGEST_SOURCE_INDEX`, `ENRICH_SOURCE_UNITS`, and `BACKFILL_GENERATION` in `app/worker.py`; fix `_handle_cleanup_expired_drafts` to unlink returned `storage_key`s. Extend `source_retriever.py` to query both `knowledge_chunks` and `AUTO_PUBLISHED`/`USER_CONFIRMED` `knowledge_units` (preserving attribution, status, 4-way dates, and `is_partial_source` flags) with parent-section expansion. On LLM outage during Stage 2, keep source `source_searchable` (`enrichment_status='degraded_unknown'`, retryable). Verify `pytest services/wikime-ai/tests` passes.

---

## Phase 5 — `/upload` Focused Capture, 5-State Batch Progress & Review UI (`wikime-web`)

Unify all upload entry points, fix active-chat `/upload`, surface all 5 states and partial-extraction honesty, and wire personal-fact triage, near-duplicate comparisons, editable tags, and memory corrections.

- [ ] **5.1 Update `commands.ts`, `dtos.ts`, `ingestDisplay.ts`, `ingestStore.ts`, and `useIngest.ts`:**
  - Change `validateIngestFiles` to return `{ accepted, rejected: { file, reason }[] }` instead of all-or-nothing rejection.
  - Add `IngestBatchSubmitResponseDTO`, 5-state `SourceLifecycleState`, `KnowledgeUnitDTO`, and `PARTIAL` source formatting (`"Partially extracted"`).
  - Unify `ChatComposer`, `QuickCaptureBar`, `ChatMessage` save proposal, and `DataTransferView` onto `useIngest.submitBatch(...)`.
  - Support batch-grouped independent source records (`batch_id`), concurrent/batch polling (replacing sequential per-ID polling), out-of-order stale-poll guards, and **immediate `['memories']`/`['search']` invalidation on `source_searchable`**.
- [ ] **5.2 Fix focused `/upload` capture view (`ChatWorkspace.tsx`, `ChatComposer.tsx`):** Fix active-chat bug so bare `/upload` always opens the focused capture view showing separate cards for pasted text and each attached file; `/upload <text>` saves directly as a pasted-text source; clear `uploadEntryActive` cleanly on submit/cancel.
- [ ] **5.3 Rebuild `IngestReviewCard.tsx` for 5 states, partial extraction, unit triage, near-duplicates & editable tags:**
  - Render per-source state badges (`Received`, `Source searchable`, `Organizing`, `Needs review`, `Failed`).
  - Surface persistent partial-extraction banners with exact unreadable page numbers and `extraction_error_message` (never auto-collapse errors).
  - Render **Uncertain Personal Facts** review list (exact span, speaker, status, dates) with actions: *Confirm*, *Not about me / Third-party*, *Edit as correction*, *Reject*.
  - Render side-by-side **Near-Duplicate & Conflict Comparisons** (excerpts, dates, filenames, `claim_pairs`).
  - Add editable `suggested_tags` chip editor wired to tag/patch endpoints.
- [ ] **5.4 Upgrade `ConflictResolutionDrawer.tsx` & `LibraryDrawer.tsx`:** Enable unit/assertion-level conflict resolution (`target_scope`), side-by-side diff highlighting, and merged-draft navigation. In `LibraryDrawer`, add inline editing for title/summary/tags, wire the currently unused `submitMemoryCorrection` button (`POST /api/v1/memories/{id}/corrections`), and show `source_searchable` / `organizing` / `needs_review` / partial badges plus historical/disputed unit timelines.
- [ ] **5.5 Add Vitest & real Chromium Playwright E2E coverage:** Verify focused `/upload` in idle and active chat, `/upload <text>`, mixed valid+invalid multi-file drop, 5-state progression, partial-extraction PDF banner, personal-fact triage, near-duplicate comparison, editable tags, and memory corrections. Pass `format:check`, `lint`, `typecheck`, `test`, `build`, and `test:e2e`.

---

## Phase 6 — 12-Fixture Evaluation, Enrichment Ablation, Backfill, Canary & Cutover

Prove every invariant end-to-end, backfill existing notes into a clean index generation, canary on an isolated account, and keep rollback intact before retiring the old ingestion path.

- [ ] **6.1 Run 12-fixture full-stack ingestion eval (`services/wikime-ai/scripts/run_ingestion_eval.py`):** Run all 12 frozen fixtures + private `obs.md` (local `0600`, gitignored) through backend + AI + worker + PG + Qdrant + live providers verifying: source preservation, independent file identity, exact spans (`100%`), attribution (`0` promoted third-party claims), epistemic status (`planned` vs `completed`), 4-way temporal accuracy (`0` invented dates; *"When did I plan that trip?"* discloses no date saved), review gating, index parity (`100%`), non-destructive supersession, and cross-user isolation (`0` leaks).
- [ ] **6.2 Run enrichment recall ablation on `obs.md` (25 existing + 20 natural questions):** Compare retrieval recall across (a) chunks-only baseline, (b) + contextual heading prefixes, (c) + source-linked units, and (d) + selective summaries — keeping only enrichments with measured recall lift (especially on *"What had I wishlisted in Bangalore?"* and *"When did I plan that trip?"*).
- [ ] **6.3 Build and run resumable backfill CLI (`services/wikime-ai/scripts/backfill_ingestion_generation.py`):** Backfill existing `INDEXED` notes from immutable original sources into `wikime_memories_kf_bge_m3_1024` (Layer 1 + structural Layer 2 first, then rate-limited Stage 2 enrichment per `D4`) with 100% per-item parity verification, leaving `wikime_memories_cf_bge_m3_1024` intact for rollback.
- [ ] **6.4 Run authorized production canary (`alpha-home-01` / `https://wikime.dev`):** Confirm Vault `--check-only` + fresh Neon backup + preserved `/opt/wikime/releases/previous.env`. Apply migration `0013`, complete backfill + parity check, deploy immutable `@sha256:` images, run isolated test-account canary (multi-file batch + `obs.md` + partial PDF + correction + natural QA in API and real Playwright Chromium), verify rollback readiness, then clean up canary data.
- [ ] **6.5 Retire old single-stream ingestion path & publish redacted report:** After canary + rollback verification pass, retire `deterministic_ingest.py` / legacy dual-write `memory_chunks` writes, synchronize architecture and service docs, publish redacted report under `docs/history/ai-implementation/v1_053_ingestion_rebuild_report.md`, and complete `git-commit` archival.

---

## Release Gates Summary

| Gate | Required Pass Bar |
| --- | --- |
| 12 frozen ingestion fixtures | **12/12** pass across preservation, identity, spans, attribution, type, status, 4-way time, review gating, parity, supersession, and isolation |
| Fabricated personal facts or dates | **0** invented personal facts, **0** invented dates (*"When did I plan that trip?"* explicitly discloses no date saved) |
| Attribution & partial-extraction honesty | **100%** third-party content attributed to source/author; **100%** partial/scanned PDFs flagged `partial` / `needs_review` with exact page numbers |
| Upload security & hygiene | Stream-read DOCX ZIP-bomb/XXE rejection, 200k text cap, partial batch acceptance, zero disk file leaks on expired/discarded drafts |
| Retrieval recall & enrichment ablation | Measured lift on existing 25 + new 20 natural `obs.md` questions; every enabled enrichment justified by recall gain |
| Browser `/upload` & review E2E | Focused `/upload` works in idle and active chats; all 5 states, partial banner, personal-fact triage, near-duplicates, tags, and corrections verified in real Chromium |
| Backfill, canary & rollback | **100%** existing notes backfilled with PG/Qdrant parity; prior image digests & `wikime_memories_cf_bge_m3_1024` preserved intact |
