# Phase 0 Baseline & Inventory Evidence (`V1_044`)

## Execution Records

- `Task: P00.S1.T1 | Commit: pending (local phased commit on main) | Verification: git branch --show-current, git show-ref, git status --short, git diff --cached --name-only | Result: PASS — branch main at 9f868cd5b1a2e1bea5bb5c539a39ac724d475f84 (matching origin/main); dev at 9af99c9ca7f8a3da85087240d2c9033c57f15250; zero staged files; only V1_044 registration/plan docs dirty; no pending production operations | Evidence: docs/history/ai-implementation/phase_00_baseline.md | Blocker: none`
- `Task: P00.S1.T2 | Commit: pending (local phased commit on main) | Verification: module listing, compose/deploy/healthcheck inspection, and callable code trace across backend, ai, and wikime_db | Result: PASS — mapped all ingest/publish and chat/RAG hops; verified real worker command is python -m app.worker (noted stale app.knowledge.worker prose in infra/README.md lines 11 and 174) | Evidence: docs/history/ai-implementation/phase_00_baseline.md | Blocker: none`
- `Task: P00.S1.T3 | Commit: pending (local phased commit on main) | Verification: sha256sum migrations/*.sql, disposable PG 18 double-run migrate + schema_migrations query, config/vector_store/package.json/workflow inspection | Result: PASS — 0001..0006 applied & checksum-verified idempotently in disposable PG 18; next free migration is 0007; Qdrant collection wikime_memories_v1_2048 (2048-dim); Python 3.12.16 / CI 3.11 / Node v22.23.2 / pnpm 10.34.9 (pkg 9.15.4) | Evidence: docs/history/ai-implementation/phase_00_baseline.md | Blocker: none`
- `Task: P00.S1.T4 | Commit: pending (local phased commit on main) | Verification: inspect oci-secrets.json, .env.example, scripts/check_nvidia_readiness.py, and boolean env presence check | Result: PASS — isolated disposable PG 18 container on 127.0.0.1:55432 (db=wikime_test); no production Neon/host pointers; QDRANT_URL/NVIDIA_API_KEY/AI_INTERNAL_TOKEN currently unset in shell and inactive in oci-secrets.json (zero secrets logged) | Evidence: docs/history/ai-implementation/phase_00_baseline.md | Blocker: none`
- `Task: P00.S1.GATE | Commit: pending (local phased commit on main) | Verification: pytest wikime-db (52 passed), pytest wikime-backend (80 passed), pytest wikime-ai (51 passed), web format/lint/typecheck/vitest (201 passed across 27 files), root governance/oci checks (8 passed) | Result: PASS — all baseline suites pass cleanly against disposable PG 18 and service-isolated envs | Evidence: docs/history/ai-implementation/phase_00_baseline.md | Blocker: none`
- `Task: P00.S2.T1 | Commit: pending (local phased commit on main) | Verification: generated and inspected services/wikime-ai/tests/eval/v2_benchmark/corpus.json (48 synthetic docs across 24 disjoint families) | Result: PASS — synthetic-only corpus covering personal notes, technical identifiers, lists, code, tables, temporal revisions, contradictions, Devanagari Hindi, accented Latin, Romanized Hinglish, emojis, and mixed scripts; zero production data | Evidence: services/wikime-ai/tests/eval/v2_benchmark/corpus.json | Blocker: none`
- `Task: P00.S2.T2 | Commit: pending (local phased commit on main) | Verification: verified 300 questions (80 direct, 50 paraphrase_language, 50 cross_note, 40 temporal_conflict, 40 unsupported_partial, 40 ambiguity_adversarial_exact_id), zero duplicate question strings, and 100% exact doc[start:end] span resolution | Result: PASS — all 300 human-authored questions and required spans resolve deterministically to corpus.json | Evidence: services/wikime-ai/tests/eval/v2_benchmark/questions_300.json | Blocker: none`
- `Task: P00.S2.T3 | Commit: pending (local phased commit on main) | Verification: pytest services/wikime-ai/tests/test_v2_benchmark_integrity.py (1 passed in 0.18s) | Result: PASS — frozen 150 dev / 150 heldout splits across 12/12 disjoint families (40/25/25/20/20/20 per split), max cross-split token Jaccard 0.4286, SHA-256 checksums locked in split_manifest.json | Evidence: services/wikime-ai/tests/eval/v2_benchmark/split_manifest.json, services/wikime-ai/tests/test_v2_benchmark_integrity.py | Blocker: none`
- `Task: P00.S2.T4 | Commit: pending (local phased commit on main) | Verification: pytest services/wikime-ai/tests/test_v2_benchmark_integrity.py (2 passed in 0.21s) | Result: PASS — implemented opt-in live benchmark runner services/wikime-ai/scripts/run_benchmark.py requiring --run-live-provider + WIKIME_RUN_LIVE_BENCHMARK=1 + NVIDIA_API_KEY + heldout guard, capturing model/prompt/tokenizer IDs, timings, tokens, and personal-text-redacted retrieval traces | Evidence: services/wikime-ai/scripts/run_benchmark.py, services/wikime-ai/tests/test_v2_benchmark_integrity.py | Blocker: none`
- `Task: P00.S2.T5 | Commit: pending (local phased commit on main) | Verification: pytest services/wikime-ai/tests -v (53 passed, 4 strict xfailed in 3.60s); live 150-question dev benchmark via services/wikime-ai/scripts/run_benchmark.py against disposable PG 18 + local Qdrant + NVIDIA NIM | Result: PASS — 4 minimal defect reproductions fail as intended; live 150-question dev baseline measured (150/150 dense_hits>0, 13/150 fts_hits>0, 0/150 reranked_survivors>0 -> 150/150 no_answer due to uncalibrated 0.35 sigmoid threshold on Nemotron reranker logits) | Evidence: services/wikime-ai/tests/test_baseline_defect_reproductions.py, docs/history/ai-implementation/baseline_dev_150_report.json | Blocker: none`
- `Task: P00.S2.GATE | Commit: pending (local phased commit on main) | Verification: Stage 0.1 baseline suites + Stage 0.2 corpus/300-question/150-150 split/opt-in live benchmark + 4 reproductions + infra/README.md worker entrypoint doc sync | Result: PASS — Phase 0 baseline reports and human-labeled spans exist; mocked eval (test_eval_rag.py) remains explicitly separated as control-flow only | Evidence: docs/history/ai-implementation/phase_00_baseline.md, docs/history/ai-implementation/baseline_dev_150_report.json | Blocker: none`

