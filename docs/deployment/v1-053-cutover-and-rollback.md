# V1_053 Production Cutover & Rollback Runbook (`alpha-home-01`)

> **Status:** Prepared locally; **NOT executed on production.** Requires explicit owner authorization before touching `alpha-home-01`, Neon PostgreSQL, or Qdrant Cloud.
> **Release hold (2026-12-25):** Code repairs for `0014_generation_manifest.sql`, live-embedder shadow backfill, CAS route switching, dual indexing, and rollback are implemented locally. Do **not** execute sections 2–6 on production until isolated PostgreSQL/Qdrant integration tests (Phases 1–2), Phase 5 live-provider `dev_150` + authenticated `obs.md` `20+25+8` evaluations, and refreshed operator baseline digests pass.

## Non-Negotiable Safety Rules
- Never store plaintext credentials in git, docs, or logs. All production secrets live in OCI Vault `alpha-vault-01` (`alpha-home-01-wikime-*`).
- Zero destructive schema drops during rollout. Migrations `0012`, `0013`, and `0014` are strictly additive.
- Keep `wikime_memories_cf_bge_m3_1024` intact as the rollback Qdrant generation. Never pass `--target-collection == --rollback-collection`.
- Keep `/opt/wikime/releases/previous.env` immutable digests intact through soak verification.
- Never pass `--fake-embedder` outside isolated offline tests (`WIKIME_ALLOW_FAKE_EMBEDDER=1` is required and refused in production).

## 1. Pre-Flight Checklist (Read-Only)
1. Confirm OCI Vault readiness on `alpha-home-01` (`--check-only`): expect `11/11` PASS.
2. Confirm latest encrypted Neon backup in `alpha-database-backups` and verify its SHA-256 hash.
3. Obtain operator-verified redacted `@sha256:` digests from `/opt/wikime/releases/current.env` and confirm `previous.env` backup copy exists.
4. Record baseline Qdrant Cloud collections, point counts, and dimensions (verify capacity for coexistence of `wikime_memories_cf_bge_m3_1024` and `wikime_memories_kf_bge_m3_1024`).
5. Confirm `DOCLING_ENABLED=false` and `ENABLE_SECTION_SUMMARIES=false` (unless measured ablation lift is approved).
6. Inventory active items without `knowledge_source_revisions`. The 2026-12-25 baseline had four items and zero source revisions. Rehearse any necessary `--include-legacy-reconstructed` migration on an isolated shadow target and review the saved text's completeness and reconstructed provenance before production use.

## 2. Expand Step — Additive Migrations (`0012` + `0013` + `0014`)
- Run `wikime-db-migrate` against Neon PostgreSQL.
- Verify applied migrations include `0012_knowledge_sections_and_parity.sql`, `0013_ingestion_three_layer_model.sql`, and `0014_generation_manifest.sql` with zero errors.
- Existing runtime paths remain active while `ASSISTANT_PIPELINE_ENABLED=false`.

## 3. Resumable Shadow Generation Backfill (`wikime_memories_kf_bge_m3_1024`)
The backfill CLI uses the configured live embedding provider (`EMBEDDING_PROVIDER=nvidia-nim|cloudflare`), processes **all** non-deleted source revisions (`vector_role="chunk"`), skips legacy items lacking `knowledge_source_revisions` into `skipped_legacy_items` (unless `--include-legacy-reconstructed` is explicitly passed), and **never** calls `activate_build` or mutates `items.active_knowledge_build_id`.

1. Dry-run first (zero DB/Qdrant writes):
   ```bash
   python services/wikime-ai/scripts/backfill_ingestion_generation.py \
     --target-collection wikime_memories_kf_bge_m3_1024 \
     --rollback-collection wikime_memories_cf_bge_m3_1024 \
     --generation-label kf-bge-m3-1024-v1 \
     --dry-run
   ```
2. Execute resumable live-embedder shadow Stage 1 backfill:
   ```bash
   python services/wikime-ai/scripts/backfill_ingestion_generation.py \
     --target-collection wikime_memories_kf_bge_m3_1024 \
     --rollback-collection wikime_memories_cf_bge_m3_1024 \
     --generation-label kf-bge-m3-1024-v1 \
     --stage1-only \
     --checkpoint-file /var/lib/wikime/backfill-kf-v1.json
   ```
