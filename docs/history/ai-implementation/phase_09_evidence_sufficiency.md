# `[V1_044]` Phase 9 Execution Evidence — Evidence Assembly and Sufficiency

**Task ID:** `V1_044`
**Phase:** Phase 9 (`P09.S1.T1` – `P09.S2.GATE`)
**Branch:** `main` (local commits per phase; push deferred until all phases complete)
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 9.1 — Source-Preserving Evidence Pack (`P09.S1.T1` – `P09.S1.GATE`)

- **PostgreSQL Context Expansion & Assertion/Conflict Repository (`wikime-db`):**
  - Appended 4 tenant-scoped methods to `KnowledgeEvidenceRepository` in [`services/wikime-db/wikime_db/repositories/evidence.py`](../../../services/wikime-db/wikime_db/repositories/evidence.py):
    - `fetch_neighbor_chunks`: fetches target `chunk_index` neighbors strictly inside the same active `build_id` and accessible `source_revision_id` (`i.deleted_at IS NULL`, `i.lifecycle_status = 'INDEXED'`, `ksr.deleted_at IS NULL`).
    - `fetch_parent_blocks_for_chunks`: retrieves same-revision `knowledge_blocks` and ancestor `parent_block_id` section/table headers cleanly.
    - `fetch_chunk_assertions_and_conflicts`: returns active/superseded assertion annotations (`memory_version_assertions`, `assertion_evidence`) plus `KEEP_BOTH`/`CONTRADICTORY`/`TEMPORAL_CHANGE` `assertion_relationships` scoped strictly to non-deleted tenant sources.
    - `list_scoped_items_or_assertions_page`: deterministic `(item_id, assertion_id)` keyset-paginated active saved-knowledge enumeration for exhaustive queries.
  - Tests: [`services/wikime-db/tests/test_v2_evidence_pack_repo.py`](../../../services/wikime-db/tests/test_v2_evidence_pack_repo.py) (`4 passed` on live PG 18).

- **Source-Preserving Evidence Pack Builder (`wikime-ai`):**
  - Created [`services/wikime-ai/app/rag/v2_evidence_pack.py`](../../../services/wikime-ai/app/rag/v2_evidence_pack.py) (`V2EvidencePackBuilder`, `V2EvidenceExpansionStore`, `EvidencePack`, `PackedEvidencePassage`, `AssertionAnnotation`, `ConflictAnnotation`) and exported via [`app/rag/__init__.py`](../../../services/wikime-ai/app/rag/__init__.py):
    - Selects up to `8` subquestion-balanced anchors plus `4` context slots (`<= 12` passages total, backfilling unused neighbor slots cleanly), counting title, contextual prefix, heading path, conflict/status qualifiers, and citation headers inside the hard `10,000`-token cap.
    - Expands neighbors/parent headers only on continuation, definition/exception cues, headerless tables, or unresolved boundary pronouns; neighbors receive `rerank_score=None` and never pull unrelated sections.
    - Deduplicates overlapping `source_spans` on the same revision, groups coherently per source (`chunk_index ASC`), maintains immutable `MappingProxyType` `evidence_map` (`E1..En`), retains lower-ranked `KEEP_BOTH` conflicts, explicitly marks `SUPERSEDED` facts inside immutable chunk text, and preserves dates on historical passages.
  - Tests: [`services/wikime-ai/tests/test_v2_evidence_pack.py`](../../../services/wikime-ai/tests/test_v2_evidence_pack.py) (`7 passed`).

---

## Stage 9.2 — Sufficiency Assessment, Corrective Retrieval & Exhaustive Scan (`P09.S2.T1` – `P09.S2.GATE`)

- **Evidence Assessor, Bounded Corrective Loop & Exhaustive Scanner (`wikime-ai`):**
  - Created [`services/wikime-ai/app/rag/v2_sufficiency.py`](../../../services/wikime-ai/app/rag/v2_sufficiency.py) (`EvidenceSufficiencyAssessor`, `EVIDENCE_ASSESSOR_PROMPT_VERSION = "evidence_assessor_v1"`, `CorrectiveRoundBudget`, `ExhaustiveScanner`, `is_exhaustive_query`, `V2ExhaustiveScanStore`, `FinalSufficiencyOutcome`, `SufficiencyEvaluationResult`, `SufficiencyProviderError`) and exported via [`app/rag/__init__.py`](../../../services/wikime-ai/app/rag/__init__.py):
    - Assesses per-subquestion coverage using `VERIFY_MODEL` with XML-escaped `<question>`, `<subquestions>`, `<retrieved_evidence>`, bounded JSON/schema repair (`1 + MAX_JSON_FORMAT_REPAIRS`), and code-side validation rejecting fabricated `E#` IDs and ungrounded `COMPLETE` verdicts.
    - Executes at most **1** corrective round (`<= 2` gap queries) gated by non-resettable `CorrectiveRoundBudget` over the same scoped saved-knowledge path and merges results into the `12`-passage / `10,000`-token budget before single re-assessment.
    - Detects exhaustive inventory questions and paginates over all active saved items/assertions beyond top-k; records `visited_ids` and `source_revision_ids` in `ExhaustiveScanManifest`, and returns a `qualified_partial_inventory` when interrupted by `max_pages` or timeout.
    - Emits typed `FinalSufficiencyOutcome` (`supported`, `partial`, `conflicting`, `clarification`, `unsupported`), raising `SufficiencyProviderError` cleanly on provider/retrieval/DB failures.
  - Tests: [`services/wikime-ai/tests/test_v2_sufficiency.py`](../../../services/wikime-ai/tests/test_v2_sufficiency.py) (`23 passed`) and live PG 18 integration [`services/wikime-ai/tests/test_v2_phase9_integration.py`](../../../services/wikime-ai/tests/test_v2_phase9_integration.py) (`2 passed`).

---

### Full Phase 9 Gate Verification
- `wikime-db` (live PG 18 `wikime-p9-gate-pg`, removed afterward): **`138 passed in 62.10s`**
- `wikime-ai` (Phases 0–9 including live PG 18 integration): **`461 passed, 3 xfailed in 62.91s`**
- `ruff check` on all Phase 9 DB & AI files: **`All checks passed!`**
