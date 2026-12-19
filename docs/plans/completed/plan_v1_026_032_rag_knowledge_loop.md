# Execution Plan: `V1_026`–`V1_032` (linked `V1_002`) — End-to-End RAG Knowledge Loop

## Architecture & Low-Level Design Contracts (InterviewReady LLD Applied)

Every subsystem follows explicit SOLID & InterviewReady LLD boundaries:
- **Dependency Inversion & Interface Segregation (`wikime_db`, `wikime-ai`):** Core pipelines depend on narrow `Protocol` interfaces (`VectorIndex`, `ModelProvider`, `DocumentExtractor`, `JobStore`), never concrete transport/DB clients.
- **Strategy + Factory:**
  - `ExtractorFactory` selects `TextMarkdownExtractor`, `PdfExtractor`, or `DocxExtractor` by verified magic-byte/MIME type (never trusting filename/browser header).
  - `ConflictActionStrategy` (`KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE`, `DISCARD_NEW`) encapsulates state transitions behind a uniform `ConflictResolver` interface.
  - `ModelRoleConfig` decouples `STRUCTURE_MODEL`, `CONFLICT_MODEL`, `ANSWER_MODEL`, `EMBEDDING_MODEL`, `RERANK_MODEL`.
- **Rule Engine & State Machine:**
  - Similarity thresholds (`<0.80`, `0.80..0.90`, `>=0.90`, `EXACT_HASH_DUPLICATE`) evaluated by a pure deterministic `OverlapRuleEngine` separated from LLM claim evaluation.
  - `ingest_drafts.status` follows strict state transitions: `QUEUED -> EXTRACTING -> ANALYZING -> AWAITING_REVIEW -> INDEXING -> INDEXED` (plus `DISCARDED`, `FAILED`).
- **Keyed Causal Ordering & Lease Recovery:**
  - `knowledge_jobs` claims via `FOR UPDATE SKIP LOCKED` with lease + heartbeat.
  - Publication (`confirm` & `PUBLISH_MEMORY`) acquires `pg_advisory_xact_lock(hashtextextended(workspace_id || ':' || user_id, 0))` to serialize per-workspace/user writes without blocking other tenants.

---

## Shared Contracts (Authoritative Across All 8 Subagents)