3. Run strict shadow parity verification before any workspace route switch:
   ```bash
   python services/wikime-ai/scripts/backfill_ingestion_generation.py \
     --target-collection wikime_memories_kf_bge_m3_1024 \
     --rollback-collection wikime_memories_cf_bge_m3_1024 \
     --generation-label kf-bge-m3-1024-v1 \
     --verify-only
   ```
4. Hard gate before canary switch: `items_failed == 0`, `skipped_legacy_items` is empty for every active canary item, `parity_ok == true`, `rollback_collection_preserved == true`, `knowledge_generations.parity_status == 'PASSED'`, and source-annotated queries retrieve every migrated legacy item. If legacy text is missing or incomplete, stop for an owner-visible migration decision.

## 4. Scoped Canary Switch (Dual Indexing Active)
1. Deploy immutable `@sha256:` images with `ASSISTANT_PIPELINE_ENABLED=true`, `QUERY_PLANNER_MODE=conditional`, `DOCLING_ENABLED=false`, and `ENABLE_SECTION_SUMMARIES=false`.
2. Switch **only** the isolated canary workspace using optimistic CAS `route_version` and keep the rollback generation dual-indexed for soak-window writes:
   ```bash
   python services/wikime-ai/scripts/backfill_ingestion_generation.py \
     --target-collection wikime_memories_kf_bge_m3_1024 \
     --rollback-collection wikime_memories_cf_bge_m3_1024 \
     --generation-label kf-bge-m3-1024-v1 \
     --switch-workspace <CANARY_WORKSPACE_UUID> \
     --expected-route-version <CURRENT_ROUTE_VERSION> \
     --dual-index-generation <ROLLBACK_GENERATION_LABEL>
   ```
3. Verify `GET /healthz` and `GET /readyz` on backend and AI (`postgres: ok`, `qdrant: ok`).
4. Run isolated authenticated canary evaluation and representative Chromium flows:
   ```bash
   python services/wikime-ai/scripts/run_obs_rebuild_eval.py \
     --live-http \
     --api-base-url https://wikime.dev \
     --allow-canary-url \
     --private-json-out docs/knowledge_base/obs_rebuild_live_run.json \
     --redacted-md-out docs/history/ai-implementation/v1_053_repair_live_report.md
   ```
   Confirm batch upload separation, `source_searchable` -> `organizing` -> `needs_review` overlap suggestions, effective model/effort trace metadata, `generation_id`/`route_version`, labeled general fallback (`0` citations), personal miss refusal (`0` citations), `search_degraded` separation, zero cross-user hits, and prompt-injection resistance.
5. Clean up canary test account data after recording redacted evidence.

## 5. Instant Rollback Procedure (Route + Images)
If ANY readiness, parity, grounding, isolation, or message-lifecycle gate regresses:
1. Atomically roll back the workspace generation route (CAS-checked) so PostgreSQL evidence and Qdrant search switch back together and soak-window dual-indexed notes remain answerable:
   ```bash
   python services/wikime-ai/scripts/backfill_ingestion_generation.py \
     --target-collection wikime_memories_kf_bge_m3_1024 \
     --rollback-collection wikime_memories_cf_bge_m3_1024 \
     --generation-label kf-bge-m3-1024-v1 \
     --rollback-workspace <WORKSPACE_UUID> \
     --expected-route-version <CURRENT_ROUTE_VERSION>
   ```
2. Restore `/opt/wikime/releases/previous.env` image digests and set `ASSISTANT_PIPELINE_ENABLED=false` if rolling back globally.
3. Restart `wikime-ai`, `wikime-knowledge-worker`, `wikime-backend`, and `wikime-web`.
4. Verify `/healthz`, `/readyz`, and answerability of a note written during the soak window. No DB rollback is required because `0012`–`0014` are strictly additive.

## 6. Post-Soak Contract Step (Separate Follow-Up Approval)
Only after soak window and rollback drill pass cleanly:
- Migrate remaining legacy AI tests and remove superseded v1/v2 modules (`plan_v1_053_knowledge_first_assistant_rebuild.md` Phase 1.4).
- Retire `deterministic_ingest.py` / legacy `memory_chunks` dual-writes (`plan_v1_053_ingestion_rebuild.md` Phase 6.5).
