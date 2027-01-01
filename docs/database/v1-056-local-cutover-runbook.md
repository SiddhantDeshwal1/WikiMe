# WikiMe `V1_056` Cutover & Rollback Runbook (Modal Qwen3 + Local PG 18 & Qdrant)

This runbook moves WikiMe production on `alpha-home-01` from **Neon PG 18.7 + Qdrant Cloud + Cloudflare Workers AI** to **local PostgreSQL 18 + local Qdrant `v1.12.6` + Modal `wikime-inference` (`Qwen3-Embedding-8B` / `Qwen3-Reranker-4B`)**.

> [!IMPORTANT]
> **Cloud Preservation & Vault Continuity Rule:**
> - **Do NOT delete** Neon (`alpha-home-01-wikime-postgres`), Qdrant Cloud, Cloudflare Workers AI, or any secret in OCI Vault `alpha-vault-01`.
> - Existing `alpha-vault-01` secrets (`NEON_*`, `CLOUDFLARE_API_TOKEN`, `alpha-home-01-wikime-postgres-password`, `alpha-home-01-wikime-qdrant-01`) remain **`ACTIVE` and untouched**.
> - `NEON_APP_PASSWORD`, `NEON_MIGRATE_PASSWORD`, and `CLOUDFLARE_API_TOKEN` are removed from `infra/config/oci-secrets.json` **only** so `scripts/authentication/validate-oci-secrets-map.py` passes its active-only check against `main.yml`.
> - Off-host backups for local PG 18 are **deferred** (single-host disk risk noted). Keep `infra/scripts/neon-backup-dataops.py` in the repository.

---

## Verified Live Modal Deployment Facts

| Component | Live HTTPS Endpoint / Value |
| --- | --- |
| `EmbedWorker.serve` (`Qwen/Qwen3-Embedding-8B`) | `https://siddhantdeshwalwork--wikime-inference-embedworker-serve.us-east.modal.run` |
| `RerankWorker.serve` (`Qwen/Qwen3-Reranker-4B`) | `https://siddhantdeshwalwork--wikime-inference-rerankworker-serve.us-east.modal.run` |
| Pinned `Qwen/Qwen3-Embedding-8B` SHA | `1d8ad4ca9b3dd8059ad90a75d4983776a23d44af` |
| Pinned `Qwen/Qwen3-Reranker-4B` SHA | `22e683669bc0f0bd69640a1354a6d0aebcfeede5` |
| GPU selector & runtime | `gpu=["A10G", "L4"]` (`L4`/`T4` timed out in scheduling; `A10G` booted in `<5s`) |
| Measured VRAM | `14,442.3 MiB` embed / `7,733.5 MiB` rerank |
| Measured cold start | `25.5s` embed `/healthz` |
| Modal image builder pin (laptop) | `MODAL_IMAGE_BUILDER_VERSION=2025.06` (Modal `1.2.6` / Python `3.9`) |

---

## Step 1 — Authenticated Modal Smoke Test (Operator Laptop)

Run from the operator laptop inside the `infra/wikime-inference/.venv` environment without echoing or placing API keys on CLI argv:

```bash
cd infra/wikime-inference
source .venv/bin/activate

export EMBED_URL="https://siddhantdeshwalwork--wikime-inference-embedworker-serve.us-east.modal.run"
export RERANK_URL="https://siddhantdeshwalwork--wikime-inference-rerankworker-serve.us-east.modal.run"
read -rs -p "EMBEDDING_API_KEY: " EMBEDDING_API_KEY; echo
read -rs -p "RERANK_API_KEY: " RERANK_API_KEY; echo
export EMBEDDING_API_KEY RERANK_API_KEY

CHECK_POST_IDLE=1 IDLE_WAIT_SECONDS=15 python3 tests/test_smoke_modal.py

unset EMBEDDING_API_KEY RERANK_API_KEY
```

Confirm: `/healthz` returns `200`, bad keys return `401`, embed batches `1`/`10`/`100` + 4K input return L2-normalized `1024`-dim vectors, rerank `POST /warm` + batches `20`/`30`/`50` return sorted `raw_score` & `probability`, oversized batches (`101` embed / `51` rerank) are rejected, and post-idle determinism passes.

---

## Step 2 — Read-Only Pre-Flight on `alpha-home-01`

