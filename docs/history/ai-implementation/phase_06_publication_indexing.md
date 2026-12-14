# `[V1_044]` Phase 6 Execution Evidence — Crash-Safe Publication and Derived Indexing

**Task ID:** `V1_044`  
**Phase:** Phase 6 (`P06.S1.T1` – `P06.S3.GATE`)  
**Branch:** `main` (local commits per phase; push deferred until all phases complete)  
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 6.1 — Build Artifacts and Embedding Persistence (`P06.S1.T1` – `P06.S1.GATE`)

- **Qdrant Build Isolation & Validation (`wikime-db`):**
  - Updated [`services/wikime-db/wikime_db/vector_store.py`](../../../services/wikime-db/wikime_db/vector_store.py) & [`__init__.py`](../../../services/wikime-db/wikime_db/__init__.py):
    - Added `make_v2_build_point_id(build_id, vector_role, source_revision_id, chunk_identity)` deriving deterministic UUIDv5 point IDs per build generation and manifest.
    - Added `bool` & `math.isfinite` (`NaN`/`+Inf`/`-Inf`) vector guards in `validate_vector_dimension`.
    - Extended `VectorPoint`, `PAYLOAD_INDEX_FIELDS`, `build_tenant_filter`, and `search` additively with `build_id` and `source_revision_id` filters while keeping default `status="INDEXED"`.
    - Added `@runtime_checkable class BuildAwareVectorIndex(VectorIndex, Protocol)` and implemented `set_build_points_status`, `count_build_points`, `retrieve_points_by_ids`, and `delete_build_vectors`.
  - Tests: [`services/wikime-db/tests/test_vector_store_builds.py`](../../../services/wikime-db/tests/test_vector_store_builds.py) (`4 passed` against real `docker.io/qdrant/qdrant:latest` and in-process fake).
- **V2 Build Artifact Builder & Validator (`wikime-ai`):**
  - Created [`services/wikime-ai/app/publication/v2_builder.py`](../../../services/wikime-ai/app/publication/v2_builder.py) (`V2BuildArtifactBuilder`, `extract_chunk_identifiers`, `BuildValidationError`, `V2BuildStageResult`, `EmbeddedBuildVectors`):
    - Idempotent `get_or_create_build` for `(item_id, item_version_id, manifest.manifest_fingerprint)` with expected summary/chunk/identifier counts.
    - Separate contextual `retrieval_text` vs summary `passage` embedding batches (`<= 32`) blocking cardinality mismatch, dimension mismatch, or non-finite values prior to PG/Qdrant staging.
    - Inactive build staging (`status="BUILDING"` in Qdrant and build-scoped `knowledge_chunks` / `knowledge_chunk_identifiers` in PG) with resumable interrupted-write recovery and completeness verification (`BUILDING -> VALIDATED`, or `FAILED` on discrepancy).
  - Tests: [`services/wikime-ai/tests/test_v2_build_pipeline.py`](../../../services/wikime-ai/tests/test_v2_build_pipeline.py) (`20 passed`).
- **Stage 6.1 Gate:** Real disposable Qdrant + PG 18 (`wikime-db`: `121 passed`; `wikime-ai/tests/test_v2_build_pipeline.py`: `20 passed`).

---

## Stage 6.2 — Activation Without Long Database Locks (`P06.S2.T1` – `P06.S2.GATE`)

- **Atomic Revision-Checked Activation (`wikime-db`):**
  - Added `KnowledgeRevisionConflictError`, `get_workspace_knowledge_revision`, `atomic_activate_version_and_build`, `list_orphaned_or_superseded_builds`, and `mark_build_failed` to [`services/wikime-db/wikime_db/repositories/evidence.py`](../../../services/wikime-db/wikime_db/repositories/evidence.py) (exported in [`repositories/__init__.py`](../../../services/wikime-db/wikime_db/repositories/__init__.py)).
  - Short advisory-locked transaction verifies `workspaces.knowledge_revision`, `review_revision`, `source_revision_id`, `prior_version_id`, `prior_build_id`, build `state == 'VALIDATED'`, and active source integrity before atomically switching pointers and bumping revisions.
  - Tests: [`services/wikime-db/tests/test_v2_atomic_activation.py`](../../../services/wikime-db/tests/test_v2_atomic_activation.py) (`4 passed`).
