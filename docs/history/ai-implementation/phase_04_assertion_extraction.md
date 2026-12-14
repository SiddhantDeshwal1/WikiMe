# `[V1_044]` Phase 4 Execution Evidence — Assertion Extraction and Verification

**Task ID:** `V1_044`  
**Phase:** Phase 4 (`P04.S1.T1` – `P04.S2.GATE`)  
**Branch:** `main` (local commits per phase; push deferred until all phases complete)  
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 4.1 — Versioned Prompt Execution (`P04.S1.T1` – `P04.S1.GATE`)

### `P04.S1.T1` — Versioned Prompts, Data Isolation & Real Budgets
- Created [`services/wikime-ai/app/extraction/v2_prompts.py`](../../../services/wikime-ai/app/extraction/v2_prompts.py):
  - Installed `V2_PROMPT_VERSIONS` (`shared_system_v1`, `structurer_v1`, `section_structurer_v1`, `assertion_verifier_v1`, `faithful_summary_v1`) matching [`docs/architecture/text-knowledge-prompts.md`](../../architecture/text-knowledge-prompts.md).
  - Kept all source blocks, candidate data, and evidence inside JSON envelopes wrapped by `wrap_untrusted_source_data(...)` (neutralizing case-insensitive tag-breakout attempts cleanly while leaving `system` prompts strictly free of untrusted text and granting zero tool/tenant/publication authority).
  - Implemented real message+schema+output-reserve token counting via `estimate_messages_tokens` and `fits_structurer_batch` using `PinnedLosslessTokenizer`.
- Tests: [`services/wikime-ai/tests/test_v2_prompts.py`](../../../services/wikime-ai/tests/test_v2_prompts.py) (`7 passed`).

### `P04.S1.T2` — Single-Source & Section-Batched Structurer
- Created [`services/wikime-ai/app/extraction/v2_structurer.py`](../../../services/wikime-ai/app/extraction/v2_structurer.py):
  - Implemented `plan_section_batches`, `PromptBudgetExceededError`, `SectionExtractionBatch`, `SectionExtractionResult`, `V2StructurerResult`, and `V2KnowledgeStructurer`.
  - Runs single-source when the full document fits real budgets; otherwise batches along section (`heading` / `heading_path`) boundaries, resolves spans immediately per section, and invokes `on_section_completed` **before** document-level summary/topic/entity aggregation so late-section and low-frequency facts are persisted intact (`summary_inputs_persisted_before_summary=True`).
- Tests: [`services/wikime-ai/tests/test_v2_structurer.py`](../../../services/wikime-ai/tests/test_v2_structurer.py) (`5 passed`).

### `P04.S1.T3` — Exact Block-Ref & Quotation Span Resolver
- Created [`services/wikime-ai/app/extraction/v2_span_resolver.py`](../../../services/wikime-ai/app/extraction/v2_span_resolver.py):
  - Implemented `resolve_evidence_refs`, `resolve_assertion_candidates`, `build_deterministic_assertion_id`, `ResolvedAssertionCandidate`, `RejectedAssertionCandidate`, and `AssertionSpanResolutionBatch`.
  - Resolves `ModelEvidenceRef[]` via `wikime_db.contracts.resolve_evidence_span(...)` against unmodified Unicode `LosslessParsedDocument.source_text`, disambiguating repeated text across blocks via `block_id`, rejecting unknown/ambiguous/non-verbatim citations cleanly, and handling escaped delimiters and Devanagari/emoji/CRLF scripts cleanly.
- Tests: [`services/wikime-ai/tests/test_v2_span_resolver.py`](../../../services/wikime-ai/tests/test_v2_span_resolver.py) (`7 passed`).
- Stage 4.1 Gate (`pytest` across `test_v2_prompts.py`, `test_v2_span_resolver.py`, `test_v2_structurer.py`, `test_lossless_parser.py`, `test_extraction.py`): **`37 passed in 5.25s`**.

---

## Stage 4.2 — Support Validation, Faithful Summaries & Checkpoints (`P04.S2.T1` – `P04.S2.GATE`)