SSH to `alpha-home-01` and verify capacity, frozen PG 16 volume preservation, and current container baseline (read-only):

```bash
# Disk & available RAM
df -h / /home /var/lib/containers 2>/dev/null || df -h
awk '/MemTotal|MemAvailable|SwapTotal|SwapFree/ {print}' /proc/meminfo

# Verify frozen PG 16 volume exists and stays untouched
sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
  podman volume inspect wikime_postgres_data --format '{{.Name}} {{.Mountpoint}} {{.CreatedAt}}'

# Capture container baseline under wikime-deploy
sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
  podman ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
```

Also verify OCI Vault keys exist without reading values on disk:

```bash
sudo -u wikime-deploy /usr/bin/python3 /opt/wikime/bin/fetch-oci-secrets.py \
  --base-env /opt/wikime/env/prod.env \
  --map /opt/wikime/config/oci-secrets.json \
  --vault-env /opt/wikime/env/oci-vault.env \
  --check-only
```

---

## Step 3 — Bootstrap Local PG 18, Qdrant `v1.12.6`, Disposable Redis & Caddy Timeouts

Target Quadlet specs (already updated in `infra/ansible/playbooks/templates/`):

- **`wikime-postgres`** (`wikime-postgres.container.j2`): `docker.io/library/postgres:18-alpine`, volume `wikime_postgres_v18_data` mounted at **`/var/lib/postgresql`** (required PG 18 `PGDATA` layout — never mount at `/var/lib/postgresql/data`), `MemoryMax=768M`, WAL durability flags (`fsync=on`, `full_page_writes=on`, `synchronous_commit=on`). Frozen PG 16 `wikime_postgres_data` stays untouched.
- **`wikime-qdrant`** (`wikime-qdrant.container.j2`): `docker.io/qdrant/qdrant:v1.12.6`, volume `wikime_qdrant_v2_data` mounted at `/qdrant/storage`, internal `wikime-net` only (no host port binding), `QDRANT_API_KEY` + auto-derived `QDRANT__SERVICE__API_KEY` from `alpha-home-01-wikime-qdrant-01`, `MemoryMax=768M`, `Restart=always`.
- **`wikime-redis`** (`wikime-redis.container.j2`): `docker.io/library/redis:7.4-alpine`, disposable (`--save "" --appendonly no --maxmemory 128mb --maxmemory-policy allkeys-lru`), `MemoryMax=192M`.
- **Caddy** (`Caddyfile.j2`): `/api/v1/*` proxy timeouts set to `response_header_timeout 200s` and `read_timeout 200s`.

After deploying the Quadlet units (via Ansible bootstrap during Phase 4/5) with `wikime_postgres_provider=local` / `wikime_qdrant_provider=local` for the DB units, confirm all three DB/cache services are active and healthy:

```bash
sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
  systemctl --user status wikime-postgres wikime-qdrant wikime-redis --no-pager

# Confirm Qdrant has NO published host ports
sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
  podman port wikime-qdrant
```

---

## Step 4 — Rehearse Neon PG 18.7 -> Local PG 18 Dump/Restore & Parity Gate

First inspect the dry-run plan (default mode, zero mutations):

```bash
sudo -u wikime-deploy /opt/wikime/bin/cutover-local-pg18.sh \
  --source-host ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech \
  --source-db wikime \
  --source-user wikime_backup \
  --source-sslmode verify-full \
  --target-container wikime-postgres \
  --target-db wikime \
  --target-user wikime
```

Then rehearse against the live Neon read-only `wikime_backup` role into local `wikime-postgres` (`PGPASSFILE` stays strictly on `0600` tmpfs and is cleaned up on exit):

```bash
(
  set +x
  read -rs -p "SOURCE_PG_PASSWORD (wikime_backup): " SOURCE_PG_PASSWORD; echo
  read -rs -p "TARGET_PG_PASSWORD (local wikime): " TARGET_PG_PASSWORD; echo
  export SOURCE_PG_PASSWORD TARGET_PG_PASSWORD

  sudo -u wikime-deploy --preserve-env=SOURCE_PG_PASSWORD,TARGET_PG_PASSWORD \
    env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
    /opt/wikime/bin/cutover-local-pg18.sh \
      --mode rehearse \
      --confirm \
      --source-host ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech \
      --source-port 5432 \
      --source-db wikime \
      --source-user wikime_backup \
      --source-sslmode verify-full \
      --target-container wikime-postgres \
      --target-db wikime \
      --target-user wikime \
      --pg-image docker.io/library/postgres:18-alpine

  unset SOURCE_PG_PASSWORD TARGET_PG_PASSWORD
)
```

