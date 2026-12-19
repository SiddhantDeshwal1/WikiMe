# Plan: `V1_044` — Sequential Implementation of WikiMe's Text Knowledge Layer (`docs/plans/ongoing/AI_PLAN.md`)

**Task ID:** `V1_044`
**Branch:** `main` (local commits per phase; push only after explicit user approval)
**Canonical Execution Checklist:** [`docs/plans/ongoing/AI_PLAN.md`](AI_PLAN.md)
**Evidence Directory:** [`docs/history/ai-implementation/`](../../history/ai-implementation)

## Governance & Phase Loop

1. Execute [`docs/plans/ongoing/AI_PLAN.md`](AI_PLAN.md) phases and checkboxes sequentially (`P00` → `P12`), one task at a time.
2. Do not mark a checkbox until implemented, verified, and recorded in `docs/history/ai-implementation/`.
3. After completing each phase:
   - Mark completed items in `docs/plans/ongoing/AI_PLAN.md`, `plan_v1_044_text_knowledge_layer.md`, `docs/PROGRESS.md`, and `SPRINT.md`.
   - Update affected docs if needed.
   - Commit locally on `main` (never push without explicit user approval).
   - Ask the user for next steps before starting the next phase.

## Phase 0 — Establish an executable baseline

- [x] **P00.S1.T1:** Verify branch `main`, worktree state, current commit, applicable instructions, and approved documents. Record local/remote branch heads and dirty paths.
- [x] **P00.S1.T2:** Trace public ingest -> durable job -> actual worker -> model adapter -> repositories, and chat -> internal RAG -> backend persistence. Record function/module ownership and actual worker command.
- [x] **P00.S1.T3:** Inventory migrations, SQL constraints, Qdrant collections, feature flags, Python/pnpm versions, and existing test commands; verify schema/checksums in a disposable database.
- [x] **P00.S1.T4:** Identify isolated test PostgreSQL/Qdrant and explicitly configured provider credentials through existing secret governance (no production pointers; no secrets in logs/docs).
- [x] **P00.S1.GATE:** Record Stage 0.1 inventory evidence and pass existing relevant baseline suites.
- [x] **P00.S2.T1:** Build consented/synthetic corpus (personal notes, technical identifiers, lists, code, tables, temporal revisions, contradictory sources, Devanagari Hindi, accented Latin, Romanized Hinglish, emoji, mixed scripts).
- [x] **P00.S2.T2:** Create 300 human-reviewed questions (80 direct, 50 paraphrase/language, 50 cross-note, 40 temporal/conflict, 40 unsupported/partial, 40 ambiguity/adversarial/exact identifiers) with required spans, acceptable claims, missing facts, and forbidden claims.
- [x] **P00.S2.T3:** Split by source-document family into 150 development and 150 held-out questions; freeze split/label checksums.
- [x] **P00.S2.T4:** Implement explicit opt-in live-provider benchmark command separate from ordinary mocked tests.
- [x] **P00.S2.T5:** Run actual baseline on development set, preserve reports, and add minimal reproductions (Unicode reconstruction, hash disagreement, summary hit -> chunk 0, citation fallback).
- [x] **P00.S2.GATE:** Record Stage 0.2 baseline reports and defect reproductions.

## Phase 1 — Shared contracts and provider capabilities