### `P04.S2.T1` — Deterministic Support Validator
- Created [`services/wikime-ai/app/extraction/deterministic_support.py`](../../../services/wikime-ai/app/extraction/deterministic_support.py) (`check_assertion_deterministically`, `extract_identifiers`, `DeterministicSupportResult`, `DeterministicSupportIssue`):
  - Enforces non-empty valid `[start, end)` spans, case-sensitive identifier verbatim matching, numeric/date/unit consistency, negation/polarity preservation (English, Devanagari, Hinglish), attribution/condition retention, and blocks coercing proposals/hypotheses/questions (`?`, `might`, `proposed`, `draft`, `hypothesis`) into affirmative `FACT`/`DECISION`.
- Tests: [`services/wikime-ai/tests/test_deterministic_support.py`](../../../services/wikime-ai/tests/test_deterministic_support.py) (`53 passed`).

### `P04.S2.T2` — Semantic Assertion Verifier & Repair Gate
- Created [`services/wikime-ai/app/extraction/assertion_verifier.py`](../../../services/wikime-ai/app/extraction/assertion_verifier.py) (`V2AssertionVerifier`, `VerifiedAssertionOutcome`, `AssertionVerificationBatchResult`):
  - Runs deterministic checks first (vetoing optimistic `SUPPORTED` model verdicts when deterministic guards fail), verifies `supporting_evidence_ids` against supplied `span_id`s, validates suggested `corrected_text` via one bounded re-check (deterministic + `VERIFY_MODEL`) before acceptance, and isolates non-`SUPPORTED` assertions with `is_retrieval_aid=False` and `review_warning=True`.
- Tests: [`services/wikime-ai/tests/test_assertion_verifier.py`](../../../services/wikime-ai/tests/test_assertion_verifier.py) (`15 passed`).

### `P04.S2.T3` — Faithful Summary Synthesizer & Presentation Audit
- Created [`services/wikime-ai/app/extraction/v2_summary.py`](../../../services/wikime-ai/app/extraction/v2_summary.py) (`V2FaithfulSummarySynthesizer`, `V2FaithfulSummaryResult`, `VerifiedSummaryStatement`, `PresentationSummaryAudit`):
  - Synthesizes summaries solely from supported assertions & their verified evidence blocks, validates summary statements through exact span resolution + deterministic support (+ optional `VERIFY_MODEL`), strips unverified statements (`rejected_statements`), marks `canonical_summary_is_evidence = False`, and detects novel unverified claims in user presentation edits (`requires_correction_workflow=True`) without mutating canonical assertions.
- Tests: [`services/wikime-ai/tests/test_v2_summary.py`](../../../services/wikime-ai/tests/test_v2_summary.py) (`8 passed`).

### `P04.S2.T4` — Revision & Manifest-Keyed Checkpointing
- Created [`services/wikime-ai/app/extraction/v2_checkpoints.py`](../../../services/wikime-ai/app/extraction/v2_checkpoints.py) (`InMemoryExtractionCheckpointStore`, `PostgresJobCheckpointStore`, `ExtractionCheckpointState`, `SectionCheckpointEntry`, `CheckpointFailureRecord`, `reusable_cached_sections`):
  - Keys section checkpoints strictly by `(source_revision_id, manifest_fingerprint)`, idempotently overwrites per-`batch_index` entries so crash/retry never duplicates assertions or mixes revisions, and caps recorded failures at `MAX_CHECKPOINT_FAILURES = 20`.
- Tests: [`services/wikime-ai/tests/test_v2_checkpoints.py`](../../../services/wikime-ai/tests/test_v2_checkpoints.py) (`5 passed`).

### `P04.S2.GATE` Full Verification
- Wired all Phase 4 exports into [`services/wikime-ai/app/extraction/__init__.py`](../../../services/wikime-ai/app/extraction/__init__.py) and added end-to-end regression suite [`services/wikime-ai/tests/test_v2_extraction_pipeline.py`](../../../services/wikime-ai/tests/test_v2_extraction_pipeline.py).
- `ruff check` on `services/wikime-db` and all new/updated Phase 4 `wikime-ai` files: **`All checks passed!`**
- `services/wikime-ai/tests`: **`314 passed, 3 xfailed in 25.10s`**
- `services/wikime-db/tests` (disposable PG 18 `wikime-p4-pg`, removed afterward): **`107 passed in 34.47s`**
- `services/wikime-backend/tests` (disposable PG 18 `wikime-p4-pg`, removed afterward): **`111 passed in 35.26s`**
- Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, and `git diff --check` clean.
