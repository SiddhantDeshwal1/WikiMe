# `[V1_044]` Phase 5 Execution Evidence — Review, Corrections, and Conflict Resolution

**Task ID:** `V1_044`  
**Phase:** Phase 5 (`P05.S1.T1` – `P05.S3.GATE`)  
**Branch:** `main` (local commits per phase; push deferred until all phases complete)  
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 5.1 — Additive Review and Correction APIs (`P05.S1.T1` – `P05.S1.GATE`)

- **Database Repositories (`wikime-db`):**
  - [`services/wikime-db/wikime_db/repositories/evidence.py`](../../../services/wikime-db/wikime_db/repositories/evidence.py): added tenant/deletion-scoped `create_user_correction_revision` (preserving predecessors unmodified with immutable `knowledge_source_revisions` + initial `knowledge_blocks`), `get_assertions_by_ids`, paginated `list_assertions_for_source_revision` with batch-loaded `evidence_excerpts`, and `verify_supersedes_targets`.
  - [`services/wikime-db/wikime_db/repositories/ingest.py`](../../../services/wikime-db/wikime_db/repositories/ingest.py): added `apply_draft_correction` (leaving `raw_text_input` and `analyzed_source_revision_id` untouched so analysis becomes visibly `STALE`, bumping `review_revision`, and superseding old `PENDING` conflicts) and `create_correction_draft` (leaving active `items`/`item_versions` untouched).
- **Backend APIs (`wikime-backend`):**
  - Updated [`schemas.py`](../../../services/wikime-backend/app/knowledge/schemas.py), [`service.py`](../../../services/wikime-backend/app/knowledge/service.py), and [`router.py`](../../../services/wikime-backend/app/knowledge/router.py):
    - Extended `IngestDraftDTO` additively (`source_revision_id`, `analyzed_source_revision_id`, `analysis_revision`, `analysis_status`, `assertion_previews`, `total_assertions_count`, `extraction_warnings`, `expires_at`).
    - Added `GET /api/v1/ingest/{ingest_id}/assertions` (`limit`/`offset` paginated assertions + server-resolved excerpts).
    - Added `POST /api/v1/ingest/{ingest_id}/corrections` and `POST /api/v1/memories/{item_id}/corrections` with `Idempotency-Key` replay safety, optimistic `review_revision` / `expected_version_id` checks (`409 REVIEW_REVISION_CONFLICT` / `MEMORY_VERSION_CONFLICT`), `404 INVALID_SUPERSEDES_TARGET`, and `409 ANALYSIS_STALE` blocking premature confirmation.
    - Enforced `422 FACTUAL_CLAIMS_READ_ONLY` on `PATCH` `claims[]` mutations for v2 drafts while keeping title/summary presentation edits and legacy v1 `claims[]` working.
- **Stage 5.1 Gate Tests:** [`test_v2_corrections_api.py`](../../../services/wikime-backend/tests/test_v2_corrections_api.py), `test_ingest_review.py`, `test_confirm_conflicts.py` (`11 passed` on PG 18) + `wikime-db` (`113 passed`).

---

## Stage 5.2 — Conflict Candidate Retrieval and Comparison (`P05.S2.T1` – `P05.S2.GATE`)

- **Scoped Candidate Repository (`wikime-db`):**
  - Created [`services/wikime-db/wikime_db/repositories/assertion_conflicts.py`](../../../services/wikime-db/wikime_db/repositories/assertion_conflicts.py) (exported via [`repositories/__init__.py`](../../../services/wikime-db/wikime_db/repositories/__init__.py)) with `AssertionConflictRepository`: active current-version & tenant-scoped `find_active_exact_hash_candidates`, `find_active_identifier_candidates`, `find_active_lexical_candidates` (assertions + active build chunks so single contradictory sentences in unrelated long notes are surfaced), `get_active_assertions_for_items`, `find_all_candidate_assertions`, and idempotent `persist_relationship_outcome`.
  - Tests: [`services/wikime-db/tests/test_assertion_conflicts_repo.py`](../../../services/wikime-db/tests/test_assertion_conflicts_repo.py) (`4 passed`).
