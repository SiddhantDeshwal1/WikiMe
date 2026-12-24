# Plan: `V1_044` Add-Ons A1 (Access & Tag Sync) and A2 (Embedding Compatibility & Rebuild)

Current execution plans: [assistant rebuild](../ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md) and [ingestion rebuild](../ongoing/plan_v1_053_ingestion_rebuild.md) (superseding [archived master](../completed/plan_v1_053_master_execution.md)). The original V1_044 checklist and its "Additions to complete before final acceptance" remain in Git history. A3 is already done (Phase 12). BM25, quantization, and prompt-prefix caching stay deferred measured experiments (no evidence yet); semantic answer caching stays out of scope.

**Execution rules:** local commits on `main` only, no push; `KNOWLEDGE_ACCURACY_V2_ENABLED=False` untouched; PG 18 + Qdrant ephemeral containers only; forward-only migrations `0008` (A1) and `0009` (A2).

**Protocol-9 note:** the Phase 12 held-out run happened before A1/A2. Both add-ons change retrieval scoping/guards, so after they land, the Phase 12 gates (`P12.S2.T1`/`GATE`) must be re-run under a documented re-evaluation strategy (the 150-question set is already consumed). This is flagged to the user, not silently redone.

## Phase A0 — Design contract
- [x] A0.1 Write `docs/architecture/access-and-embedding-sync.md`: PG canonical owner of tags and membership/access; descriptive tags (`knowledge_item_tags`) vs authorization (tenant scope + `workspace_members` + item/source lifecycle); Qdrant payload = non-authoritative hint; convergence rule (sync job applies *current* canonical revision, never the job's snapshot); embedding fingerprint contract.

## Phase A1 — Access and tag synchronization (migration `0008`)
- [x] A1.1 Migration `0008_v2_tag_sync_and_access.sql`: `knowledge_item_tags` (tenant-scoped, `tag_revision` monotonic, normalized tags) + `knowledge_vector_sync_jobs` (idempotent per item, `target_revision`, attempts, state, last_error).
- [x] A1.2 Repository: `set_item_tags` (atomic revision bump + enqueue sync job), `get_item_tags`, `claim_vector_sync_jobs`, `complete/fail_vector_sync_job`, tag-filter support in scoped retrieval (PG authoritative).
- [x] A1.3 Access: add live `workspace_members` membership check to `_V2_ACTIVE_CHUNK_WHERE` so revocation is immediate regardless of vector state.
- [x] A1.4 AI sync worker: reconcile Qdrant payload (`tags`, `tag_revision`) for the active build; replay/delay safe (reads current canonical revision); bounded retries.
- [x] A1.5 Retrieval: optional tag filter pushed to Qdrant as hint and *re-verified in PG*; stale payloads can never admit chunks.
- [x] A1.6 Backend: `PUT /api/v1/memories/{item_id}/tags` (auth, tenant scoped) — minimal API to exercise edits.
- [x] A1.GATE Tests on PG 18: tag edit changes filter results; stale Qdrant payload cannot disclose revoked/cross-workspace content; delayed/replayed/duplicate jobs converge; revocation immediate.

## Phase A2 — Embedding compatibility and rebuild (migration `0009`)
- [x] A2.1 `EmbeddingFingerprint` contract (provider, model/version, dimension, passage/query input types, normalization) + deterministic `generation_fingerprint`; migration `0009_v2_embedding_generations.sql` adds `embedding_fingerprint`, `generation_label` to `knowledge_index_builds`.
- [x] A2.2 Builder records fingerprint in manifest + column for every new build (and legacy backfill builds).
- [x] A2.3 Query-time fail-closed guard: V2 retriever rejects dense search when query embedding config ≠ active build fingerprint (model, dimension, input types); typed error surfaced as `RETRIEVAL_FAILED`; lexical route not used to mask a mismatch.
- [x] A2.4 `ReembedGenerationRunner`: separate generation from existing exact chunk text, bounded batches, resumable checkpoints, no duplicates; validate coverage, dimensions, and dev-set retrieval-quality hook before activation; prior compatible build retained; rollback refuses superseded/deleted source revisions.
- [x] A2.GATE Tests on PG 18 + Qdrant: model/dimension mismatch fails closed; interrupted rebuild resumes without duplicates; activation/rollback preserve source revision + access checks.

## Phase A9 — Close-out
- [x] A9.1 Full DB/backend/AI/web suites, ruff, compileall, secrets-map check, `AGENTS.md`==`GEMINI.md`.
- [x] A9.2 Update the then-current V1_044 execution plan (A1/A2), service ARCHITECTURE docs, `docs/PROGRESS.md`, `SPRINT.md`, `docs/history/GIT_V1_044_ADDONS.md`, `docs/history/ai-implementation/addons_a1_a2.md`; note re-evaluation requirement.
- [x] A9.3 Commit locally; ask user about push and the held-out re-evaluation strategy / unanswerable-abstention blocker.