Verify the script exits `0` and logs `Parity check PASSED` across all 6 metrics:
1. PostgreSQL server major version (`18`)
2. `public` table count
3. Exact per-table row counts (`diff -u` empty)
4. `public` index count
5. `public` constraint count
6. `schema_migrations` count and per-version SHA-256 checksums

---

## Step 5 — Create `wikime_memories_qwen3_8b_1024` & Backfill into Local Qdrant

Run `services/wikime-ai/scripts/backfill_ingestion_generation.py` against local PG 18, local `wikime-qdrant`, and live Modal `EmbedWorker` (never mutating rollback collection `wikime_memories_cf_bge_m3_1024`):

```bash
# Dry-run first (zero DB, Qdrant, or checkpoint writes)
EMBEDDING_PROVIDER="modal-qwen3" \
EMBEDDING_MODEL="Qwen/Qwen3-Embedding-8B" \
EMBEDDING_MODEL_VERSION="1d8ad4ca9b3dd8059ad90a75d4983776a23d44af" \
EMBEDDING_API_BASE_URL="https://siddhantdeshwalwork--wikime-inference-embedworker-serve.us-east.modal.run" \
EMBEDDING_DIMENSION="1024" \
python3 services/wikime-ai/scripts/backfill_ingestion_generation.py \
  --target-collection wikime_memories_qwen3_8b_1024 \
  --rollback-collection wikime_memories_cf_bge_m3_1024 \
  --generation-label qwen3_8b_1024 \
  --embedding-dim 1024 \
  --dry-run

# Live resumable shadow backfill (supply POSTGRES_URL, QDRANT_URL, QDRANT_API_KEY, EMBEDDING_API_KEY via RAM env)
python3 services/wikime-ai/scripts/backfill_ingestion_generation.py \
  --target-collection wikime_memories_qwen3_8b_1024 \
  --rollback-collection wikime_memories_cf_bge_m3_1024 \
  --generation-label qwen3_8b_1024 \
  --embedding-dim 1024 \
  --checkpoint-file /tmp/v1_056_qwen3_backfill_checkpoint.json

# Verify shadow generation parity & sample search
python3 services/wikime-ai/scripts/backfill_ingestion_generation.py \
  --target-collection wikime_memories_qwen3_8b_1024 \
  --rollback-collection wikime_memories_cf_bge_m3_1024 \
  --generation-label qwen3_8b_1024 \
  --embedding-dim 1024 \
  --verify-only
```

---

## Step 6 — Calibrate Qwen3 Reranker Relevance Threshold

> [!WARNING]
> **Do NOT reuse Cloudflare's `0.02` threshold** for `Qwen/Qwen3-Reranker-4B` (`yes_no_logit_diff_v1`).
> Run [`services/wikime-ai/scripts/calibrate_qwen3_rerank.py`](../../services/wikime-ai/scripts/calibrate_qwen3_rerank.py) against live `RerankWorker` (`22e683669bc0f0bd69640a1354a6d0aebcfeede5`) on a labeled relevant/distractor set before Step 8 (never pass `RERANK_API_KEY` on CLI argv):
> ```bash
> RERANK_API_BASE_URL="https://siddhantdeshwalwork--wikime-inference-rerankworker-serve.us-east.modal.run" \
> RERANK_API_KEY="<from-vault>" \
> python3 services/wikime-ai/scripts/calibrate_qwen3_rerank.py \
>   --input-queries /path/to/labeled_queries.json \
>   --max-candidates 50 \
>   --output /tmp/qwen3-rerank-calibration.json
> ```
> Then plug the calibrated values into:
> - `RERANK_RELEVANCE_THRESHOLD` (`wikime_rerank_relevance_threshold`)
> - `RERANK_THRESHOLD_VERSION` (`wikime_rerank_threshold_version`, replacing `uncalibrated-v1`)

---

## Step 7 — Final Write-Freeze, Cutover Dump/Restore & Incremental Backfill

