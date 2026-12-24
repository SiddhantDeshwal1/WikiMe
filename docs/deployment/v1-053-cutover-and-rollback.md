# V1_053 Production Cutover & Rollback Runbook (`alpha-home-01`)

> **Status:** Prepared locally; **NOT executed on production.** Requires explicit owner authorization before touching `alpha-home-01`, Neon PostgreSQL, or Qdrant Cloud.

## Non-Negotiable Safety Rules
- Never store plaintext credentials in git, docs, or logs. All production secrets live in OCI Vault `alpha-vault-01` (`alpha-home-01-wikime-*`).
- Zero destructive schema drops during rollout. Migrations `0012` and `0013` are strictly additive.
- Keep `wikime_memories_cf_bge_m3_1024` intact as the rollback Qdrant generation. Never pass `--target-collection == --rollback-collection`.
- Keep `/opt/wikime/releases/previous.env` immutable digests intact through soak verification.

## 1. Pre-Flight Checklist (Read-Only)
1. Confirm OCI Vault readiness on `alpha-home-01` (`--check-only`): expect `11/11` PASS.
2. Confirm latest encrypted Neon backup in `alpha-database-backups` and verify its SHA-256 hash.
3. Record current deployed `@sha256:` digests from `/opt/wikime/releases/current.env` and verify `previous.env` backup copy exists.
4. Record baseline Qdrant Cloud collections, point counts, and dimensions (verify capacity for coexistence of `wikime_memories_cf_bge_m3_1024` and `wikime_memories_kf_bge_m3_1024`).
5. Confirm `DOCLING_ENABLED=false` (pending target ARM64 hardware benchmark).

## 2. Expand Step — Additive Migrations (`0012` + `0013`)
- Run `wikime-db-migrate` against Neon PostgreSQL.
- Verify applied migrations include `0012_knowledge_sections_and_parity.sql` and `0013_ingestion_three_layer_model.sql` and zero errors occur.
- Existing v1/v2 runtime paths remain fully compatible while `ASSISTANT_PIPELINE_ENABLED=false`.

## 3. Resumable Generation Backfill (`wikime_memories_kf_bge_m3_1024`)
1. Dry-run first (zero DB/Qdrant writes):
   ```bash
   python services/wikime-ai/scripts/backfill_ingestion_generation.py \
     --target-collection wikime_memories_kf_bge_m3_1024 \
     --rollback-collection wikime_memories_cf_bge_m3_1024 \
     --dry-run
   ```
2. Execute Stage 1 deterministic Layer 1 + structural Layer 2 backfill (`0` LLM cost, resumable via checkpoint):
   ```bash
   python services/wikime-ai/scripts/backfill_ingestion_generation.py \
     --target-collection wikime_memories_kf_bge_m3_1024 \
     --rollback-collection wikime_memories_cf_bge_m3_1024 \
     --generation-label kf-bge-m3-1024-v1 \
     --stage1-only \
     --checkpoint-file /var/lib/wikime/backfill-kf-v1.json
   ```
3. Hard gate before canary: `items_failed == 0`, `parity_ok == true`, `rollback_collection_preserved == true`.

## 4. Live Evaluation & Scoped Test-Account Canary
1. Deploy immutable `@sha256:` images with `ASSISTANT_PIPELINE_ENABLED=true`, `QDRANT_COLLECTION_NAME=wikime_memories_kf_bge_m3_1024`, `QUERY_PLANNER_MODE=conditional`, and `DOCLING_ENABLED=false`.
2. Verify `GET /healthz` and `GET /readyz` on backend and AI (`postgres: ok`, `qdrant: ok`).
3. Run isolated test-account canary:
   - Multi-source batch upload (`multi_source_batch=true`: pasted text + valid files + disguised `%PDF-` `.txt` rejected cleanly).
   - Confirm immediate `source_searchable` state and `ENRICH_SOURCE_UNITS` completion (uncertain personal fact gated to `NEEDS_REVIEW`).
   - Run live `run_obs_rebuild_eval.py` (private output `0600` gitignored; publish redacted report only) and representative real-browser Playwright checks.
   - Verify general miss produces labeled `"I didn’t find this in your saved knowledge."` with `0` citations, personal miss refuses without fallback, and cross-user isolation returns `0` hits.
4. Clean up canary test account data after recording redacted evidence.

## 5. Instant Rollback Procedure
If ANY readiness, parity, citation, isolation, or latency gate regresses:
1. Restore `/opt/wikime/releases/previous.env` image digests.
2. Revert `ASSISTANT_PIPELINE_ENABLED=false` and `QDRANT_COLLECTION_NAME=wikime_memories_cf_bge_m3_1024`.
3. Restart `wikime-ai`, `wikime-knowledge-worker`, `wikime-backend`, and `wikime-web`.
4. Verify `/healthz` and `/readyz` return green. No DB rollback is required because `0012`–`0013` are strictly additive.

## 6. Post-Soak Contract Step (Separate Follow-Up Approval)
Only after soak window passes cleanly:
- Migrate remaining legacy AI tests and remove superseded v1/v2 modules (`plan_v1_053_knowledge_first_assistant_rebuild.md` Phase 1.4).
- Retire `deterministic_ingest.py` / legacy `memory_chunks` dual-writes (`plan_v1_053_ingestion_rebuild.md` Phase 6.5).