- **Lock-Free Coordinator & Fault-Injection Suite (`wikime-ai`):**
  - Created [`services/wikime-ai/app/publication/v2_publisher.py`](../../../services/wikime-ai/app/publication/v2_publisher.py) (exported via [`publication/__init__.py`](../../../services/wikime-ai/app/publication/__init__.py)): `V2PublicationCoordinator`, `V2PublicationRequest`, `V2PublicationResult`, `V2ReconciliationReport`.
  - Runs embeddings and pre-lock rechecks outside DB transactions/locks; halts activation cleanly on concurrent drift and queues bounded 3-attempt rechecks; schedules 3-attempt `REBUILD_VECTORS` on Qdrant promotion or cleanup faults; reconciles orphaned/superseded builds cleanly.
  - Tests: [`services/wikime-ai/tests/test_v2_publication_fault_injection.py`](../../../services/wikime-ai/tests/test_v2_publication_fault_injection.py) (`8 passed`, covering `pre-upsert`, `partial-upsert`, `post-validation`, `pre-activation`, `post-activation`, and `cleanup-failure` boundaries).
- **Stage 6.2 Gate:** `125 passed` (`wikime-db` on PG 18 + Qdrant) and `28 passed` (`wikime-ai` Stage 6.1+6.2).

---

## Stage 6.3 — Deletion and Correction Propagation (`P06.S3.T1` – `P06.S3.GATE`)

- **Source Retention & Propagation (`wikime-db`):**
  - Added `list_source_revision_references`, `delete_source_revision_everywhere`, and `revoke_memory_and_prune_unreferenced_sources` in [`evidence.py`](../../../services/wikime-db/wikime_db/repositories/evidence.py), verified by [`test_v2_source_deletion_retention.py`](../../../services/wikime-db/tests/test_v2_source_deletion_retention.py) (`4 passed`).
- **Confirmation-Gated Source Removal & Historical Citation Rechecks (`wikime-backend`):**
  - Updated [`schemas.py`](../../../services/wikime-backend/app/knowledge/schemas.py), [`service.py`](../../../services/wikime-backend/app/knowledge/service.py), [`router.py`](../../../services/wikime-backend/app/knowledge/router.py), and [`chat/router.py`](../../../services/wikime-backend/app/chat/router.py):
    - Added `DELETE /api/v1/sources/{source_revision_id}` (`409 SOURCE_DELETE_CONFIRMATION_REQUIRED` when `confirm=false` listing referencing memories; revokes source/assertions/builds, bumps `knowledge_revision`, and purges/queues Qdrant cleanup when `confirm=true`).
    - Integrated shared-source retention (`revoke_memory_and_prune_unreferenced_sources`) and resilient Qdrant fallback (`REBUILD_VECTORS`) into `delete_memory`, plus deleted-source access guards across `get_memory`, `get_download_source`, and `_load_draft_with_context`.
    - Dynamically rechecked saved conversation citations (`get_conversation` and SSE replay) to strip inaccessible source previews (`source_unavailable=True`) while keeping saved assistant answer text and conversation deletion intact.
  - Tests: [`services/wikime-backend/tests/test_v2_deletion_and_citations.py`](../../../services/wikime-backend/tests/test_v2_deletion_and_citations.py) (`5 passed`).

### Full Cross-Service Stage 6.3 Gate Verification
- `wikime-db` (disposable PG 18 + Qdrant, removed afterward): **`129 passed in 57.11s`**
- `wikime-backend` (disposable PG 18 + Qdrant, removed afterward): **`126 passed in 45.05s`**
- `wikime-ai`: **`358 passed, 3 xfailed in 29.62s`**
- `ruff check` on `wikime-db` + all new/updated Phase 6 Python files: **`All checks passed!`**
- Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, and `git diff --check` clean.