1. Briefly pause writes / stop `wikime-backend`, `wikime-outbox-worker`, and `wikime-knowledge-worker`.
2. Run final PG 18 dump/restore + parity check with `--mode cutover --confirm` (saving the final dump path if desired for local inspection):
   ```bash
   (
     set +x
     read -rs -p "SOURCE_PG_PASSWORD (wikime_backup): " SOURCE_PG_PASSWORD; echo
     read -rs -p "TARGET_PG_PASSWORD (local wikime): " TARGET_PG_PASSWORD; echo
     export SOURCE_PG_PASSWORD TARGET_PG_PASSWORD

     sudo -u wikime-deploy --preserve-env=SOURCE_PG_PASSWORD,TARGET_PG_PASSWORD \
       env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
       /opt/wikime/bin/cutover-local-pg18.sh \
         --mode cutover \
         --confirm \
         --source-host ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech \
         --source-port 5432 \
         --source-db wikime \
         --source-user wikime_backup \
         --source-sslmode verify-full \
         --target-container wikime-postgres \
         --target-db wikime \
         --target-user wikime \
         --pg-image docker.io/library/postgres:18-alpine

     unset SOURCE_PG_PASSWORD TARGET_PG_PASSWORD
   )
   ```
3. Re-run `backfill_ingestion_generation.py` with the same `--checkpoint-file` to index any delta created since Step 5, then run `--verify-only` (invokes `target_store.verify_build_vector_parity(...)` across every backfilled build) and ensure exit code `0`.

---

## Step 8 — Staged Config Diffs (`main.yml` & `oci-secrets.json`)

> [!CAUTION]
> **Do NOT touch `alpha-vault-01` itself.** All existing secrets stay `ACTIVE`. Remove `NEON_APP_PASSWORD`, `NEON_MIGRATE_PASSWORD`, and `CLOUDFLARE_API_TOKEN` from `infra/config/oci-secrets.json` **only** so `scripts/authentication/validate-oci-secrets-map.py` passes.

### Staged diff: `infra/ansible/group_vars/all/main.yml`

```diff
 # Rootless Podman & PostgreSQL configuration
 wikime_podman_network: "wikime-net"
 wikime_postgres_container: "wikime-postgres"
-wikime_postgres_image: "docker.io/library/postgres:16-alpine"
-wikime_postgres_volume: "wikime_postgres_data"
-wikime_postgres_memory_limit: "512m"
+wikime_postgres_image: "docker.io/library/postgres:18-alpine"
+wikime_postgres_volume: "wikime_postgres_v18_data"
+wikime_postgres_memory_limit: "768m"
 wikime_postgres_db: "wikime"
-wikime_postgres_user: "wikime_app"
-wikime_postgres_provider: "neon"
-wikime_postgres_host: "ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech"
+wikime_postgres_user: "wikime"
+wikime_postgres_provider: "local"
+wikime_postgres_host: "wikime-postgres"
 wikime_postgres_port: 5432
-wikime_postgres_sslmode: "verify-full"
-wikime_postgres_migrate_user: "wikime_migrate"
+wikime_postgres_sslmode: "disable"
+wikime_postgres_migrate_user: "wikime"

 # Qdrant vector store & shared uploads storage
 wikime_qdrant_enabled: "true"
-wikime_qdrant_provider: "cloud"
+wikime_qdrant_provider: "local"
 wikime_qdrant_container: "wikime-qdrant"
 wikime_qdrant_image: "docker.io/qdrant/qdrant:v1.12.6"
-wikime_qdrant_volume: "wikime_qdrant_data"
+wikime_qdrant_volume: "wikime_qdrant_v2_data"
 wikime_qdrant_memory_limit: "768m"
-wikime_qdrant_url: "https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io"
-wikime_qdrant_collection_name: "wikime_memories_cf_bge_m3_1024"
+wikime_qdrant_url: "http://wikime-qdrant:6333"
+wikime_qdrant_collection_name: "wikime_memories_qwen3_8b_1024"
 wikime_embedding_dimension: 1024
@@
-wikime_embedding_provider: "cloudflare"
-wikime_rerank_provider: "cloudflare"
-wikime_embedding_model: "@cf/baai/bge-m3"
-wikime_rerank_model: "@cf/baai/bge-reranker-base"
-wikime_rerank_relevance_threshold: "0.02"
+wikime_embedding_provider: "modal-qwen3"
+wikime_rerank_provider: "modal-qwen3"
+wikime_embedding_model: "Qwen/Qwen3-Embedding-8B"
+wikime_rerank_model: "Qwen/Qwen3-Reranker-4B"
+wikime_embedding_api_base_url: "https://siddhantdeshwalwork--wikime-inference-embedworker-serve.us-east.modal.run"
+wikime_embedding_model_version: "1d8ad4ca9b3dd8059ad90a75d4983776a23d44af"
+wikime_rerank_api_base_url: "https://siddhantdeshwalwork--wikime-inference-rerankworker-serve.us-east.modal.run"
+wikime_rerank_model_version: "22e683669bc0f0bd69640a1354a6d0aebcfeede5"
+wikime_rerank_relevance_threshold: "<CALIBRATED_THRESHOLD>"
+wikime_rerank_threshold_version: "<CALIBRATED_VERSION>"
+wikime_rerank_scoring_method: "yes_no_logit_diff_v1"
+wikime_embedding_request_timeout_seconds: "150"
+wikime_rerank_request_timeout_seconds: "150"
+wikime_ai_request_timeout_seconds: "180"
+wikime_ai_stream_timeout_seconds: "210"
@@
 # Independent DataOps encrypted Neon backup timer (V1_033; private key held off-host only)
-wikime_backup_enabled: "true"
+wikime_backup_enabled: "false"
```