- [x] **P01.S1.T1:** Shared schema definitions (`EvidenceRef`, `Assertion`, `AssertionVerification`, `AssertionRelationship`, `QueryPlan`, `EvidenceAssessment`, `AnswerDraft`, `AnswerVerification`) separating provider outputs from persistence DTOs.
- [x] **P01.S1.T2:** Deterministic Unicode code-point half-open `[start, end)` evidence span resolver rejecting invalid, ambiguous, negative, and out-of-range spans.
- [x] **P01.S1.T3:** Immutable `ProcessingManifest` with version metadata and deterministic `manifest_fingerprint`.
- [x] **P01.S1.T4:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` default, server-controlled workspace allowlist, and validated retrieval/repair budgets with zero user request overrides.
- [x] **P01.S1.GATE:** Stage 1.1 typed contracts and configuration suites pass.
- [x] **P01.S2.T1:** `QUERY_MODEL` and `VERIFY_MODEL` configuration inheriting `ANSWER_MODEL`, preserving single HTTP client and provider Protocols.
- [x] **P01.S2.T2:** Live 7-role English/Hinglish readiness probe recording embedding dimensions, `passage`/`query`, reranker `logit` format, structured output, and payload budgets.
- [x] **P01.S2.T3:** Pinned `tiktoken==0.14.0` (`cl100k_base` SHA-256 verified in `Dockerfile`) and `PinnedLosslessTokenizer` / `LosslessCodePointSplitter`.
- [x] **P01.S2.T4:** Centralized bounded JSON parsing (+1 repair), truncation/NaN/dimension guards, and logit-vs-probability reranker normalization.
- [x] **P01.S2.GATE:** Stage 1.2 readiness artifacts and full service suites pass.

## Phase 2 — Authoritative source and evidence storage

- [x] **P02.S1.T1:** Added `knowledge_source_revisions` and `memory_version_sources` in migration `0007`.
- [x] **P02.S1.T2:** Added `knowledge_blocks`, `knowledge_assertions`, and `assertion_evidence` with composite tenant FKs.
- [x] **P02.S1.T3:** Added `assertion_relationships` and `memory_version_assertions` preserving per-assertion decisions.
- [x] **P02.S1.T4:** Added `knowledge_index_builds` and `knowledge_chunks` with `(build_id, source_revision_id, chunk_index)` uniqueness.
- [x] **P02.S1.T5:** Added `knowledge_chunk_identifiers`, GIN lexical indexes, `items.active_knowledge_build_id`, revision/checkpoint/idempotency columns, and synced `schemas/schema.sql`.
- [x] **P02.S1.GATE:** Disposable PG 18 migration tests (`17 passed`) and schema docs (`SCHEMAS_AND_DDL.md`, `wikime-db/README.md`) pass.
- [x] **P02.S2.T1:** Implemented tenant/deletion-scoped `KnowledgeEvidenceRepository` with immutable source revision guards.
- [x] **P02.S2.T2:** Extended `IngestRepository` with revision-aware capture/analysis transactions rejecting stale revisions.
- [x] **P02.S2.T3:** Implemented `PENDING -> BUILDING -> VALIDATED -> ACTIVE` / `FAILED` build lifecycle and safe `rollback_to_build`.
- [x] **P02.S2.T4:** Added `compute_exact_source_sha256` and separate `compute_approx_fingerprint` in `wikime_db.hashing` and reused across backend and AI.
- [x] **P02.S2.GATE:** Full `wikime-db` (`107 passed` + `ruff`), `wikime-backend` (`111 passed`), and `wikime-ai` (`178 passed, 4 xfailed`) pass.

## Phase 3 — Lossless parsing, chunking, and context

- [x] **P03.S1.T1:** Replaced `_OFFLINE_TOKEN_RE` / `.strip()` splitting in `services/wikime-ai/app/chunking/chunker.py` with `LosslessCodePointSplitter` / `PinnedLosslessTokenizer` and exact `[start, end)` original-source slicing; fixed `test_repro_unicode_reconstruction_loss`.
- [x] **P03.S1.T2:** Added `services/wikime-ai/app/extraction/lossless_parser.py` (`parse_lossless_blocks`, `LosslessBlock`, `LosslessParsedDocument`) preserving unmodified exact Unicode offsets (`source_text[start:end] == block.text`) for `heading`, `paragraph`, `list`, `code`, `table`, and `plain`.
- [x] **P03.S1.T3:** Tracked `heading_path` and per-location `parent_block_id` / `block_id` via an explicit heading stack without global string matching.
- [x] **P03.S1.GATE:** `test_lossless_parser.py`, `test_chunking.py`, `test_extraction.py`, and `test_baseline_defect_reproductions.py` pass (`24 passed, 3 xfailed`).
- [x] **P03.S2.T1:** Added `services/wikime-ai/app/chunking/v2_chunker.py` (`V2BoundedChunker`) keeping notes `<= 600` tokens whole and packing/losslessly splitting larger documents toward `400` target / `600` hard-max including separator tokens.
- [x] **P03.S2.T2:** Added `<= 50`-token section-scoped source-boundary overlap (`is_overlap` span tagging) plus separate `table_headers` / `code_languages` metadata without mutating `exact_text`.
- [x] **P03.S2.T3:** Added `services/wikime-ai/app/chunking/contextualizer.py` (`ChunkContextualizer`, `CHUNK_CONTEXTUALIZER_PROMPT_VERSION = "chunk_contextualizer_v1"`) with deterministic prefixes and span-verified (`resolve_evidence_span`) optional `STRUCTURE_MODEL` enrichment + safe fallback.
- [x] **P03.S2.T4:** Implemented `ManifestChunkArtifact` with separate `exact_text`, `deterministic_prefix`, `contextual_prefix`, `retrieval_text`, exact/retrieval token counts, `source_spans`, and deterministic UUIDv5 IDs keyed by `ProcessingManifest.manifest_fingerprint`.
- [x] **P03.S2.GATE:** Full `wikime-ai` (`213 passed, 3 xfailed`), `wikime-db` (`107 passed`), `wikime-backend` (`111 passed`), and `ruff check` (`All checks passed!`) pass cleanly.

## Phase 4 — Assertion extraction and verification

- [x] **P04.S1.T1:** Installed versioned Shared/Structurer/Section-Structurer/Assertion-Verifier/Faithful-Summary prompts (`app/extraction/v2_prompts.py`), `<untrusted_source_data>` escaping, and real token budget counters.
- [x] **P04.S1.T2:** Implemented `V2KnowledgeStructurer` and `plan_section_batches` (`app/extraction/v2_structurer.py`) executing single-source and section-batched extraction with per-section evidence persistence prior to summary aggregation.
- [x] **P04.S1.T3:** Built exact block-ref and quotation resolver (`app/extraction/v2_span_resolver.py`) rejecting missing, non-verbatim, mismatched, or ambiguous same-block quotes without guessing.
- [x] **P04.S1.GATE:** Stage 4.1 extraction & span resolution suites (`37 passed`) pass cleanly.
- [x] **P04.S2.T1:** Added deterministic support validator (`app/extraction/deterministic_support.py`) checking spans, case-sensitive identifiers, typed numbers/units/dates, polarity/negation, attribution, conditions, and proposal/question coercion (`53 passed`).
- [x] **P04.S2.T2:** Implemented `V2AssertionVerifier` (`app/extraction/assertion_verifier.py`) combining deterministic veto, `VERIFY_MODEL` classification, 1-shot re-verified correction gating, and strict `is_retrieval_aid`/`review_warning` separation (`15 passed`).
- [x] **P04.S2.T3:** Implemented `V2FaithfulSummarySynthesizer` (`app/extraction/v2_summary.py`) synthesizing summaries strictly from verified supported assertions and auditing presentation edits for novel unverified claims (`8 passed`).
- [x] **P04.S2.T4:** Implemented `InMemoryExtractionCheckpointStore` and `PostgresJobCheckpointStore` (`app/extraction/v2_checkpoints.py`) keyed strictly by `(source_revision_id, manifest_fingerprint)` with bounded failure history (`5 passed`).
- [x] **P04.S2.GATE:** Full `wikime-ai` (`314 passed, 3 xfailed`), `wikime-db` (`107 passed`), `wikime-backend` (`111 passed`), and `ruff check` (`All checks passed!`) pass cleanly.

## Phase 5 — Review, corrections, and conflict resolution

- [x] **P05.S1.T1:** Extended `IngestDraftDTO` additively (`source_revision_id`, `analysis_revision`, `analysis_status`, `assertion_previews`, `total_assertions_count`, `extraction_warnings`, `expires_at`) and added paginated `GET /api/v1/ingest/{ingest_id}/assertions`.
- [x] **P05.S1.T2:** Added `POST /api/v1/ingest/{ingest_id}/corrections` creating immutable `user_correction` revisions without overwriting original text, enforcing revision concurrency, tenant/lineage checks on `supersedes_assertion_ids`, `Idempotency-Key` replay, and `409 ANALYSIS_STALE` confirmation block.
- [x] **P05.S1.T3:** Added `POST /api/v1/memories/{item_id}/corrections` opening linked `QUEUED` review drafts with `expected_version_id` concurrency protection (`409 MEMORY_VERSION_CONFLICT`) while keeping existing published content active until confirmation.
- [x] **P05.S1.T4:** Kept `title`/`summary` edits as presentation edits and rejected arbitrary `claims[]` mutations on v2 drafts (`422 FACTUAL_CLAIMS_READ_ONLY`) while maintaining baseline v1 compatibility.
- [x] **P05.S1.GATE:** Passed PG 18 correction API, concurrency, idempotency, and provenance suites (`test_v2_corrections_api.py`).
- [x] **P05.S2.T1:** Implemented owner/workspace/active-version-scoped multi-route candidate retrieval (`AssertionConflictRepository`: exact SHA-256 hashes, chunk/assertion identifiers, PG FTS lexical matches over assertions & active chunks, active item assertions) plus `VectorIndex` dense search without a global `>= 0.90` gate.
- [x] **P05.S2.T2:** Added bounded batching (`V2AssertionConflictEvaluator`), candidate-cap & batch checkpointing, and mandatory `INCOMPLETE_CONFLICT_ANALYSIS` blocking warnings whenever truncation/errors occur.
- [x] **P05.S2.T3:** Implemented `ASSERTION_COMPARATOR_PROMPT_VERSION = "assertion_comparator_v1"` classifying `DUPLICATE`/`COMPLEMENTARY`/`CONTRADICTORY`/`TEMPORAL_CHANGE`/`UNRELATED`/`UNCERTAIN` conservatively with verified bidirectional evidence.
- [x] **P05.S2.T4:** Persisted typed `assertion_relationships` and mandatory `conflicts`, labeling similarity strictly as semantic similarity (never percent truth or duplicate).
- [x] **P05.S2.GATE:** Passed Stage 5.2 DB & AI conflict comparator suites (`test_assertion_conflicts_repo.py`, `test_v2_conflict_comparator.py`).
- [x] **P05.S3.T1:** Extended `ConflictResolveRequest`/`ConfirmResolutionItem` additively with `target_scope` (`"memory"` default or `"assertion"`), target/incoming assertion IDs, `relationship_id`, and `expected_version_id`; verified single-assertion supersession preserves sibling assertions.
- [x] **P05.S3.T2:** Implemented assertion-scoped `KEEP_BOTH`/`REPLACE_EXISTING`/`DISCARD_NEW` and installed Section 6 `V2MergeComposer` (`merge_composer_v1`) citing both source sets, applying only explicit user decisions, preserving disagreement attribution, and never favoring newer upload times.
- [x] **P05.S3.T3:** Updated `IngestReviewCard` (plus `dtos.ts`, `apiClient.ts`, `useIngest.ts`, `constants.ts`) with keyboard-accessible assertion/source excerpt expansion & pagination, factual correction controls retaining typed input on errors/409s, uncertainty/stale warnings, and clear 7-day expiry notices.
- [x] **P05.S3.T4:** Ensured corrections, merges, and presentation edits return `AWAITING_REVIEW`, supersede stale pending decisions, and block publication until re-analyzed/re-approved.
- [x] **P05.S3.GATE:** Full `wikime-db` (`117 passed`), `wikime-backend` (`121 passed`), `wikime-ai` (`330 passed, 3 xfailed`), `wikime-web` (`27 files / 204 tests passed`, `tsc`, `eslint`), and `ruff` pass cleanly.

## Phase 6 — Crash-safe publication and derived indexing

- [x] **P06.S1.T1:** Implemented idempotent `PENDING` build creation (`V2BuildArtifactBuilder.get_or_create_build`) and deterministic UUIDv5 `make_v2_build_point_id(build_id, role, source_revision_id, chunk_identity)` in `wikime_db.vector_store` and `app/publication/v2_builder.py`.
- [x] **P06.S1.T2:** Embedded verified contextual `retrieval_text` and summary routing text separately with `input_type="passage"` (`<= 32` batch size), blocking cardinality mismatches, wrong dimensions, `bool`, and `NaN`/`Inf` values before any DB or Qdrant write.
- [x] **P06.S1.T3:** Staged PG `knowledge_chunks`/`knowledge_chunk_identifiers` and Qdrant points under `status="BUILDING"` with `build_id` & `source_revision_id` payloads so inactive build points never leak into default `status="INDEXED"` retrieval.
- [x] **P06.S1.T4:** Implemented PostgreSQL chunk/identifier count, Qdrant `count_build_points`, `retrieve_points_by_ids` metadata checks, and sample build-scoped retrieval before transitioning `BUILDING -> VALIDATED`.
- [x] **P06.S1.GATE:** Disposable Qdrant + PG 18 integration tests pass (`test_vector_store_builds.py`, `test_v2_build_pipeline.py`).
- [x] **P06.S2.T1:** Added `get_workspace_knowledge_revision` and kept all model/embedding/recheck work strictly outside DB publication locks while recording examined revisions.
- [x] **P06.S2.T2:** Added short advisory-locked `atomic_activate_version_and_build` (`KnowledgeEvidenceRepository`) checking `knowledge_revision`, `review_revision`, `source_revision_id`, `prior_version_id`, and `prior_build_id`; drift stops activation and queues bounded 3-attempt recheck (`V2PublicationCoordinator`).
- [x] **P06.S2.T3:** Atomically published `item_versions`, `items.active_knowledge_build_id`, `memory_version_assertions`, `workspaces.knowledge_revision`, and demoted prior compatible `ACTIVE` builds to `VALIDATED` for rollback.
- [x] **P06.S2.T4:** Implemented post-commit Qdrant status promotion (`INDEXED`), superseded vector cleanup, and `reconcile_orphaned_and_superseded` with 3-attempt `REBUILD_VECTORS` fallback.
- [x] **P06.S2.GATE:** Passed fault-injection suite (`test_v2_publication_fault_injection.py`) covering pre-upsert, partial-upsert, post-validation, pre-activation, post-activation, and cleanup failure, plus PG 18 `test_v2_atomic_activation.py`.
- [x] **P06.S3.T1:** Added `DELETE /api/v1/sources/{source_revision_id}` (`409 SOURCE_DELETE_CONFIRMATION_REQUIRED` when unconfirmed; revokes source/assertions/builds, bumps `knowledge_revision`, and purges/queues Qdrant cleanup when confirmed).
- [x] **P06.S3.T2:** Added `revoke_memory_and_prune_unreferenced_sources` preserving shared `knowledge_source_revisions` referenced by remaining merged memories while pruning unreferenced ones; explicit source deletion revokes everywhere.
- [x] **P06.S3.T3:** Added dynamic authorization/deletion citation redaction on `get_conversation` and SSE replay (`source_unavailable=True`, stripping previews while keeping saved answer text) plus strict deleted-source checks in memory/download/draft access.
- [x] **P06.S3.GATE:** Full `wikime-db` (`129 passed`), `wikime-backend` (`126 passed`), and `wikime-ai` (`358 passed, 3 xfailed`) suites pass on PG 18 + disposable Qdrant.

## Phase 7 — Query understanding and clarification

- [x] **P07.S1.T1:** Implemented `QueryPlanner` (`services/wikime-ai/app/rag/query_planner.py`) with `QUERY_PLANNER_PROMPT_VERSION = "query_planner_v1"` and `cfg.resolved_query_model` (`QUERY_MODEL`), preserving `original_query`, `standalone_query`, `exact_terms`, `intent`, optional `time_scope` (default `"current"`, explicit historical allowing retained superseded assertions, never deleted sources), and at most 3 `subquestions`.
- [x] **P07.S1.T2:** Added role-preserving token-budgeted history truncation (`max_history_turns=6`, `max_history_tokens=800`) inside `<conversation_history>`/`<user_query>` XML delimiters for reference resolution only, blocking promotion of unverified assistant claims into evidence or `exact_terms`.
- [x] **P07.S1.T3:** Produced at most 4 deduplicated `retrieval_variants` always containing verbatim `original_query`, supporting optional Hinglish-to-English search paraphrase while preserving filenames/symbols/numbers/negations/dates without inventing entities.
- [x] **P07.S1.T4:** Implemented bounded format-repair retry (`1 + MAX_JSON_FORMAT_REPAIRS`), deterministic raw-query fallback on persistent invalid schema output, structured `clarification` (with up to 4 normalized options) on material ambiguity, and distinct `QueryPlannerProviderError` propagation on upstream outages.
- [x] **P07.S1.GATE:** Passed Stage 7.1 suite (`test_v2_query_planner.py`, `test_v2_clarification_contract.py`, `test_rag_pipeline.py`: `29 passed`) and `ruff check`.
- [x] **P07.S2.T1:** Wired `KNOWLEDGE_ACCURACY_V2_ENABLED`-gated clarification SSE transport in `app/rag/pipeline.py` & `app/main.py`, `wikime-backend/app/chat/{schemas,router}.py`, and `wikime-web` (`useChatStream.ts`, `chatStore.ts`, `dtos.ts`), emitting `{request_id, question, options?}` followed strictly by `done` (`finish_reason="clarification"`) with zero answer tokens.
- [x] **P07.S2.T2:** Persisted clarifications on non-temporary conversations in existing `conversation_messages` (`status="completed"`, `retrieval_metadata.interaction_kind="clarification"`) with idempotent SSE replay and repeat-clarification loop suppression (`should_suppress_repeat_clarification`), while keeping temporary (`incognito`) clarifications in browser memory only and passing bounded `history` on temporary follow-ups.
- [x] **P07.S2.T3:** Rendered concise accessible clarification cards and keyboard-selectable option buttons in `ChatMessage.tsx` / `ChatMessageList.tsx` / `app/(dashboard)/chat/page.tsx` while safely ignoring unknown additive SSE events in `useChatStream.ts`.
- [x] **P07.S2.GATE:** Full `wikime-ai` (`386 passed, 3 xfailed`), `wikime-db` (`129 passed` on PG 18), `wikime-backend` (`129 passed` on PG 18), `wikime-web` (`28 files / 209 tests passed`, `tsc`, `eslint`), and `ruff check` pass cleanly.

## Phase 8 — Hybrid retrieval, routing, and relevance

- [x] **P08.S1.T1:** Implemented `KnowledgeEvidenceRepository` v2 scoped routes (`search_active_chunks_fts` with weighted `tsv_simple` + `tsv_english`, `search_exact_identifiers`) and `V2HybridRetriever` (`app/rag/v2_retriever.py`) with 40 dense, 40 FTS, and 20 identifier caps per variant.
- [x] **P08.S1.T2:** Built case-sensitive `exact_identifier` vs `folded_identifier` preference and relaxed `OR` tokenization (`_build_relaxed_or_query_text`) so conversational filler never eliminates candidates while full/exact matches rank higher.
- [x] **P08.S1.T3:** Implemented summary-to-child routing (`<= 5` summary candidates per variant -> `<= 8` child chunks via dense + `search_child_chunks_for_versions`), strictly treating summaries as routing metadata without mapping to `chunk 0`.
- [x] **P08.S1.T4:** Implemented deterministic RRF (`k=60`) deduplicating canonical `(build_id, source_revision_id, chunk_index)` identities and preserving `route_ranks`, `matched_routes`, and `covered_subquestions`.
- [x] **P08.S1.T5:** Added authoritative PG `verify_v2_chunks` check rejecting stale builds, superseded item versions, deleted sources, and cross-tenant hits before exposing text downstream (with bounded overfetch recovery), plus separate explicit historical assertion lookup (`search_historical_assertions`).
- [x] **P08.S1.GATE:** Passed real PG 18 (`test_v2_evidence_retrieval_repo.py`: `5 passed`) and live PG 18 + Qdrant (`test_v2_hybrid_retrieval_integration.py`: `4 passed`) integration suites.
- [x] **P08.S2.T1:** Implemented subquestion-preserving fair-share candidate selector (`select_candidates_for_rerank`) capped at `80` verified candidates.
- [x] **P08.S2.T2:** Implemented `V2Reranker` (`app/rag/v2_reranker.py`) with batched cross-encoder calls, finite raw-score/logit preservation without confidence percentages, deterministic tie-breaking, and `RerankerProviderError` propagation.
- [x] **P08.S2.T3:** Added dev-only calibration (`app/rag/v2_calibration.py`) enforcing `HeldOutLeakageError` guards, recording SHA-256 checksums, and selecting threshold `0.8` (`recall=1.0`, `precision=1.0`, `negative_false_positive_rate=0.0`).
- [x] **P08.S2.T4:** Added 6-ablation evaluation (`dense_only`, `lexical_only`, `hybrid`, `contextual_prefixes`, `identifier_route`, `child_routing`) with per-category and per-language metrics and explicit `regression_blockers` (`calibration_dev_report.json`).
- [x] **P08.S2.GATE:** Passed `wikime-db` (`134 passed` on PG 18), `wikime-ai` (`425 passed, 4 skipped offline [4/4 passed live PG 18 + Qdrant], 3 xfailed`), `wikime-backend` regression slice (`11 passed` on PG 18), and `ruff check`.

## Phase 9 — Evidence assembly and sufficiency

- [x] **P09.S1.T1:** Implemented `V2EvidencePackBuilder` (`services/wikime-ai/app/rag/v2_evidence_pack.py`) selecting up to `8` subquestion-balanced anchors + `4` context slots = `12` passages max, backfilling spare slots cleanly and counting title/prefix/heading/conflict/citation framing inside the hard `10,000`-token budget.
- [x] **P09.S1.T2:** Added triggered adjacent-chunk & parent-block expansion strictly within the same active `(build_id, source_revision_id)` via `fetch_neighbor_chunks` and `fetch_parent_blocks_for_chunks` (`rerank_score=None` on neighbors; no unrelated-section pulls).
- [x] **P09.S1.T3:** Implemented `source_spans` overlap deduplication on the same revision, coherent per-source grouping ordered by `chunk_index ASC`, and immutable `MappingProxyType` `evidence_map["E1".."En"]`.
- [x] **P09.S1.T4:** Retained lower-ranked `KEEP_BOTH`/`CONTRADICTORY`/`TEMPORAL_CHANGE` conflict counterparts (`fetch_chunk_assertions_and_conflicts`) and attached explicit `ACTIVE`/`SUPERSEDED`/`HISTORICAL` annotations with dates.
- [x] **P09.S1.GATE:** Passed `test_v2_evidence_pack.py` (`7 passed`), `test_v2_evidence_pack_repo.py` (`4 passed`), and `test_v2_phase9_integration.py` on PG 18.
- [x] **P09.S2.T1:** Implemented `EvidenceSufficiencyAssessor` (`services/wikime-ai/app/rag/v2_sufficiency.py`) with `EVIDENCE_ASSESSOR_PROMPT_VERSION = "evidence_assessor_v1"`, XML tag escaping, `VERIFY_MODEL`, bounded repair, and strict code-side ID/completeness validation rejecting fabricated IDs (`E99`) and topic-only completeness.
- [x] **P09.S2.T2:** Enforced non-resettable `CorrectiveRoundBudget(max_rounds=1, max_queries=2)` executing at most 1 scoped saved-knowledge corrective retrieval round and merging results into the `12`-passage / `10,000`-token pack.
- [x] **P09.S2.T3:** Implemented `is_exhaustive_query` & `ExhaustiveScanner` over `list_scoped_items_or_assertions_page` recording `visited_ids` and `source_revision_ids`, downgrading interrupted scans (`max_pages`/timeout) to `qualified_partial_inventory`.
- [x] **P09.S2.T4:** Emitted typed `FinalSufficiencyOutcome` (`supported`, `partial`, `conflicting`, `clarification`, `unsupported`) and `SufficiencyProviderError` on upstream/DB outages.
- [x] **P09.S2.GATE:** Passed full `wikime-db` (`138 passed` on PG 18), `wikime-ai` Phases 0–9 (`461 passed, 3 xfailed`), and `ruff check`.

## Phase 10 — Drafting, verification, and approved delivery

- [x] **P10.S1.T1:** Implemented `V2AnswerComposer` (`services/wikime-ai/app/rag/v2_answer_composer.py`, `answer_composer_v1`) producing structured `AnswerDraft` blocks/claims/evidence mappings/missing info/conflicts strictly from `EvidencePack` + `SufficiencyEvaluationResult` without raw conversation history or external knowledge.
- [x] **P10.S1.T2:** Enforced user-language (`en`/`hi`/`hinglish`) preservation, exact technical identifiers/numbers/units/attribution, qualified personal-note scope, unresolved conflict attribution, and partial exhaustive scan disclaimers.
- [x] **P10.S1.T3:** Kept all draft generation server-side (`zero` pre-verification `token` events or diagnostic draft text leaks) and rejected length truncation (`finish_reason="length"`) as `AnswerComposerIncompleteError` plus fast-path `ABSTAIN`/`no_answer` for unsupported empty packs.
- [x] **P10.S1.GATE:** Passed `test_v2_answer_composer.py` (`13 passed`) and `ruff check`.
- [x] **P10.S2.T1:** Implemented deterministic validation (`validate_answer_deterministically` in `v2_answer_verifier.py`) checking every `[E#]`/claim ID, `(build_id, source_revision_id, item_version_id)`, `source_spans`, and numeric/identifier support with zero arbitrary citation fallback.
- [x] **P10.S2.T2:** Executed `VERIFY_MODEL` (`answer_verifier_v1`) over full rendered prose + `claims[]` so omitted assertions cannot evade checking.
- [x] **P10.S2.T3:** Enforced bounded 1-shot repair (`MAX_ANSWER_SEMANTIC_REPAIRS=1`) over the same `EvidencePack` with deterministic supported-only claim list or typed `unable_to_verify` refusal on persistent failure.
- [x] **P10.S2.T4:** Enforced code-side release overrides (never trusting self-reported `APPROVE`), adversarial `<retrieved_evidence>` injection blocking, and `AnswerVerifierProviderError` propagation.
- [x] **P10.S2.GATE:** Passed `test_v2_answer_verifier.py` (`7 passed`) and `ruff check`.
- [x] **P10.S3.T1:** Added lock-free `KnowledgeEvidenceRepository.recheck_evidence_revisions` (`evidence.py`) verifying active revisions/builds (and explicit non-deleted historical revisions) immediately prior to token emission, surfacing retryable `KNOWLEDGE_CHANGED` on concurrent changes.
- [x] **P10.S3.T2:** Implemented `V2RagPipeline` (`app/rag/v2_pipeline.py`, wired in `pipeline.py` & `main.py` behind `KNOWLEDGE_ACCURACY_V2_ENABLED`) streaming progress stages, post-verification Unicode-safe approved text chunks, verified `citation` dicts, and single `done` with `snapshot_checked_at` & `snapshot_disclaimer`.
- [x] **P10.S3.T3:** Extended `wikime-backend/app/chat/router.py` for atomic approved-answer/claim-map/disclaimer persistence, separate `delivery_status` (`delivered`/`interrupted`) + `generation_valid` tracking, and idempotent replay preservation.
- [x] **P10.S3.T4:** Separated `KNOWLEDGE_CHANGED`, `VERIFICATION_FAILED`, `PROVIDER_UNAVAILABLE`, `RETRIEVAL_FAILED`, and `GENERATION_INCOMPLETE` error taxonomy from genuine `no_answer`; kept `think_mode` fully verification-gated with zero leaked reasoning.
- [x] **P10.S3.GATE:** Full `wikime-db` (`143 passed` on PG 18), `wikime-backend` (`137 passed` on PG 18), `wikime-ai` (`491 passed, 3 xfailed`), and `ruff check` pass cleanly.

## Phase 11 — Frontend integration, observability, and reliability

- [x] **P11.S1.T1:** Extended `useChatStream.ts`, `chatStore.ts`, `dtos.ts`, and `constants.ts` for `understanding`, `checking_evidence`, and `verifying` SSE stages, `done` metadata (`claim_evidence_map`, `snapshot_disclaimer`, `delivery_status`), unknown-stage fallback, and `AbortController` `stopGeneration`.
- [x] **P11.S1.T2:** Updated `StreamingMessage.tsx` with non-fabricated waiting stage progress (`"Waiting for verified answer before releasing response"`), `"Verified response"` progressive approved text display, and `prefers-reduced-motion` support.
- [x] **P11.S1.T3:** Implemented `GET /api/v1/memories/{item_id}/evidence/{evidence_id}` (`wikime-db` `get_evidence_inspection` + `wikime-backend/app/knowledge/*`, strict UUID path-traversal blocking, optional `version_id`/`source_revision_id`, `404 EVIDENCE_UNAVAILABLE` on deleted/inaccessible evidence) and wired `CitationCardsTray.tsx` + `apiClient.getMemoryEvidence`.
- [x] **P11.S1.T4:** Rendered `"Partial answer"`, `"Conflicting sources"`, `"Missing from saved knowledge"`, `"Source disagreements"`, `snapshot_disclaimer`, `KNOWLEDGE_CHANGED`/typed error callouts, and mobile/keyboard clarification flows in `ChatMessage.tsx` + `e2e/v2-chat-knowledge-ux.spec.ts`.
- [x] **P11.S1.GATE:** Passed Vitest (`29 files / 213 tests`), `pnpm lint`, `pnpm typecheck`, `pnpm build`, Playwright (`2/2` in `e2e/v2-chat-knowledge-ux.spec.ts`), and `test_v2_evidence_inspection_api.py` (`6 passed` on PG 18).
- [x] **P11.S2.T1:** Added multi-stage `TokenUsageBreakdown` (`v2_telemetry.py` + `v2_pipeline.py` + `chat/router.py`) attributing provider/estimated usage and exact `request_count` once per retry/repair to `auth.user_id`.
- [x] **P11.S2.T2:** Added allowlisted `RedactedDiagnosticEvent` & `sanitize_diagnostic_payload` keeping raw notes, prompts, drafts, queries, and private reasoning strictly out of logs (`test_v2_observability_and_bounds.py` + `test_v2_token_accounting_and_telemetry.py`).
- [x] **P11.S2.T3:** Added dedicated chat-vs-worker provider capacity isolation (`app/nvidia/lanes.py`, `client.py`, `config.py`, `worker.py`) preventing ingestion floods from starving active chat or triggering unbounded worker tasks.
- [x] **P11.S2.T4:** Added `WorkerReliabilityMetrics`, quality-vs-infrastructure `DEFAULT_ALERT_THRESHOLDS`, and [`docs/deployment/observability-and-alerts.md`](../../deployment/observability-and-alerts.md).
- [x] **P11.S2.GATE:** Passed full `wikime-db` (`143 passed` on PG 18), `wikime-backend` (`146 passed` on PG 18), `wikime-ai` (`499 passed, 3 xfailed`), `wikime-web` (`29/29`, `build`, `e2e`), and `ruff check`.

## Phase 12

Track canonically in [`docs/plans/ongoing/AI_PLAN.md`](AI_PLAN.md) (`P12.S1` through `P12.S3`), with execution archive [`docs/history/ai-implementation/phase_12_release_readiness.md`](../../history/ai-implementation/phase_12_release_readiness.md) and release report [`docs/history/ai-implementation/v2_release_readiness_report.md`](../../history/ai-implementation/v2_release_readiness_report.md):

- [x] **P12.S1.T1:** Implemented `classify_legacy_memory`, `LegacyProvenanceQuality`, `LegacyBackfillStore`, `list_legacy_items_for_backfill`, and `create_backfill_source_revision` (`legacy_backfill.py` + `evidence.py`) reconstructing pasted originals strictly from authoritative sources while never labeling old summaries as originals.
- [x] **P12.S1.T2:** Implemented `LegacyBackfillRunner` with resumable version/manifest checkpoints (`get_backfill_checkpoint` / `save_backfill_checkpoint`) building v2 beside v1 without losing existing file memories.
- [x] **P12.S1.T3:** Implemented `LegacyBaselineChunkAdapter`, `AdaptedMixedCandidate`, `merge_mixed_corpus_candidates`, and `verify_legacy_citation_for_release` (`legacy_mixed_adapter.py`) blocking unsupported or deleted legacy citations.
- [x] **P12.S1.T4:** Implemented `rollback_generation` & `rollback_build_safely` preserving same-source manifests and deletion tombstones and blocking pre-correction rollbacks (`UnsafeBuildRollbackError`).
- [x] **P12.S1.GATE:** Passed live PG 18 & mixed-corpus tests (`test_v2_legacy_backfill_repo.py` `4 passed`, `test_v2_legacy_backfill_and_mixed.py` `5 passed`, `test_v2_phase12_backfill_pg.py` `1 passed`).
- [x] **P12.S2.T1:** Froze `bundle_sha256` + prompts/config/thresholds and executed the 150-question held-out set ONCE via `run_once_heldout_release_eval` into [`heldout_150_release_report.json`](../../history/ai-implementation/heldout_150_release_report.json) with no held-out tuning.
- [ ] **P12.S2.T2:** Verified explicit metrics & denominators (`source_loss=0/24`, `isolation=0/5784`, `direct_recall=42/42`, `multipart=56/57`, `supported_claims=178/183`, `citations=183/183`, `unnecessary_abstention=7/141=0.0496`); **blocker remaining:** `unanswerable_abstention_rate = 0.3333 (3/9) < 0.9500`.
- [x] **P12.S2.T3:** Published end-to-end correctness/completeness, verifier false accept/reject, conflict/clarification slices, `Recall@80`/`Recall@12`/`nDCG@12` (`A3`), latency distributions, token/cost telemetry, and dev ablations.
- [x] **P12.S2.T4:** Passed full live PG 18 + Qdrant cross-service suites (`wikime-db` `147`, `wikime-backend` `146`, `wikime-ai` `510, 3 xfailed`, `wikime-web` `29 files / 213 tests` + `typecheck`/`lint`/`build`), `ruff`, and `compileall`, and reconciled service docs.
- [ ] **P12.S2.GATE:** Blocked on `unanswerable_abstention_rate = 3/9` (`gate_passed: false` recorded honestly in [`v2_release_readiness_report.md`](../../history/ai-implementation/v2_release_readiness_report.md)).
- [x] **P12.S3.T1:** Staged and committed verified Phase 12 implementation & docs locally on `main` under `V1_044`.
- [ ] **P12.S3.T2:** Push to `origin/main` & CI monitoring — awaiting explicit user approval and blocker resolution.
- [x] **P12.S3.T3:** Published release-readiness report with tested model versions, calibrated `0.8` threshold, known limitations (`A1`/`A2`, offline eval scope), and `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved.
- [ ] **P12.S3.GATE:** Blocked on `P12.S2.GATE` + explicit `P12.S3.T2` authorization.
