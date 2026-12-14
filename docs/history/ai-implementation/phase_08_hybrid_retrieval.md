# `[V1_044]` Phase 8 Execution Evidence — Hybrid Retrieval, Routing, and Relevance

**Task ID:** `V1_044`
**Phase:** Phase 8 (`P08.S1.T1` – `P08.S2.GATE`)
**Branch:** `main` (local commits per phase; push deferred until all phases complete)
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 8.1 — Candidate Generation and Fusion (`P08.S1.T1` – `P08.S1.GATE`)

- **PostgreSQL V2 Scoped Retrieval Routes (`wikime-db`):**
  - Extended [`services/wikime-db/wikime_db/repositories/evidence.py`](../../../services/wikime-db/wikime_db/repositories/evidence.py) (`KnowledgeEvidenceRepository`) with 5 scoped methods:
    1. `search_active_chunks_fts`: enforces tenant (`workspace_id`, `user_id`), active build (`b.state = 'ACTIVE'`), `i.active_knowledge_build_id = b.id`, `b.item_version_id = i.current_version_id`, `i.lifecycle_status = 'INDEXED'`, `i.deleted_at IS NULL`, `ksr.deleted_at IS NULL`; combines `tsv_simple` (Hinglish/mixed-language/exact unstemmed tokens) and `tsv_english` with strict `websearch_to_tsquery` + relaxed `OR` tokenization (`_build_relaxed_or_query_text`) so conversational filler does not eliminate candidates.
    2. `search_exact_identifiers`: queries `knowledge_chunk_identifiers` with case-sensitive `exact_identifier` preferred strictly ahead of `folded_identifier` (`casefold()`), capped at 20.
    3. `search_child_chunks_for_versions`: partitioned top-N child chunk retrieval (`per_document_limit=8`) within summary-nominated builds/versions even when evidence sits in final sections (`chunk_index >= 10`), never equating summaries to chunk 0.
    4. `verify_v2_chunks`: authoritative PG batch check over `chunk_ids` and `(build_id, source_revision_id, chunk_index)` tuples before exposing text downstream.
    5. `search_historical_assertions`: separate explicit historical route querying `knowledge_assertions` + `knowledge_source_revisions` + `memory_version_assertions` (`ksr.deleted_at IS NULL`) returning `SUPERSEDED` / `HISTORICAL` / `ACTIVE` assertions labeled `is_historical=True` with dates.
  - Tests: [`services/wikime-db/tests/test_v2_evidence_retrieval_repo.py`](../../../services/wikime-db/tests/test_v2_evidence_retrieval_repo.py) (`5 passed` on live PG 18).

- **V2 Hybrid Retriever, Summary Routing & RRF (`wikime-ai`):**
  - Created [`services/wikime-ai/app/rag/v2_retriever.py`](../../../services/wikime-ai/app/rag/v2_retriever.py) (`V2HybridRetriever`, `V2EvidenceRetrievalStore`, `V2RetrievedCandidate`, `HistoricalAssertionCandidate`, `V2RetrievalDiagnostics`, `V2RetrievalResult`) and exported via [`app/rag/__init__.py`](../../../services/wikime-ai/app/rag/__init__.py).
  - Runs per-variant (<= 4) single-batch query embedding, 40 dense chunk search, 40 PG FTS, 20 identifier lookup, 5 summary -> 8 child chunk dense/lexical routing, canonical `(build_id, source_revision_id, chunk_index)` deduplication, RRF (`k=60`) with `route_ranks` & `covered_subquestions`, PG `verify_v2_chunks` gate + bounded stale overfetch recovery, and gated historical assertion lookup.
  - Tests: [`services/wikime-ai/tests/test_v2_hybrid_retriever.py`](../../../services/wikime-ai/tests/test_v2_hybrid_retriever.py) (`12 passed`) and [`services/wikime-ai/tests/test_v2_hybrid_retrieval_integration.py`](../../../services/wikime-ai/tests/test_v2_hybrid_retrieval_integration.py) (`4 passed` on live PG 18 + live Qdrant).