### Staged diff: `infra/config/oci-secrets.json`

```diff
   "secrets": {
-    "NEON_APP_PASSWORD": {
-      "secret_name": "alpha-home-01-wikime-neon-app-password",
-      "required": "when:POSTGRES_PROVIDER=neon",
-      "targets": ["backend", "worker"]
-    },
-    "NEON_MIGRATE_PASSWORD": {
-      "secret_name": "alpha-home-01-wikime-neon-migrate-password",
-      "required": "when:POSTGRES_PROVIDER=neon",
-      "targets": ["migrate"]
-    },
+    "POSTGRES_PASSWORD": {
+      "secret_name": "alpha-home-01-wikime-postgres-password",
+      "required": "when:POSTGRES_PROVIDER=local",
+      "targets": ["postgres"]
+    },
@@
     "QDRANT_API_KEY": {
       "secret_name": "alpha-home-01-wikime-qdrant-01",
       "required": "when:QDRANT_ENABLED=true",
-      "targets": ["migrate", "backend", "ai", "knowledge_worker"]
+      "targets": ["qdrant", "migrate", "backend", "ai", "knowledge_worker"]
     },
     "NVIDIA_API_KEY": {
       "secret_name": "alpha-home-01-wikime-nvidia-api-key",
       "required": "when:AI_ENABLED=true",
       "targets": ["ai", "knowledge_worker"]
     },
-    "CLOUDFLARE_API_TOKEN": {
-      "secret_name": "alpha-home-01-wikime-cloudflare-api-token",
-      "required": "when_any:EMBEDDING_PROVIDER=cloudflare,RERANK_PROVIDER=cloudflare",
-      "targets": ["ai", "knowledge_worker"]
+    "EMBEDDING_API_KEY": {
+      "secret_name": "alpha-home-01-wikime-embedding-api-key",
+      "required": "when:EMBEDDING_PROVIDER=modal-qwen3",
+      "targets": ["ai", "knowledge_worker"]
+    },
+    "RERANK_API_KEY": {
+      "secret_name": "alpha-home-01-wikime-rerank-api-key",
+      "required": "when:RERANK_PROVIDER=modal-qwen3",
+      "targets": ["ai"]
     },
     "AI_INTERNAL_TOKEN": {
       "secret_name": "alpha-home-01-wikime-ai-internal-token",
       "required": "when:AI_ENABLED=true",
       "targets": ["backend", "ai"]
     }
   },
   "derived": {
     "POSTGRES_URL": {
       "type": "postgres_url",
+      "host_default": "wikime-postgres",
       "port_default": 5432,
-      "app_password_key": "NEON_APP_PASSWORD",
-      "migrate_password_key": "NEON_MIGRATE_PASSWORD",
-      "sslmode_default": "verify-full",
+      "password_key": "POSTGRES_PASSWORD",
       "targets": ["migrate", "backend", "worker", "ai", "knowledge_worker"]
     }
   },
   "secret_keys": [
-    "NEON_APP_PASSWORD",
-    "NEON_MIGRATE_PASSWORD",
+    "POSTGRES_PASSWORD",
     "POSTGRES_URL",
     "JWT_SECRET",
     "OWNER_PASSWORD_HASH",
     "RESEND_API_KEY",
     "RESEND_WEBHOOK_SECRET",
     "GOOGLE_CLIENT_SECRET",
     "QDRANT_API_KEY",
     "NVIDIA_API_KEY",
-    "CLOUDFLARE_API_TOKEN",
+    "EMBEDDING_API_KEY",
+    "RERANK_API_KEY",
     "AI_INTERNAL_TOKEN"
   ],
```

