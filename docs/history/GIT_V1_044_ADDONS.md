# GIT Summary: `[V1_044]` Add-Ons A1 (Access & Tag Sync) and A2 (Embedding Compatibility & Rebuild)

- **Task ID & Title:** `[V1_044]` Add-Ons A1 & A2 (`docs/AI_PLAN.md`)
- **Branch:** `main` (local commit; not pushed to `origin/main`)
- **Changes Summary:**
  - Added [`docs/architecture/access-and-embedding-sync.md`](../architecture/access-and-embedding-sync.md) and [`plan_v1_044_addons_a1_a2.md`](../plans/completed/plan_v1_044_addons_a1_a2.md).
  - **A1:** Migration `0008_v2_tag_sync_and_access.sql`, `wikime_db.tags`, `KnowledgeTagSyncRepository`, live `workspace_members` enforcement in `_V2_ACTIVE_CHUNK_WHERE`, `QdrantVectorStore.set_item_payload` + `tags` hint filter, `TagVectorSyncWorker`, `V2HybridRetriever` PG `required_tags` re-verification, `PUT /api/v1/memories/{item_id}/tags`, and `TagSync` + API tests.
  - **A2:** `EmbeddingFingerprint`, migration `0009_v2_embedding_generations.sql`, `embedding_fingerprint_from_settings`, `V2BuildArtifactBuilder` / `LegacyBackfillRunner` fingerprint recording, fail-closed `EmbeddingCompatibilityError` guard in `V2HybridRetriever` / `V2RagPipeline`, resumable `ReembedGenerationRunner`, and PG18/Qdrant compatibility + re-embed tests.
- **Verification:**
  - `wikime-db`: `164 passed` (PG 18) + `test_v2_tag_sync_and_access.py` `4 passed` after final lint edit
  - `wikime-backend`: `163 passed` (PG 18) + `test_v2_tag_api.py` `3 passed`
  - `wikime-ai`: `536 passed, 3 xfailed` (PG 18 + Qdrant) + `test_v2_tag_sync.py` `5 passed`
  - `ruff check` & `python -m compileall`: clean
