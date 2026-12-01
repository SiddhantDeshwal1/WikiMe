# WikiMe Database Layer Roadmap & Implementation Checklists

This roadmap defines the implementation phases, actionable task checklists, and verification criteria for `wikime-db`. The tasks are extracted directly from `PHASE_01` (Database Layer Foundation & Vector Schemas) and `PHASE_10` (PostgreSQL Schemas & Multi-Tenant RBAC) of the master roadmap, with cross-references to `PHASE_04` (Conflict Resolution) and `PHASE_09` (Semantic Query Cache).

---

## 1. Phase 01: Database Layer & Parent-Child Vector Store Foundation (`PHASE_01`)

### Overview & Scope
Establishes the core data repository interfaces, vector store adapters, multi-tenant isolation filters (`user_id`), the Parent-Child (Small-to-Big) multi-vector storage schema, and fast metadata lookup indexes for URL idempotency and dead-letter failure logging.

### Implementation Checklist
- [ ] **Step 1.1 [STEP_01_01]**: Define the abstract `VectorStore` repository interface (`upsert`, `search`, `delete`, `query_by_metadata`).
- [ ] **Step 1.2 [STEP_01_02]**: Implement the `QdrantAdapter` supporting cosine distance metric, 1536-dimensional embeddings (`text-embedding-3-small`), and HNSW indexing (`m=16, ef_construct=100`).
- [ ] **Step 1.3 [STEP_01_03]**: Implement the Parent-Child vector storage schema:
  - Summary Vector (`vector_role: "summary"`) carrying the authoritative document payload (`title`, `summary`, `key_entities`, `primary_topic`, `raw_context`, `hyde_questions`).
  - Chunk Child Vectors (`vector_role: "chunk"`) carrying `chunk_index`, `chunk_text`, and linking metadata.
  - HyDE Child Vectors (`vector_role: "hyde"`) carrying `question` and linking metadata.
- [ ] **Step 1.4 [STEP_01_04]**: Implement strict multi-tenant metadata filtering ensuring all queries enforce `user_id` and document status (`INDEXED` vs `SCRAPE_FAILED`).
- [ ] **Step 1.5 [STEP_01_05]**: Build rapid metadata lookup indexes on `canonical_url` + `user_id` for instantaneous upstream idempotency checks.
- [ ] **Step 1.6 [STEP_01_06]**: Write automated test suites validating multi-vector upsert, parent payload retrieval by `item_id`, idempotency queries, and hard-delete purges.

### Definition of Done
A standalone, fully tested database package capable of persisting child vectors linked by `item_id`, querying parent payloads without relational database round-trips, enforcing strict tenant isolation, and validating URL indexing state in sub-50ms.

---

## 2. Phase 10: Multi-Tenant RBAC & PostgreSQL Schemas (`PHASE_10`)

### Overview & Scope
Scales WikiMe into an enterprise collaborative second brain. Introduces 4-tier tenancy (Organization $\rightarrow$ Workspace $\rightarrow$ Collection $\rightarrow$ Memory), granular role-based access control (`OWNER`, `ADMIN`, `EDITOR`, `VIEWER`), engine-level vector ACL filtering, and an immutable cryptographic audit logging engine.

### Implementation Checklist
- [ ] **Step 10.1 [STEP_10_01]**: Implement PostgreSQL Relational Schema for `organizations`, `workspaces`, `users`, `workspace_members`, `items`, and `audit_logs` using Alembic migrations.
- [ ] **Step 10.2 [STEP_10_02]**: Extend Vector Database schemas (Qdrant) with mandatory ACL attributes (`org_id`, `workspace_id`, `collection_id`, `owner_id`, `access_level`, `allowed_roles`).
- [ ] **Step 10.3 [STEP_10_03]**: Implement filter builder utilities (`build_tenant_acl_filter`) dynamically injecting unforgeable ACL filters into all vector similarity search queries based on verified JWT token claims.
- [ ] **Step 10.4 [STEP_10_04]**: Enforce RBAC permission matrix at the repository layer: restrict `VIEWER` to read-only retrieval, require `EDITOR`/`OWNER` for ingestion and mutations, and restrict workspace administration to `ADMIN`/`OWNER`.
- [ ] **Step 10.5 [STEP_10_05]**: Implement Immutable Cryptographic Audit Logging Engine:
  - Asynchronous event consumer recording security and data events.
  - Computes tamper-evident SHA-256 hash-chained records linking each entry to `prev_hash`.
  - Database trigger enforcing strict immutability (blocking `UPDATE` and `DELETE` on `audit_logs`).
- [ ] **Step 10.6 [STEP_10_06]**: Execute multi-tenant penetration tests verifying zero cross-organization or cross-workspace vector bleed across all retrieval flows.

### Definition of Done
A hardened enterprise database layer where organizations can create collaborative workspaces with granular RBAC permissions, vector queries are cryptographically restricted to authorized members, and all activities are preserved in a tamper-evident audit ledger.

---

## 3. Cross-Phase Database Sub-Tasks

### 3.1 Pre-Commit Conflict Resolution Support (`PHASE_04` / `V1_002`)
- [ ] Define relational `conflicts` table schema for tracking staged items and resolution actions (`OVERWRITE_OLD`, `STORE_DUPLICATE`, `SYNTHESIZE_MERGE`, `DISCARD_NEW`).
- [ ] Support vector status flag `status: "PENDING_CONFLICT_RESOLUTION"` and conflict payload schema (`conflict_type`, `conflicting_item_id`, `similarity_score`, `prompt`).
- [ ] Implement conflict triage repository methods:
  - `get_pending_conflicts(workspace_id, user_id)`
  - `resolve_conflict(conflict_id, action, resolution_payload)`

### 3.2 Semantic Query Cache & Invalidation (`PHASE_09` / `V1_004`)
- [ ] Initialize Redis RediSearch Semantic Query Cache index (`idx:semantic_cache`) with HNSW index on 1536-dimensional query vectors.
- [ ] Implement cosine distance probe ($D \le 0.05$ threshold) returning cached responses in <15ms.
- [ ] Implement $O(1)$ Reverse Dependency Invalidation Engine (`ebrain:cache:dep:{user_id}:{item_id}`) linking memory items to cached query entries for instant invalidation upon memory mutation or deletion.

---

## 4. Test Verification & Quality Gates

| Verification Suite | Target Component | Success Criteria |
| :--- | :--- | :--- |
| **Unit Tests** | `wikime_db.vector.filters` | Generates expected Qdrant `must` and `should` filter trees across all role permutations. |
| **Integration Tests** | `wikime_db.vector.ParentChildStore` | Persists 1 summary + $N$ chunks + 3 HyDE vectors; verifies deduplicated search retrieves parent payload. |
| **Idempotency Benchmark** | `wikime_db.vector.idempotency` | Queries `canonical_url` + `user_id` in < 25ms under 50 concurrent requests. |
| **Audit Ledger Verification** | `wikime_db.postgres.audit_logs` | SHA-256 chain validates from genesis to row $N$; triggers throw exceptions on `UPDATE`/`DELETE`. |
| **Security Bleed Audit** | Multi-tenant search execution | Queries from User B in Workspace 2 return zero vector hits belonging to Workspace 1. |