Validate immediately after editing:

```bash
python3 scripts/authentication/validate-oci-secrets-map.py
bash scripts/ci/pre-push-check.sh --all
```

---

## Step 9 — Disable `wikime-neon-backup.timer`

Keep `infra/scripts/neon-backup-dataops.py` in the repository; disable only the host timer (local off-host backups are deferred):

```bash
sudo systemctl disable --now wikime-neon-backup.timer
sudo systemctl status wikime-neon-backup.timer --no-pager || true
```

---

## Step 10 — Post-Cutover Verification Checklist

- [ ] **Health & readiness:** `curl -fsS https://wikime.dev/healthz` and backend/AI `/readyz` return `200` (with `wikime-postgres`, `wikime-qdrant`, and `wikime-redis` healthy).
- [ ] **Live upload -> `INDEXED` -> `/chat`:** Upload a fresh test note, confirm `knowledge_jobs` completes to `INDEXED` with embeddings in `wikime_memories_qwen3_8b_1024`, then ask a question via `/chat` verifying grounded citations and Modal reranking logs (`modal app logs wikime-inference`).
- [ ] **Deploy-independence check:** Record DB container IDs and `StartedAt` timestamps before and after running `pull-deploy.sh` — all three must remain **identical**:
  ```bash
  BEFORE="$(sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
    podman inspect -f '{{.Name}} {{.Id}} {{.State.StartedAt}}' wikime-postgres wikime-qdrant wikime-redis)"
  sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" /opt/wikime/bin/pull-deploy.sh
  AFTER="$(sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
    podman inspect -f '{{.Name}} {{.Id}} {{.State.StartedAt}}' wikime-postgres wikime-qdrant wikime-redis)"
  diff -u <(printf '%s\n' "$BEFORE") <(printf '%s\n' "$AFTER")
  ```
- [ ] **Restart resilience check:** Restart `wikime-postgres` and `wikime-qdrant` and verify data persists and `/readyz` recovers cleanly:
  ```bash
  sudo -u wikime-deploy env XDG_RUNTIME_DIR="/run/user/$(id -u wikime-deploy)" \
    systemctl --user restart wikime-postgres wikime-qdrant
  ```
- [ ] **Zero outbound cloud DB/retrieval calls:** Inspect `wikime-backend`, `wikime-ai`, and `wikime-knowledge-worker` logs and confirm zero requests to `*.neon.tech`, `*.cloud.qdrant.io`, or `api.cloudflare.com`.

---

## Step 11 — Instant Rollback (Back to Neon + Qdrant Cloud + Cloudflare)

Because **Neon, Qdrant Cloud, Cloudflare Workers AI, and all `alpha-vault-01` secrets remain intact and untouched**, rollback is a pure config revert:

1. Revert the Step 8 commit changing `infra/ansible/group_vars/all/main.yml` and `infra/config/oci-secrets.json` (restores `POSTGRES_PROVIDER=neon`, `QDRANT_PROVIDER=cloud`, `wikime_memories_cf_bge_m3_1024`, `EMBEDDING_PROVIDER=cloudflare`, `RERANK_PROVIDER=cloudflare`, `RERANK_RELEVANCE_THRESHOLD=0.02`, `wikime_backup_enabled="true"`, and `NEON_*` / `CLOUDFLARE_API_TOKEN` mappings).
2. Re-enable `wikime-neon-backup.timer` (`sudo systemctl enable --now wikime-neon-backup.timer`).
3. Re-run `ansible-playbook` / `pull-deploy.sh` so containers receive the cloud env targets again.
4. Keep `wikime_postgres_v18_data` and `wikime_qdrant_v2_data` stopped (not deleted) for forensic comparison; note that any writes committed exclusively to local PG 18 after Step 7 will not automatically exist on Neon.
