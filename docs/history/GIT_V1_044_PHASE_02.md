# GIT Summary: `[V1_044]` Phase 2 — Authoritative V2 Storage, Migrations, Repositories & Exact Hashing

- **Task ID & Title:** `[V1_044]` Sequential Implementation of WikiMe's Text Knowledge Layer (`Phase 2`)
- **Branch:** `main` (local phased commit; not pushed to `origin/main`)
- **Changes Summary:**
  - **Stage 2.1 (`P02.S1.T1`–`P02.S1.GATE`):**
    - Added forward-only idempotent migration `services/wikime-db/migrations/0007_v2_source_evidence_and_builds.sql` creating `knowledge_source_revisions`, `memory_version_sources`, `knowledge_blocks`, `knowledge_assertions`, `assertion_evidence`, `assertion_relationships`, `memory_version_assertions`, `knowledge_index_builds`, `knowledge_chunks`, and `knowledge_chunk_identifiers`, plus GIN/identifier indexes and additive columns on `items`, `workspaces`, `ingest_drafts`, and `knowledge_jobs` without altering `0001`–`0006` or breaking baseline `memory_chunks`.
    - Synced `services/wikime-db/schemas/schema.sql`, `services/wikime-db/docs/SCHEMAS_AND_DDL.md`, `services/wikime-db/docs/ARCHITECTURE.md`, and `services/wikime-db/README.md`.
    - Expanded `services/wikime-db/tests/test_migrations.py` verifying idempotency, checksum stability, tenant FK enforcement, build coexistence, and lexical/identifier indexing.
  - **Stage 2.2 (`P02.S2.T1`–`P02.S2.GATE`):**
    - Added `services/wikime-db/wikime_db/repositories/evidence.py` (`KnowledgeEvidenceRepository`, `BUILD_STATE_TRANSITIONS`, `ImmutableSourceRevisionError`, `InvalidBuildTransitionError`, `UnsafeBuildRollbackError`) enforcing explicit `workspace_id`/`user_id` scoping, deletion checks, single-assertion supersession, build transitions, atomic activation, and safe rollback.
    - Extended `services/wikime-db/wikime_db/repositories/ingest.py` with revision-aware `create_draft`, `attach_source_revision`, `transition_status`, and `save_analysis_result` rejecting stale `source_revision_id` / `review_revision` updates.
    - Added shared `services/wikime-db/wikime_db/hashing.py` (`compute_exact_source_sha256`, `compute_approx_fingerprint`) and reused it in `services/wikime-backend/app/knowledge/storage.py`, `services/wikime-ai/app/conflicts/rules.py`, and `services/wikime-ai/app/worker.py`.
    - Added `services/wikime-db/tests/test_evidence_repository.py` and `services/wikime-db/tests/test_hashing_and_revisions.py`.
- **Verification:**
  - `wikime-db`: `107 passed in 30.47s` + `ruff check services/wikime-db` (`All checks passed!`)
  - `wikime-backend`: `111 passed in 29.96s` (disposable PG 18)
  - `wikime-ai`: `178 passed, 4 xfailed in 12.01s` (disposable PG 18)
  - Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, `git diff --check`