## P00.S1.T1 — Branch, Worktree, and Governance State

- **Active branch:** `main` (`9f868cd5b1a2e1bea5bb5c539a39ac724d475f84`, equal to `origin/main` and `origin/HEAD`)
- **Reference branch:** `dev` (`9af99c9ca7f8a3da85087240d2c9033c57f15250`, equal to `origin/dev`)
- **Staged files:** none
- **Working tree edits (V1_044 setup only):** `SPRINT.md`, `docs/PROGRESS.md`, `docs/architecture/text-knowledge-design.md`, `docs/architecture/text-knowledge-prompts.md`, `docs/AI_PLAN.md`, `plan_v1_044_text_knowledge_layer.md`
- **Applicable governance & design docs:** `RULES.md`, `AGENTS.md`, `GEMINI.md`, `docs/PROGRESS.md`, `SPRINT.md`, `docs/AI_PLAN.md`, `docs/architecture/text-knowledge-design.md`, `docs/architecture/text-knowledge-prompts.md`
- **Production operations:** none pending (`KNOWLEDGE_ACCURACY_V2_ENABLED` not yet introduced; local phased commits only)

## P00.S1.T2 — Pipeline Ownership & Worker Entrypoint Trace

### 1. Ingestion & Publication Path
- **Public HTTP:** `services/wikime-backend/app/knowledge/router.py:submit_ingest` (`POST /api/v1/ingest`) -> `stream_and_validate_uploads` (`app/knowledge/storage.py`) -> `IngestService.submit_ingest` (`app/knowledge/service.py`).
- **Job & Draft Persistence:** `IngestRepository.create_draft` + `JobRepository.enqueue_job(job_type="PROCESS_UPLOAD")` + `AuditRepository.append_event` (`services/wikime-db/wikime_db/repositories/`).
- **Actual Worker Command:** `python -m app.worker` inside `services/wikime-ai` (`docker-compose.yml`, `infra/scripts/deploy.sh`, `infra/scripts/healthcheck.sh`, `services/wikime-ai/app/worker.py:main_async`). *Doc discrepancy observed:* `infra/README.md` lines 11 and 174 still refer to `python -m app.knowledge.worker`.
- **Worker Processing:** `KnowledgeWorkerRunner.run_once` -> `process_job` -> `_handle_process_upload` (`SubprocessExtractionRunner` in `app/extraction/runner.py`, `TokenAwareChunker` in `app/chunking/chunker.py`, `MapReduceSummarizer` in `app/chunking/summarizer.py`, `ConflictEvaluator` in `app/conflicts/evaluator.py`, `NvidiaModelProvider` in `app/nvidia/`).
- **Confirmation & Publication:** `POST /api/v1/ingest/{id}/confirm` (`IngestService.confirm_ingest` -> `JobRepository.enqueue_job("PUBLISH_MEMORY")`) -> `KnowledgeWorkerRunner._handle_publish_memory` -> `acquire_workspace_lock` + `MemoryRepository` + `QdrantVectorStore.upsert_points` (`wikime_db/vector_store.py`).