- **Assertion Comparator & Bounded Checkpointing (`wikime-ai`):**
  - Created [`services/wikime-ai/app/conflicts/v2_comparator.py`](../../../services/wikime-ai/app/conflicts/v2_comparator.py): `ASSERTION_COMPARATOR_PROMPT_VERSION = "assertion_comparator_v1"`, Section 5 comparator prompt, multi-route union (`exact_hash`, `identifier`, `lexical`, `dense`) with no global `>= 0.90` threshold gate, provider-bounded batching, checkpoint persistence (`ConflictCandidateCheckpointState`), mandatory `INCOMPLETE_CONFLICT_ANALYSIS` blocking warnings on truncation/errors, conservative temporal/preference/similar-entity/missing-time verdicts with verified bidirectional evidence IDs, and `"Semantic similarity (not % truth or % duplicate)"` labeling.
  - Tests: [`services/wikime-ai/tests/test_v2_conflict_comparator.py`](../../../services/wikime-ai/tests/test_v2_conflict_comparator.py) (`10 passed`).
- **Stage 5.2 Gate Tests:** `117 passed` in `wikime-db`, `20 passed` across `test_v2_conflict_comparator.py` & `test_conflicts.py`.

---

## Stage 5.3 — Decisions, Merges, and User Inspection (`P05.S3.T1` – `P05.S3.GATE`)

- **Merge Composer (`wikime-ai`):**
  - Created [`services/wikime-ai/app/conflicts/v2_merge_composer.py`](../../../services/wikime-ai/app/conflicts/v2_merge_composer.py) (exported alongside `v2_comparator` via [`conflicts/__init__.py`](../../../services/wikime-ai/app/conflicts/__init__.py)): `MERGE_COMPOSER_PROMPT_VERSION = "merge_composer_v1"`, Section 6 prompt, `V2MergeComposer` referencing both source sets, applying only explicit user decisions (`compute_expected_merge_membership`), preserving unresolved disagreements with attribution to both sides, and never preferring newer upload timestamps.
  - Tests: [`services/wikime-ai/tests/test_v2_merge_composer.py`](../../../services/wikime-ai/tests/test_v2_merge_composer.py) (`6 passed`).
- **Assertion-Scoped Resolution & Merge Lifecycle (`wikime-backend`):**
  - Extended [`schemas.py`](../../../services/wikime-backend/app/knowledge/schemas.py) & [`service.py`](../../../services/wikime-backend/app/knowledge/service.py) additively with `target_scope` (`"memory"` default or `"assertion"`), `target_assertion_id`, `incoming_assertion_id`, `relationship_id`, `expected_version_id`; implemented targeted single-assertion supersession (`replace_single_assertion` preserving sibling assertions), assertion-scoped `KEEP_BOTH`/`DISCARD_NEW`, dual-source `MERGE` attribution returning `AWAITING_REVIEW` with stale-decision invalidation and `ANALYSIS_STALE` publish protection until re-analyzed/re-approved.
  - Tests: [`services/wikime-backend/tests/test_v2_resolutions_and_merges.py`](../../../services/wikime-backend/tests/test_v2_resolutions_and_merges.py) (`6 passed`).
- **Frontend Inspection & Correction UX (`wikime-web`):**
  - Updated [`constants.ts`](../../../services/wikime-web/lib/constants.ts), [`dtos.ts`](../../../services/wikime-web/lib/dtos.ts), [`apiClient.ts`](../../../services/wikime-web/lib/apiClient.ts), [`useIngest.ts`](../../../services/wikime-web/hooks/useIngest.ts), and [`IngestReviewCard.tsx`](../../../services/wikime-web/components/ingest/IngestReviewCard.tsx): 7-day draft retention notice, `STALE` analysis banner & confirm blocking, extraction/uncertainty warning panels, keyboard-accessible expandable assertion list with verbatim Unicode `evidence_excerpts` & `"Load more assertions"` pagination, and factual correction controls preserving typed text across submission errors and `409` stale-draft refreshes.
  - Tests: [`services/wikime-web/__tests__/ingest-review.test.tsx`](../../../services/wikime-web/__tests__/ingest-review.test.tsx) (`8/8 passed`; full `wikime-web` `27/27` files, `204/204` tests passed).

### Full Cross-Service Stage 5.3 Gate Verification
- `wikime-db` (disposable PG 18 `wikime-p5-gate-pg`, removed afterward): **`117 passed in 65.94s`**
- `wikime-backend` (disposable PG 18 `wikime-p5-gate-pg`, removed afterward): **`121 passed in 52.33s`**
- `wikime-ai`: **`330 passed, 3 xfailed in 42.57s`**
- `wikime-web`: **`27 passed (27)`, `204 passed (204)`** Vitest + `tsc --noEmit` exit `0` + `eslint` exit `0`
- `ruff check` on `wikime-db` + all new/updated Phase 5 Python files: **`All checks passed!`**
- Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, and `git diff --check` clean.
