# `[V1_044]` Execution Evidence — Add-Ons A1 (Access & Tag Sync) and A2 (Embedding Compatibility & Rebuild)

- **Task ID:** `V1_044` (Additions `A1`, `A2`; `A3` completed in Phase 12)
- **Design Spec:** [`docs/architecture/access-and-embedding-sync.md`](../../architecture/access-and-embedding-sync.md)
- **Plan:** [`plan_v1_044_addons_a1_a2.md`](../../plans/completed/plan_v1_044_addons_a1_a2.md)
- **Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Add-On A1 — Access and Tag Synchronization
- **Schema (`0008_v2_tag_sync_and_access.sql` & `schema.sql`):** Added `uq_items_tenant_id`, canonical `knowledge_item_tags` (`tags TEXT[]`, `tag_revision BIGINT`), and idempotent `knowledge_vector_sync_jobs` (`target_revision`, `applied_revision`, lease/attempt bounds).
- **DB Repository & Access Enforcement (`tags.py`, `tag_sync.py`, `evidence.py`, `vector_store.py`):**
  - `KnowledgeTagSyncRepository` (`set_item_tags`, `get_item_tags`, `get_item_sync_state`, `claim_vector_sync_jobs`, `complete_vector_sync_job`, `fail_vector_sync_job`) enforces atomic `tag_revision` increments, `DONE` vs `REQUEUED` convergence on mid-patch edits, and bounded retry backoff.
  - Added live `workspace_members` `EXISTS` enforcement inside `_V2_ACTIVE_CHUNK_WHERE` so membership revocation cuts off access immediately regardless of vector payload lag, plus PG-authoritative `required_tags` filtering across `search_active_chunks_fts`, `search_exact_identifiers`, `search_child_chunks_for_versions`, and `verify_v2_chunks`.
  - Extended `QdrantVectorStore.set_item_payload` and search `tags` hints (hint only; PG always re-verifies).
- **AI & Backend (`tag_sync.py`, `v2_retriever.py`, `knowledge/{schemas,service,router}.py`):**
  - `TagVectorSyncWorker` reads current canonical state (never job snapshots) to converge Qdrant payloads idempotently.
  - `V2HybridRetriever.retrieve(..., required_tags=...)` passes `tags` hints to Qdrant and re-verifies `required_tags` on PostgreSQL routes and `verify_v2_chunks`.
  - Exposed `PUT /api/v1/memories/{item_id}/tags` (`422` on invalid tags, `404` on foreign/deleted/non-member).

## Add-On A2 — Embedding Compatibility and Rebuild
- **Contract & Schema (`embedding_fingerprint.py`, `contracts.py`, `0009_v2_embedding_generations.sql`):**
  - Shared `EmbeddingFingerprint` (`provider`, `model`, `model_version`, `dimension`, `passage_input_type`, `query_input_type`, `normalization`, SHA-256 `generation_fingerprint`) wired into `ProcessingManifest.embedding_generation` and `knowledge_index_builds.{embedding_fingerprint,generation_label}`.
  - Added `KnowledgeEvidenceRepository` helpers (`list_active_build_embedding_fingerprints`, `find_index_build_by_manifest`, `get_active_index_build`, `list_build_chunks`, `list_chunk_identifiers`, `merge_build_manifest_section`).
- **Builder, Fail-Closed Query Guard & Resumable Re-Embed (`v2_builder.py`, `legacy_backfill.py`, `v2_retriever.py`, `v2_pipeline.py`, `reembed.py`):**
  - `V2BuildArtifactBuilder` and `LegacyBackfillRunner` record `embedding_fingerprint` & `generation_label` from `embedding_fingerprint_from_settings(settings)`.
  - `V2HybridRetriever` raises `EmbeddingCompatibilityError` (`RETRIEVAL_FAILED` in `V2RagPipeline`) before dense Qdrant search whenever any active build in scope lacks or mismatches the expected fingerprint (no lexical-only masking).
  - `ReembedGenerationRunner` rebuilds separate generations from existing PG chunk text & identifiers in bounded resumable batches, validates coverage/dimensions + `dev_quality_validator`, retains prior compatible builds, and reuses `rollback_build_safely` (`UnsafeBuildRollbackError` on superseded/deleted source revisions).

---

## Protocol Item 9 Disclosure
Because A1 and A2 modify retrieval scoping and compatibility guards after the earlier Phase 12 once-only held-out evaluation (`47ba384`), `P12.S2.GATE` and `P12.S3.GATE` remain blocked and require a documented re-evaluation strategy (in addition to the existing `unanswerable_abstention_rate = 3/9 < 0.95` blocker).

## Verification (Cross-Service Live PG 18 + Qdrant)
- `wikime-db`: `164 passed in 90.54s` (+ post-lint `tag_sync` re-run `4 passed in 6.15s`)
- `wikime-backend`: `163 passed` (+ post-lint `test_v2_tag_api.py` `3 passed in 2.46s`)
- `wikime-ai`: `536 passed, 3 xfailed` (+ post-lint `test_v2_tag_sync.py` `5 passed in 8.10s`)
- `ruff check` & `compileall`: clean