---

## Stage 8.2 — Reranker Calibration and Candidate Coverage (`P08.S2.T1` – `P08.S2.GATE`)

- **Subquestion-Balanced Cross-Encoder Reranker (`wikime-ai`):**
  - Created [`services/wikime-ai/app/rag/v2_reranker.py`](../../../services/wikime-ai/app/rag/v2_reranker.py) (`select_candidates_for_rerank`, `V2Reranker`, `V2RerankedCandidate`, `V2RerankResult`, `RerankerProviderError`, `RerankerValidationError`):
    - Caps candidates at `<= 80` (`MAX_RERANK_CANDIDATES`), reserving round-robin slots across subquestions before global RRF fill so one dominant topic cannot crowd out other subquestions.
    - Batches cross-encoder calls cleanly, preserves `raw_rerank_score` + `raw_score_kind` (`logit`/`probability`) without exposing percentages as factual confidence, breaks ties deterministically, and raises `RerankerProviderError` on provider outages.
  - Tests: [`services/wikime-ai/tests/test_v2_reranker.py`](../../../services/wikime-ai/tests/test_v2_reranker.py) (`21 passed`).

- **Dev-Only Calibration & 6-Route Ablation Harness (`wikime-ai`):**
  - Created [`services/wikime-ai/app/rag/v2_calibration.py`](../../../services/wikime-ai/app/rag/v2_calibration.py) (`calibrate_rerank_threshold`, `run_dev_corpus_calibration`, `run_v2_dev_ablations`, `detect_ablation_regression_blockers`, `HeldOutLeakageError`) and generated [`services/wikime-ai/tests/eval/v2_benchmark/calibration_dev_report.json`](../../../services/wikime-ai/tests/eval/v2_benchmark/calibration_dev_report.json).
  - Refuses any held-out split path/payload via `HeldOutLeakageError`, records SHA-256 checksums for `dev_150.json` and `corpus.json`, and selects threshold **`0.8`** (`recall=1.0`, `precision=1.0`, `negative_false_positive_rate=0.0`, `!= 0.35` legacy default).
  - Runs all 6 ablations over the 150 dev questions across all 6 categories and 3 languages (`en`, `hinglish`, `hi`):
    - `dense_only`: recall `0.9279`, MRR `0.7870`, exact ID `0.9744` (`0` stale/tenant leaks)
    - `lexical_only`: recall `0.9787`, MRR `0.9346`, exact ID `0.9744` (`0` stale/tenant leaks)
    - `hybrid`: recall `0.9752`, MRR `0.9189`, exact ID `0.9744` (`0` stale/tenant leaks)
    - `contextual_prefixes`: recall `0.9752`, MRR `0.9189`, compares `contextual_prefixes_disabled` (`0` stale/tenant leaks)
    - `identifier_route`: recall `0.9752`, MRR `0.9177`, exact ID `0.9744` (`0` stale/tenant leaks)
    - `child_routing`: recall `0.9634`, MRR `0.8294`, exact ID `0.9744` (`0` stale/tenant leaks)
    - `regression_blockers`: `[]` (`gate_passed: true`).
  - Tests: [`services/wikime-ai/tests/test_v2_calibration_and_ablations.py`](../../../services/wikime-ai/tests/test_v2_calibration_and_ablations.py) (`6 passed`).

---

### Full Phase 8 Gate Verification
- `wikime-db` (live PG 18 `wikime-p8-gate-pg`, removed afterward): **`134 passed in 58.40s`**
- Live PG 18 + Live Qdrant integration (`test_v2_hybrid_retrieval_integration.py`): **`4 passed in 7.71s`**
- `wikime-ai` (offline suite across Phases 0–8, `4` live-PG integration tests verified separately above): **`425 passed, 4 skipped, 3 xfailed in 48.28s`**
- `wikime-backend` regression slice on live PG 18: **`11 passed in 11.60s`**
- `ruff check` on all Phase 8 DB & AI files: **`All checks passed!`**