### 1. Canonical PostgreSQL Tables (`0004_knowledge_ingestion_and_recall.sql`)
- `items` (extended via `ADD COLUMN IF NOT EXISTS`): `id UUID PK`, `user_id UUID`, `org_id UUID`, `workspace_id UUID`, `canonical_url TEXT`, `title TEXT`, `status TEXT`, `summary TEXT`, `source_kind TEXT`, `lifecycle_status TEXT` (`DRAFT|AWAITING_REVIEW|INDEXING|INDEXED|DISCARDED|SUPERSEDED|DELETED|FAILED`), `current_version_id UUID`, `normalized_content_hash TEXT`, `created_at`, `updated_at`, `deleted_at`.
- `item_versions`: `id UUID PK`, `item_id UUID`, `workspace_id UUID`, `user_id UUID`, `version_number INTEGER`, `title TEXT`, `summary TEXT`, `topics JSONB`, `entities JSONB`, `claims JSONB`, `extracted_text TEXT`, `normalized_content_hash TEXT`, `model_metadata JSONB`, `status TEXT`, `created_from_version_id UUID`, `created_at`, `approved_at`, `indexed_at`.
- `ingest_drafts`: `id UUID PK`, `workspace_id UUID`, `user_id UUID`, `item_id UUID`, `item_version_id UUID`, `status TEXT` (`QUEUED|EXTRACTING|ANALYZING|AWAITING_REVIEW|INDEXING|INDEXED|DISCARDED|FAILED`), `review_revision INTEGER`, `raw_text_input TEXT`, `proposed_title TEXT`, `proposed_summary TEXT`, `proposed_topics JSONB`, `proposed_entities JSONB`, `proposed_claims JSONB`, `warnings JSONB`, `analyzed_at TIMESTAMPTZ`, `failure_stage TEXT`, `failure_code TEXT`, `failure_message TEXT`, `retryable BOOLEAN`, `expires_at TIMESTAMPTZ`, `created_at`, `updated_at`.
- `upload_sources`: `id UUID PK`, `ingest_id UUID`, `item_id UUID`, `item_version_id UUID`, `workspace_id UUID`, `user_id UUID`, `source_kind TEXT` (`pasted_text|file`), `original_filename TEXT`, `declared_mime TEXT`, `detected_mime TEXT`, `byte_size BIGINT`, `sha256_hash TEXT`, `storage_key TEXT`, `page_count INTEGER`, `char_count INTEGER`, `extraction_status TEXT`, `extraction_error_code TEXT`, `extraction_error_message TEXT`, `extraction_metadata JSONB`, `expires_at TIMESTAMPTZ`, `deleted_at TIMESTAMPTZ`, `created_at`.
- `memory_chunks`: `id UUID PK`, `item_id UUID`, `item_version_id UUID`, `workspace_id UUID`, `user_id UUID`, `upload_source_id UUID`, `source_filename TEXT`, `chunk_index INTEGER`, `page_number INTEGER`, `section_heading TEXT`, `paragraph_start INTEGER`, `paragraph_end INTEGER`, `char_start INTEGER`, `char_end INTEGER`, `token_count INTEGER`, `chunk_text TEXT`, `tsv TSVECTOR GENERATED ALWAYS AS (...) STORED`, `qdrant_point_id UUID`, `created_at`.
- `knowledge_jobs`: `id UUID PK`, `ingest_id UUID`, `workspace_id UUID`, `user_id UUID`, `job_type TEXT` (`PROCESS_UPLOAD|PUBLISH_MEMORY|REBUILD_VECTORS|CLEANUP_EXPIRED_DRAFTS`), `status TEXT` (`queued|running|completed|failed|dead_letter|cancelled`), `target_revision INTEGER`, `attempt_count INTEGER`, `max_attempts INTEGER`, `claim_owner TEXT`, `claimed_at TIMESTAMPTZ`, `lease_expires_at TIMESTAMPTZ`, `heartbeat_at TIMESTAMPTZ`, `next_attempt_at TIMESTAMPTZ`, `last_stage TEXT`, `last_error_code TEXT`, `last_error_message TEXT`, `retryable BOOLEAN`, `payload JSONB`, `created_at`, `updated_at`.
- `conflicts`: `id UUID PK`, `ingest_id UUID`, `workspace_id UUID`, `user_id UUID`, `existing_item_id UUID`, `existing_version_id UUID`, `review_revision INTEGER`, `conflict_scope TEXT` (`upload_review|publish_recheck`), `match_kind TEXT`, `similarity_score DOUBLE PRECISION`, `requires_resolution BOOLEAN`, `claim_comparison JSONB`, `resolution_status TEXT` (`PENDING|RESOLVED|SUPERSEDED_BY_EDIT|DISCARDED`), `resolution_action TEXT` (`KEEP_BOTH|REPLACE_EXISTING|MERGE|DISCARD_NEW`), `merged_draft_version_id UUID`, `resolved_at TIMESTAMPTZ`, `created_at`, `updated_at`.
- `conversations`: `id UUID PK`, `workspace_id UUID`, `user_id UUID`, `title TEXT`, `last_message_at TIMESTAMPTZ`, `created_at`, `updated_at`, `deleted_at TIMESTAMPTZ`.
- `conversation_messages`: `id UUID PK`, `conversation_id UUID`, `workspace_id UUID`, `user_id UUID`, `role TEXT`, `content TEXT`, `status TEXT`, `citations JSONB`, `retrieval_metadata JSONB`, `client_request_id TEXT`, `created_at`, `completed_at`.
- `api_idempotency_keys`: `id UUID PK`, `user_id UUID`, `workspace_id UUID`, `scope TEXT`, `idempotency_key TEXT`, `request_hash TEXT`, `response_status INTEGER`, `response_body JSONB`, `expires_at TIMESTAMPTZ`, `created_at`.

