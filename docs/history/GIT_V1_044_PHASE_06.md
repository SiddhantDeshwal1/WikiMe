# GIT Summary: `[V1_044]` Phase 6 — Crash-Safe Staged Indexing, Atomic Activation, Source Deletion & Citation Rechecks

- **Task ID & Title:** `[V1_044]` Sequential Implementation of WikiMe's Text Knowledge Layer (`Phase 6`)
- **Branch:** `main` (local phased commit; not pushed to `origin/main`)
- **Changes Summary:**
  - **Stage 6.1 (`P06.S1.T1`–`P06.S1.GATE`):**
    - Extended `wikime_db.vector_store` (`make_v2_build_point_id`, `BuildAwareVectorIndex`, finite vector guards, `build_id` / `source_revision_id` filters/payloads) & `wikime_db/__init__.py`; added `test_vector_store_builds.py` verified against disposable `qdrant/qdrant:latest`.
    - Added `services/wikime-ai/app/publication/v2_builder.py` (`V2BuildArtifactBuilder`, `extract_chunk_identifiers`) for idempotent build creation, separate contextual/summary `passage` embedding validation, inactive `BUILDING` PG/Qdrant staging, interrupted-write recovery, and build completeness checks before `VALIDATED`; added `test_v2_build_pipeline.py`.
  - **Stage 6.2 (`P06.S2.T1`–`P06.S2.GATE`):**
    - Extended `wikime_db.repositories.evidence` with `KnowledgeRevisionConflictError`, `get_workspace_knowledge_revision`, short advisory-locked `atomic_activate_version_and_build`, `list_orphaned_or_superseded_builds`, and `mark_build_failed`; added PG 18 `test_v2_atomic_activation.py`.
    - Added `services/wikime-ai/app/publication/v2_publisher.py` (`V2PublicationCoordinator` keeping model/embedding calls outside locks, stopping activation on concurrent drift with bounded 3-attempt rechecks, promoting Qdrant build status post-commit, and scheduling/running reconciliation); added full fault-injection tests in `test_v2_publication_fault_injection.py`.
  - **Stage 6.3 (`P06.S3.T1`–`P06.S3.GATE`):**
    - Extended `wikime_db.repositories.evidence` with `list_source_revision_references`, `delete_source_revision_everywhere`, and `revoke_memory_and_prune_unreferenced_sources`; added PG 18 `test_v2_source_deletion_retention.py`.
    - Extended `wikime-backend/app/knowledge/{schemas,service,router}.py` with `DELETE /api/v1/sources/{source_revision_id}` (confirmation-gated across affected memories), shared-source retention on memory deletion, deleted-source guards, and `app/chat/router.py` dynamic citation deletion/auth rechecks; added `test_v2_deletion_and_citations.py`.
    - Updated `docs/AI_PLAN.md`, `plan_v1_044_text_knowledge_layer.md`, `docs/PROGRESS.md`, `SPRINT.md`, `services/wikime-{db,backend,ai}/docs/*`, and `docs/history/ai-implementation/phase_06_publication_indexing.md`.
- **Verification:**
  - `wikime-db` (disposable PG 18 + Qdrant): `129 passed in 57.11s`
  - `wikime-backend` (disposable PG 18 + Qdrant): `126 passed in 45.05s`
  - `wikime-ai`: `358 passed, 3 xfailed in 29.62s`
  - `ruff check` + root governance (`AGENTS.md`/`GEMINI.md`, `validate-oci-secrets-map.py`, `git diff --check`): clean
