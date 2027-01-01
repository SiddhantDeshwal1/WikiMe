# Plan (`V1_056`): Modal `wikime-inference` & Full Local DB Migration (`alpha-home-01`)

- **Task ID:** `V1_056`
- **Assignee:** `@siddhantdeshwal1`
- **Scope:** Host `Qwen3-Embedding-8B` + `Qwen3-Reranker-4B` on Modal (`infra/wikime-inference/`), integrate into `wikime-ai`/`wikime-backend`/Caddy with async reranker pre-warming and timeout chain, migrate Neon PG 18.7 & Qdrant Cloud locally onto `alpha-home-01` behind independent fault-tolerant Quadlets, and disconnect cloud DB/retrieval calls while keeping cloud code and existing `alpha-vault-01` secrets untouched.
- **Explicit Deferrals:** Redis query/rerank caching and local off-host backups are deferred per user instruction. Cloud resources are disconnected from prod, never deleted.

## Phase 0 — Governance & Baseline
- [x] Register `V1_056` in `docs/PROGRESS.md`.
- [x] Add `V1_056` alongside active `V1_053` and `V1_055` in `SPRINT.md`.
- [x] Save phased plan under `docs/plans/ongoing/plan_v1_056_modal_qwen3_and_local_dbs.md`.

## Phase 1 — Modal Inference Service (`infra/wikime-inference/`)
- [x] Create `infra/wikime-inference/` layout (`modal_app.py`, `config.py`, `requirements.txt`, `README.md`, `api/`, `inference/`, `tests/`).
- [x] Implement `EmbedWorker` (`Qwen/Qwen3-Embedding-8B`, L4 24 GB, 4 CPU, 24 GiB RAM, BF16, `low_cpu_mem_usage=True`, 4,096 tokens, MRL 1,024 + post-truncation L2 norm, `min=0, max=1, concurrent=1, scaledown=5s, timeout=180s`, `wikime-embed-api`).
- [x] Implement `RerankWorker` (`Qwen/Qwen3-Reranker-4B`, L4 24 GB, 2 CPU, 16 GiB RAM, BF16, `low_cpu_mem_usage=True`, 4,096 tokens, micro-batched 4–8 pairs, cap 50, ChatML yes/no logit diff returning `raw_score` + `probability` sorted by `raw_score`, real model-initializing `POST /warm`, `min=0, max=1, concurrent=1, scaledown=5s, timeout=180s`, `wikime-rerank-api`).
- [x] Pass full unit contract tests (`infra/wikime-inference/tests/test_api_contracts.py` — `101/101` passed in `./.venv` Python `3.11.15` alongside `test_modal_qwen3_adapters.py`, `test_calibrate_qwen3_rerank.py`, `test_v2_config.py`, `test_v2_reranker.py`).
- [x] Deploy Modal `wikime-inference` (`MODAL_IMAGE_BUILDER_VERSION=2025.06`, `gpu=["A10G", "L4"]`), populate Volume v2 `wikime-model-cache` with pinned SHAs (`Qwen3-Embedding-8B` `1d8ad4ca9b3dd8059ad90a75d4983776a23d44af`, `Qwen3-Reranker-4B` `22e683669bc0f0bd69640a1354a6d0aebcfeede5`), and verify live `/healthz` (`200`) + unauthenticated `401` on both workers.
- [x] Run authenticated `infra/wikime-inference/tests/test_smoke_modal.py` (`CHECK_POST_IDLE=1`, `IDLE_WAIT_SECONDS=15` — ALL PASSED: embed cold `18.3s`, warm `1.4s` cosine `1.000000`, batch 10/100 `2.7s`/`12.1s`, 4K `3.2s`, `413` oversized; rerank `/warm` `13.9s`, batches 20/30/50 `3.2s`/`1.8s`/`2.3s`, `422` oversized; post-idle embed cosine `1.000000`, rerank `top_raw_delta=0.000000`).

## Phase 2 — WikiMe AI & Timeout Chain Integration
- [x] Extend `services/wikime-ai/app/config.py` with `modal-qwen3` provider, timeouts (`150s`/`150s`), `MAX_RERANK_CANDIDATES=50`, scoring version metadata, and instruction-hashed `EmbeddingFingerprint`.
- [x] Add `services/wikime-ai/app/providers/modal_qwen3.py` (`ModalQwen3HttpClient`, `ModalEmbeddingAdapter`, `ModalRerankAdapter` with `prewarm()`) and wire in `app/providers/__init__.py` (preserving `cloudflare.py` and `nvidia/`; added `CompositeModelProvider.aclose()`).
- [x] Add non-blocking async `prewarm()` trigger in retrieval orchestration (`knowledge_first_retriever.py` / `retriever.py`) with safe fallback to lazy init.
- [x] Raise `services/wikime-backend/app/config.py` `AI_REQUEST_TIMEOUT_SECONDS=180.0` and `AI_STREAM_TIMEOUT_SECONDS=210.0`.
- [ ] Add `services/wikime-ai/tests/test_modal_qwen3_adapters.py` and run full affected `wikime-ai` & `wikime-backend` test suites (`test_modal_qwen3_adapters.py` passed in Py3.11 `./.venv`; `wikime-backend` `86 passed, 190 skipped` without PG/Qdrant; full `wikime-ai` suite pending DB-backed CI run — `test_v1_053_backfill_cli.py` timed out locally).