### 2. `wikime-backend` Public `/api/v1` Endpoints & DTOs
- `POST /api/v1/ingest` (multipart `text`, `files[]` OR json `{ text }`) -> `202` `{ ingest_id, job_id, status: "QUEUED", review_revision: 1, message: "Upload received—processing." }`
- `GET /api/v1/ingest` (`?status=active|failed|all`) -> `{ items: IngestDraftDTO[] }`
- `GET /api/v1/ingest/{ingest_id}` -> `IngestDraftDTO` (`ingest_id`, `status`, `review_revision`, `title`, `summary`, `topics`, `entities`, `claims`, `sources[]`, `extracted_text_preview`, `warnings[]`, `conflicts[]`, `failure`, `created_at`, `updated_at`)
- `PATCH /api/v1/ingest/{ingest_id}` `{ review_revision, title?, summary? }` -> `200` updated `IngestDraftDTO` (or `409` with `latest_draft`)
- `POST /api/v1/ingest/{ingest_id}/confirm` `{ review_revision, title?, summary?, resolutions?: [{ conflict_id, action }] }` -> `202` `IngestDraftDTO` (`status: "INDEXING"`) OR `200` (`status: "AWAITING_REVIEW"` if `MERGE` produced merged draft, or `"DISCARDED"` if `DISCARD_NEW`) OR `409` (stale `review_revision` or newly discovered mandatory conflict with `latest_draft`)
- `POST /api/v1/ingest/{ingest_id}/discard` `{ review_revision? }` -> `200` `{ ingest_id, status: "DISCARDED" }`
- `POST /api/v1/ingest/{ingest_id}/retry` -> `202` `IngestDraftDTO` (`status: "QUEUED"`)
- `GET /api/v1/memories` (`?q=&limit=&offset=`) -> `{ items: MemorySummaryDTO[], total: number }`
- `GET /api/v1/memories/{item_id}` -> `MemoryDetailDTO` (including `sources[]`, `chunks_count`, `version_number`, `topics`, `entities`, `claims`, `extracted_text`)
- `DELETE /api/v1/memories/{item_id}` -> `200` `{ item_id, status: "DELETED" }`
- `GET /api/v1/memories/{item_id}/sources/{source_id}` -> Authenticated `FileResponse` / streaming download (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`)
- `GET /api/v1/search` (`?q=&category=all|memories|chats&limit=20`) -> `{ results: SearchResultDTO[], total: number }`
- `GET /api/v1/conflicts` -> `{ conflicts: ConflictRecordDTO[] }`
- `POST /api/v1/conflicts/{conflict_id}/resolve` `{ action: "KEEP_BOTH"|"REPLACE_EXISTING"|"MERGE"|"DISCARD_NEW", review_revision? }` -> `200` `{ conflict_id, status, ingest_id, draft }`
- `GET /api/v1/dead-reports` (kept backward-compatible returning failed ingest extractions if any, honest empty list `[]` otherwise)
- `POST /api/v1/chat` `{ conversation_id?, query, client_request_id?, temporary?, think_mode? }` -> `text/event-stream` emitting `event: status`, `event: token`, `event: citation`, `event: no_answer`, `event: error`, `event: done`
- `GET /api/v1/conversations`, `GET /api/v1/conversations/{conversation_id}`, `DELETE /api/v1/conversations/{conversation_id}`

### 3. `wikime-ai` Internal HTTP Endpoints (`/internal/v1/*`, header `X-Internal-Service-Token`)
- `GET /healthz` (process + Qdrant/PG optional check; returns `200` when service is up)
- `POST /internal/v1/rag/stream` (authenticated internal RAG pipeline streaming SSE events `status|token|citation|no_answer|error|done`)
- `POST /internal/v1/ingest/recheck` (re-embeds edited/confirming summary, checks Qdrant against memories indexed since `analyzed_at`, runs `CONFLICT_MODEL` if `>= 0.90`)
- `POST /internal/v1/conflicts/merge-draft` (generates merged `title`, `summary`, `topics`, `entities`, `claims`, `merged_text` for review before saving)
- `POST /internal/v1/search/semantic` (optional semantic query embedding + Qdrant vector hits for `/api/v1/search`)

---

## Execution Phases & Checkboxes

### Phase 1: Governance & Documentation Alignment (`V1_026`)
- [x] Register `V1_026`–`V1_032` in `docs/PROGRESS.md` and link `V1_002`
- [x] Load active sprint in `SPRINT.md` and create `plan_v1_026_032_rag_knowledge_loop.md`
- [x] Reconcile platform, DB, AI, Backend, and Web docs around 2,048-dim Nemotron RAG, PG jobs, and review-before-index

### Phase 2: Shared `wikime_db` Package & Migrations (`V1_026`)
- [x] Add `0004_knowledge_ingestion_and_recall.sql` and update `schemas/schema.sql`
- [x] Create installable `wikime_db` package (`pyproject.toml`, repositories, `QdrantStore`, advisory locks)
- [x] Pass `wikime-db` migration & repository tests

### Phase 3: NVIDIA Adapters & Readiness Gate (`V1_027`)
- [x] Implement NVIDIA chat/embeddings/rerank adapters + `enable_thinking=False` structured JSON + 1 repair
- [x] Implement `scripts/check_nvidia_readiness.py` and run live readiness check against NVIDIA API
- [x] Pass mocked provider resilience tests (`429`, `Retry-After`, timeouts, malformed JSON)

### Phase 4: Upload, Extraction, Summarization & Review (`V1_028`)
- [x] Implement `POST /api/v1/ingest` streaming upload & magic-byte validation (`<=5` files, `<=10 MiB`/file, `<=25 MiB` total)
- [x] Implement subprocess-isolated `.txt`/`.md`, `.pdf`, `.docx` extractors & map-reduce summarizer
- [x] Implement threshold rules (`<0.80`, `0.80..0.90`, `>=0.90`, hash duplicate) + claim comparator + review endpoints

### Phase 5: Confirmation, Conflict Resolution & Qdrant Indexing (`V1_029`)
- [x] Implement `POST /ingest/{id}/confirm`, `POST /conflicts/{id}/resolve`, workspace advisory lock, pre-publish recheck, `409` stale checks
- [x] Implement `PUBLISH_MEMORY` worker flow (deterministic UUIDv5 Qdrant upserts, atomic PG swap, superseded cleanup) & 7-day draft cleanup

### Phase 6: Hybrid RAG Recall, Citations, SSE Chat & Conversations (`V1_030`)
- [x] Implement `POST /api/v1/chat` SSE + `wikime-ai` hybrid search (Qdrant + PG FTS + RRF + NVIDIA reranker + PG verification + 8 passages / 8,000-token budget)
- [x] Implement `GET /conversations*`, `GET/DELETE /memories*`, source download, `GET /search`, and evaluation suite

### Phase 7: Fresh Workspace Frontend & Fixture Removal (`V1_031`)
- [x] Remove production fixture imports (`mockAiStream`, `mockHistory`, `MOCK_*`, `INITIAL_MOCK_*`)
- [x] Implement `/upload` + Upload mode + `QuickCaptureBar` unification, `IngestReviewCard`, `useChatStream` (Stop + rAF batching), live drawers/pages, and logout/workspace cache clear
- [x] Pass `pnpm format:check`, `lint`, `typecheck`, `test`, `build`, `test:e2e`

### Phase 8: CI Gates, Podman Deployment, OCI Vault & GitHub Actions (`V1_032`)
- [x] Update `.github/workflows/ci-deploy.yml` (`format:check`, test gates, `wikime-ai` dual-arch build)
- [x] Add `wikime-qdrant` Quadlet, `wikime_uploads_data`, `NVIDIA_API_KEY` + `AI_INTERNAL_TOKEN` + `QDRANT_API_KEY` Vault mappings, `pull-deploy.sh`/`deploy.sh`/`healthcheck.sh`, and infra tests
- [x] Commit in logical increments, push to `origin main`, and verify all GitHub Actions workflows pass
