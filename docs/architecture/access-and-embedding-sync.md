# Access, Tag and Embedding-Generation Synchronization Contract (`V1_044` A1/A2)

## 1. Ownership

| Concern | Canonical owner | Qdrant role |
| --- | --- | --- |
| Authorization (workspace/user scope, `workspace_members` membership, item/source lifecycle, deletion) | PostgreSQL, evaluated at query time | Pre-filter hint only; never grants access |
| Editable topic tags (`knowledge_item_tags`, monotonic `tag_revision`) | PostgreSQL | Mirrored payload `tags` + `tag_revision` as a retrieval hint |
| Embedding configuration of an index generation | `knowledge_index_builds.embedding_fingerprint` (+ manifest) | Vectors only |

Tags are **descriptive**: they narrow results when a caller supplies a tag filter, but are never an authorization input. Authorization is never expressed through tags or Qdrant payload.

## 2. A1 — Tag and access rules

1. A tag edit runs in one PG transaction: replace the normalized tag set, bump `tag_revision`, upsert one pending `knowledge_vector_sync_jobs` row per item (idempotent on `(item_id)`; a newer edit raises `target_revision`).
2. The sync worker reads the **current** canonical tags/revision (never the snapshot in the job), patches the active build's Qdrant payload, and marks the job done only if the revision it applied is still current; otherwise it re-queues. Delayed, duplicated, or replayed jobs therefore converge on the latest revision. Failures retry with bounded attempts and keep `last_error`.
3. Retrieval: a tag filter may be pushed to Qdrant as a hint, but every candidate is re-verified in PostgreSQL against canonical tags. A stale vector payload can neither admit a chunk whose tags no longer match nor hide authorization failures.
4. Access is checked in PostgreSQL on every evidence lookup: tenant columns match, the user is still a `workspace_members` row for the workspace, item is `INDEXED` and not deleted, the source revision is not deleted, and the build is the active one for the current version. Membership revocation is effective immediately, independent of any vector update.

## 3. A2 — Embedding fingerprint and generations

1. `EmbeddingFingerprint` = provider, model (and version string), dimension, passage input type, query input type, normalization. `generation_fingerprint` = SHA-256 of the canonical JSON.
2. Every build stores the fingerprint in `manifest_json["embedding"]` and `knowledge_index_builds.embedding_fingerprint`.
3. Before a dense search the retriever compares the current query-embedding configuration with the fingerprints of the active builds in scope. Any mismatch (including a missing fingerprint) raises `EmbeddingCompatibilityError`; the pipeline surfaces a typed retrieval failure. The system does not silently fall back to lexical-only results to hide an incompatible index.
4. Re-embedding creates a **separate** build for the same item version/source revision, reusing stored exact chunk text, in bounded batches with a resumable checkpoint (deterministic point IDs prevent duplicates). Before activation it validates chunk/vector coverage, dimensions, and a development-set retrieval-quality check. The prior compatible build stays until a later cleanup. Rollback only reactivates a build whose source revision is still current and not deleted (existing `rollback_build_safely` rules), so corrections and deletions remain authoritative.