### 2. Chat & Internal RAG Path
- **Public HTTP/SSE:** `services/wikime-backend/app/chat/router.py:stream_chat` (`POST /api/v1/chat`) -> `ConversationRepository` (`wikime_db`).
- **Internal Client:** `HttpAiServiceClient.stream_rag_chat` (`services/wikime-backend/app/ai_client.py`) -> `POST /internal/v1/rag/stream` (`services/wikime-ai/app/main.py:rag_stream`, guarded by `verify_internal_service_token`).
- **RAG Pipeline:** `RagPipeline.stream` (`app/rag/pipeline.py`) -> `QueryCondenser` (`app/rag/condenser.py`) -> `HybridRetriever.retrieve` (`app/rag/retriever.py`, Qdrant + `MemoryRepository` PG FTS + NVIDIA embeddings/rerank) -> `NvidiaModelProvider.stream_chat` (`app/nvidia/chat.py`).
- **Backend Persistence & Cache Invalidation:** `stream_chat._event_stream` persists assistant completion via `ConversationRepository.update_message_completion`, daily/window usage via `TokenUsageRepository.record_daily_usage`, and invalidates Redis keys via `CacheService` (`app/cache.py`).

## P00.S1.T3 — Migrations, Constraints, Qdrant, Flags, Versions & Test Commands Inventory

- **Migrations (`services/wikime-db/migrations/`):**
  - `0001_initial_auth_schema.sql` (`ddb555b79cfbc600053f887368c3939582ef656b9107379c81d709d1170143f7`)
  - `0002_signup_oauth_and_outbox.sql` (`d07b9f3c491d700c8b01671720a8bc610f97d6c516d8365cf9ad612dd6c56816`)
  - `0003_outbox_worker_lease_and_delivery.sql` (`c9e68898e519c52eec72536393b0016cc71781be96e941f4b250a92bfe8bebfd`)
  - `0004_knowledge_ingestion_and_recall.sql` (`02ac21b6a3da549021af65e27361a7b89c80c404c00e177b6b2974bb22a451d8`) — notably defines `memory_chunks` with `CONSTRAINT uq_memory_chunks_version_chunk UNIQUE (item_version_id, chunk_index)`.
  - `0005_user_preferences_and_token_usage.sql` (`426ae1e43443f688373f2fe98fcf5f904a4fe6f39f299378d261d3db8aa5534c`)
  - `0006_token_usage_windows.sql` (`6803388e360d0ba633ef5454cb9bea76e99e0fd069859192acde9eae5cd6afdd`)
  - **Next free migration number:** `0007` (verified against disposable `postgres:18-alpine` double-run `migrate` with `0 newly applied, 6 total files`).