## Phase 3 — Local DB Quadlets, Script Hardening & CI
- [x] Update `infra/ansible/playbooks/templates/wikime-postgres.container.j2` (`postgres:18-alpine`, PG 18 `/var/lib/postgresql` mount guard, WAL durability flags, `MemoryMax=768M`).
- [x] Verify `infra/ansible/playbooks/templates/wikime-qdrant.container.j2` (internal `wikime-net`, `Restart=always`, `MemoryMax=768M`, pure-shell `/dev/tcp` healthcheck).
- [x] Verify `infra/ansible/playbooks/templates/wikime-redis.container.j2` stays disposable (`--save "" --appendonly no`, `MemoryMax=192M`).
- [x] Add `200s` reverse-proxy timeouts on `/api/v1/*` in `infra/ansible/playbooks/templates/Caddyfile.j2`.
- [x] Update `infra/scripts/fetch-oci-secrets.py` (`worker_excluded` Modal keys, default local host `wikime-postgres`), `infra/scripts/deploy.sh` (read `POSTGRES_USER` instead of hardcoded `wikime`), and `infra/ansible/playbooks/templates/prod.env.j2` (optional Modal & timeout vars).
- [x] Add lightweight Modal API contract tests to `.github/workflows/ci-deploy.yml` (no GHCR Docker build for `infra/wikime-inference/`).
- [x] Expand and pass `test_fetch_oci_secrets.py` (`23/23`), `test_oci_naming.py` (`12/12`), `validate-oci-secrets-map.py` (`11/11` active), `test_pull_deploy.sh` (`9/9`), `test_deploy_oci_vault.sh` (`12/12`), `shellcheck`, and `ansible-playbook --syntax-check` (live `main.yml` and `oci-secrets.json` untouched until cutover).

## Phase 4 — Rehearsal, Backfill & Threshold Calibration *(Repo Tooling Ready; Host Execution Requires `wikime-deploy`/`sudo`)*
- [x] Author `infra/scripts/cutover-local-pg18.sh` (dry-run default, tmpfs `PGPASSFILE`, 6-metric parity gate), `test_cutover_local_pg18.sh` (`8/8`, `shellcheck` clean), `docs/database/v1-056-local-cutover-runbook.md`, `services/wikime-ai/scripts/calibrate_qwen3_rerank.py` + `test_calibrate_qwen3_rerank.py` (`9/9` on Py3.9 & Py3.11), and sync `docs/database/README.md`, `docs/authentication/vault.md`, `infra/README.md`, `infra/wikime-inference/README.md`.
- [ ] Bootstrap new local `wikime-postgres` (PG 18) and `wikime-qdrant` (`v1.12.6`) on `alpha-home-01` via Ansible.
- [ ] Rehearse PG 18 `pg_dump`/`pg_restore` from Neon (`alpha-home-01-wikime-neon-backup-password`, `--no-owner --no-privileges` into role `wikime`) and verify exact row/table/index/constraint/migration parity.
- [ ] Create `wikime_memories_qwen3_8b_1024` in local `wikime-qdrant`, run `backfill_ingestion_generation.py` against live Modal `embed`, and calibrate `RERANK_RELEVANCE_THRESHOLD` (and optional `50` vs `80` / `1024` vs `2048` eval).

## Phase 5 — Production Cutover & Verification
- [ ] Brief write-freeze, final Neon PG 18 -> local PG 18 dump/restore + parity gate, final incremental backfill + `verify_build_vector_parity`.
- [ ] Flip `infra/ansible/group_vars/all/main.yml` (`local` PG18, `local` Qdrant, `modal-qwen3`, `wikime_backup_enabled: "false"`) and update `infra/config/oci-secrets.json` (active keys only for CI validator; `alpha-vault-01` itself stays completely untouched!).
- [ ] Run `bash scripts/ci/pre-push-check.sh --all`, push to `origin/main`, watch `ci-deploy.yml` (`gh run watch --exit-status`), verify rollout & disable `wikime-neon-backup.timer`.
- [ ] Verify `/readyz`, live upload -> `INDEXED`, `/chat` grounded recall + rerank, zero outbound calls to Neon/Qdrant Cloud/Cloudflare, deploy-independence check (DB container IDs & `StartedAt` unchanged across deploy), and restart resilience.
- [ ] Sync `docs/database/README.md`, `docs/authentication/vault.md`, `infra/README.md`, and `docs/PROGRESS.md`.