- **Qdrant Collection:** `wikime_memories_v1_2048` (`EMBEDDING_DIMENSION=2048`), UUIDv5 point IDs (`WIKIME_POINT_NAMESPACE`, `{item_version_id}:{vector_role}:{chunk_index}`), required/indexed payload fields: `workspace_id`, `user_id`, `item_id`, `item_version_id`, `status`, `vector_role`.
- **Feature Flags:** Backend `KNOWLEDGE_RAG_ENABLED` (default `True`), `KNOWLEDGE_RAG_ALLOWED_EMAILS`, `REDIS_ENABLED` (default `True`); AI `AI_ENABLED` (default `True`), `QDRANT_ENABLED` (default `True`); Ansible `wikime_ai_enabled: "false"`, `wikime_qdrant_enabled: "false"`.
- **Tooling Versions:** Host Python `3.12.16` (system `3.9.25`), CI/Dockerfiles Python `3.11`, Node `v22.23.2`, pnpm `10.34.9` (`packageManager: pnpm@9.15.4`).
- **Existing Test Commands:**
  - DB: `POSTGRES_URL=... pytest services/wikime-db/tests`
  - Backend: `POSTGRES_URL=... pytest services/wikime-backend/tests`
  - AI: `POSTGRES_URL=... pytest services/wikime-ai/tests`
  - Web: `pnpm --dir services/wikime-web format:check && pnpm --dir services/wikime-web lint && pnpm --dir services/wikime-web typecheck && pnpm --dir services/wikime-web test && pnpm --dir services/wikime-web build && pnpm --dir services/wikime-web test:e2e`
  - Infra: `infra-check` commands in `.github/workflows/ci-deploy.yml`

## P00.S1.T4 — Isolated Test Resources & Credential Governance Inventory

- **Isolated PostgreSQL:** Ephemeral Podman container `wikime-p0-pg` (`docker.io/library/postgres:18-alpine`, `--rm`, bound exclusively to `127.0.0.1:55432`, DB `wikime_test`, user `wikime_test`). Zero tests or migrations point to Neon production (`alpha-home-01-wikime-postgres`).
- **Isolated Qdrant:** No local Qdrant server running (`QDRANT_URL` unset; `qdrant/qdrant` not pulled yet; `wikime_qdrant_enabled="false"` in `infra/ansible/group_vars/all/main.yml`). Unit/contract suites use in-memory `VectorIndex` doubles.
- **Provider Credentials (`oci-secrets.json` & Env Check):**
  - `infra/config/oci-secrets.json` (active-only rule) maps `NEON_APP_PASSWORD`, `NEON_MIGRATE_PASSWORD`, `JWT_SECRET`, `OWNER_PASSWORD_HASH`, `RESEND_API_KEY`, and `GOOGLE_CLIENT_SECRET`.
  - `NVIDIA_API_KEY`, `AI_INTERNAL_TOKEN`, and `QDRANT_API_KEY` are currently unmapped in `oci-secrets.json` (because `AI_ENABLED=false` / `QDRANT_ENABLED=false` in prod) and unset (`False`) in the current shell environment (no `.env` file present, only `.env.example`).
  - Live-provider readiness (`services/wikime-ai/scripts/check_nvidia_readiness.py`) and the Stage 0.2 live benchmark require an explicit isolated dev `NVIDIA_API_KEY` (never production/legacy unapproved keys) when executed.

## P00.S1.GATE — Baseline Test Suite Summary

- `services/wikime-db/tests`: `52 passed in 17.65s` (disposable PG 18 `wikime-p0-pg`)
- `services/wikime-backend/tests`: `80 passed in 40.29s` (disposable PG 18 `wikime-p0-pg`)
- `services/wikime-ai/tests`: `51 passed in 4.36s`
- `services/wikime-web`: `pnpm format:check` PASS, `pnpm lint` PASS (0 errors, 1 pre-existing warning in `postcss.config.mjs`), `pnpm typecheck` PASS, `pnpm test` (`27 files, 201 passed in 90.52s`)
- Root governance & Vault naming: `diff -u AGENTS.md GEMINI.md` PASS, `validate-oci-secrets-map.py` PASS (`6 active OCI secret(s)`), `test_oci_naming.py` (`8 tests OK`)

## P00.S2.T5 & P00.S2.GATE — Live 150-Question `dev` Baseline Summary & Defect Reproductions

- **4 Strict `xfail` Baseline Reproductions (`services/wikime-ai/tests/test_baseline_defect_reproductions.py`):**
  1. `test_repro_unicode_reconstruction_loss`: `OfflineRegexTokenizer` drops Devanagari Hindi (`दैनिक स्नैपशॉट`) and emoji (`🚀`).
  2. `test_repro_hash_disagreement_between_ai_and_backend`: AI `compute_normalized_content_hash` case-folds (`ERR_WAL_CRC_801` == `err_wal_crc_801`), diverging from backend `normalize_text_hash`.
  3. `test_repro_summary_hit_maps_to_chunk_zero`: `HybridRetriever._fuse_rrf` assigns `chunk_index=0` to `vector_role="summary"` hits with `chunk_index=None`.
  4. `test_repro_citation_fallback_attaches_uncited_passages`: `_resolve_citations` attaches passages even when zero `[E#]` tags exist in the answer.
- **5-Role NVIDIA NIM Readiness Probe (`scripts/check_nvidia_readiness.py --require-key`):**
  - `STRUCTURE_MODEL` (`nvidia/nemotron-3.5-super-vl-120b-a12b`): `ok=true` (488.54 ms)
  - `CONFLICT_MODEL` (`nvidia/nemotron-3.5-super-vl-120b-a12b`): `ok=true` (484.04 ms)
  - `ANSWER_MODEL` (`nvidia/nemotron-3.5-super-vl-120b-a12b`): `ok=true` (715.44 ms)
  - `EMBEDDING_MODEL` (`nvidia/nemotron-3.5-embed-1b`, dim `2048`): `ok=true` (712.92 ms)
  - `RERANK_MODEL` (`nvidia/nemotron-3.5-rerank-1b`): `ok=true` (1431.35 ms, `logit=-3.3841`, `score=0.0328`)
- **Live 150-Question `dev` Baseline (`docs/history/ai-implementation/baseline_dev_150_report.json`):**
  - Executed against isolated PG 18 (`127.0.0.1:55432`), ephemeral Qdrant (`127.0.0.1:16333`, collection `wikime_bench_dev_baseline_2048`), and live NVIDIA NIM (`ingest_embed_ms=12490.46`).
  - Dense retrieval hit candidates on `150 / 150` queries; PG FTS (`websearch_to_tsquery`) hit on `13 / 150` queries; cross-encoder reranker with uncalibrated `RERANK_RELEVANCE_THRESHOLD=0.35` yielded `0 / 150` survivors (`150 / 150` `no_answer`, `0.000` doc recall).
  - Confirms real-model baseline motivation for Phase 1 reranker score/calibration readiness (`P01.S2.T2`/`T4`) and Phase 8 calibration + FTS/exact-identifier fixes (`P08.S1`–`P08.S2`).
- **Doc Sync:** Updated stale `python -m app.knowledge.worker` references in `infra/README.md` to `python -m app.worker`.
