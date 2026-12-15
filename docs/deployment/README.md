# WikiMe Platform Deployment Hub

WikiMe deploys autonomously from GitHub `main` to a single Oracle Linux 9 VPS running rootless Podman behind Caddy (`wikime.dev`) with **zero inbound CI SSH credentials** and **RAM-backed OCI Vault secret injection**.

---

## 1. End-to-End Release Pipeline

```text
GitHub push to main
  ├─► infra-check & prepare-source (format + Trivy secret scan)
  ├─► build-images (native linux/amd64 on ubuntu-latest + native linux/arm64 on ubuntu-24.04-arm)
  └─► publish-manifests ─► GHCR :production, :sha-<sha>, :latest + SLSA provenance attestations
                                │
                                ▼ (polled every 2 min)
Oracle Linux 9 VPS (wikime-deploy systemd user)
  ├─► wikime-auto-deploy.timer ─► pull-deploy.sh
  │     ├─ Checks OCI Vault preflight (--check-only --versions-file)
  │     ├─ Pulls :production, verifies matching org.opencontainers.image.revision across all 4 images
  │     └─ Resolves immutable @sha256: digests; triggers deploy.sh only on digest/secret/health drift
  └─► deploy.sh (flock-locked)
        ├─ Fetches scoped 0600 env files into RAM ($XDG_RUNTIME_DIR / /dev/shm) via fetch-oci-secrets.py
        ├─ Runs wikime-db-migrate (migrate + seed-owner) against active POSTGRES_PROVIDER (wikime-postgres PG 16.16 on local; Neon alpha-home-01-wikime-postgres PG 18 direct TLS on neon) & wikime-qdrant
        ├─ Launches & probes candidate containers (127.0.0.1:18100, 127.0.0.1:13001, internal wikime-ai)
        ├─ Swaps production containers (wikime-backend:8100 + wikime_uploads_data, wikime-web:3001, wikime-outbox-worker, wikime-knowledge-worker, wikime-ai)
        └─ Verifies loopback + live HTTPS routes via healthcheck.sh (auto-rolls back to previous.env on failure)
```

---

## 2. Pipeline Stages

1. **Quality Gates & Native Dual-Arch CI (`.github/workflows/ci-deploy.yml`)**
   - `infra-check` validates `infra/config/oci-secrets.json`, runs `test_fetch_oci_secrets.py`, `test_pull_deploy.sh`, `test_deploy_oci_vault.sh`, `shellcheck`, and `ansible-playbook --syntax-check`.
   - `prepare-source` runs `pnpm format:check` on `services/wikime-web` and Trivy secret scanning (`exit-code: 1`), plus unit/integration test gates across `wikime-web`, `wikime-db`, `wikime-backend`, and `wikime-ai`.
   - On `push` to `main`, `build-images` builds `wikime-web`, `wikime-backend`, `wikime-ai`, and `wikime-db-migrate` natively on `ubuntu-latest` (`amd64`) and `ubuntu-24.04-arm` (`arm64`) with zero QEMU emulation (building Python services with `context: .` to include shared `wikime_db`) and pushes architecture digests to GHCR.
2. **GHCR Multi-Arch Manifests & Provenance**
   - `publish-manifests` merges `amd64` and `arm64` digests with `docker buildx imagetools create` into multi-arch `:sha-<COMMIT_SHA>`, `:production`, and `:latest` tags for `wikime-web`, `wikime-backend`, `wikime-ai`, and `wikime-db-migrate` and pushes build provenance attestations (`actions/attest-build-provenance@v4`, configured with `continue-on-error: true` so upstream Sigstore transparency-log 500s do not block manifest publication) using `GITHUB_TOKEN`.
3. **2-Minute Pull Poller (`wikime-auto-deploy.timer` -> `pull-deploy.sh`)**
   - Under `wikime-deploy`, `wikime-auto-deploy.timer` invokes `/opt/wikime/bin/pull-deploy.sh` every 2 minutes (locked via `/opt/wikime/releases/pull.lock`).
   - Verifies OCI Vault reachability and records current secret version numbers, pulls `:production` manifests, ensures all four images share the same `org.opencontainers.image.revision`, and resolves immutable `@sha256:` digests.
   - Exits cleanly if image digests, `OCI_VAULT_ENABLED`, `current-secrets.json`, and container running states all match `/opt/wikime/releases/current.env`; otherwise hands off pinned digests and `OCI_PIN_VERSIONS_FILE` to `deploy.sh`.
4. **RAM-Backed OCI Secret Injection (`fetch-oci-secrets.py`)**
   - Uses host `python39-oci-sdk` (`InstancePrincipalsSecurityTokenSigner`) against `alpha-vault-01` (`ap-mumbai-1`) and `infra/config/oci-secrets.json`.
   - Supports `POSTGRES_PROVIDER=local|neon` and `POSTGRES_SSLMODE` (`disable` on `local`, `verify-full` on `neon`). Since `V1_033` Phase 3 cutover (`2026-12-11`), `V1_045`, and `V1_047`, production runs on Neon `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, **PostgreSQL 18.7**) with `POSTGRES_PROVIDER=neon`, Qdrant Cloud (`QDRANT_PROVIDER=cloud`, `QDRANT_ENABLED=true`), and v1 AI/RAG (`AI_ENABLED=true`, `KNOWLEDGE_RAG_ENABLED=true`, `KNOWLEDGE_ACCURACY_V2_ENABLED=false`), mapping active Neon, auth, Qdrant (`QDRANT_API_KEY`), and AI (`NVIDIA_API_KEY`, `AI_INTERNAL_TOKEN`) secrets in `oci-secrets.json`.
   - Materializes least-privilege `0600` env files (`backend.env`, `worker.env`, `knowledge-worker.env`, `ai.env`, `migrate.env`, `web.env`, `postgres.env` via `--target postgres` when `POSTGRES_PROVIDER=local`, and `qdrant.env` via `--target qdrant`) solely in RAM-backed `$XDG_RUNTIME_DIR` or `/dev/shm` and cleans up temporary directories on exit.
5. **Health-Gated Rollout & Automatic Rollback (`deploy.sh` + `healthcheck.sh`)**
   - Acquires `/opt/wikime/releases/deploy.lock`, runs preflight checks (`bootstrap.version == 1`, >= 2 GB free under `/opt/wikime`, `wikime-postgres` healthy when `POSTGRES_PROVIDER=local`, local `wikime-qdrant` healthy when `KNOWLEDGE_RAG_ENABLED=true` and `QDRANT_PROVIDER=local` — skipped on `cloud`), snapshots `/opt/wikime/releases/previous.env`, runs `migrate` (PostgreSQL DDL + Qdrant `wikime_memories_v1_2048` setup) and idempotent `seed-owner`, and validates candidate containers (`127.0.0.1:18100` backend, `127.0.0.1:13001` web, `wikime-ai` `/healthz`, plus synthetic `401` login probe on `healthcheck-probe@wikime.dev`).
   - Replaces `wikime-backend` (`127.0.0.1:8100`, mounting `wikime_uploads_data`), `wikime-web` (`127.0.0.1:3001`), `wikime-outbox-worker`, `wikime-knowledge-worker` (mounting `wikime_uploads_data`), and `wikime-ai` (unpublished on `wikime-net`), then verifies loopback health, worker healthchecks, `wikime-ai` health, and public HTTPS routes through Caddy. Both background workers (`wikime-outbox-worker` and `wikime-knowledge-worker`) use `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff (`360s` max on Neon) to support Neon Free auto-suspend cleanly.
   - If activation or live verification fails after rollback is armed, `deploy.sh` writes diagnostics to `/opt/wikime/logs/failed-<timestamp>.log`, restores `previous.env` containers (and prior local DB password if rotated on `local`), re-verifies health, and exits non-zero. On `neon`, `deploy.sh` skips local `wikime-postgres` waits/role rotation and guards against silent provider rollback across cutover (see [`docs/database/neon-migration-runbook.md`](../database/neon-migration-runbook.md)).
   - Feature-flagged rollout uses `KNOWLEDGE_RAG_ENABLED` so knowledge ingestion/chat routes and worker/AI services can be safely gated.
6. **Independent Backup & Observability Boundary (DataOps + Pulse)**
   - Independent DataOps one-shot backups (`alpha-home-01`, read-only `wikime_backup` role over direct TLS using matching PG 18 `pg_dump`/`pg_restore` client tools) export registered cloud databases (`alpha-home-01-wikime-postgres` / `flat-brook-78326106`, PostgreSQL 18) to OCI Object Storage `alpha-database-backups` and verify isolated restores; Pulse consumes only a local read-only status contract with zero credentials or control authority.

---

## 3. Canonical Files & Cross-Links

- [`infra/README.md`](../../infra/README.md) — Ansible bootstrap, host layout (`/opt/wikime`), Vault config, and VPS operational/rollback commands
- [`.github/workflows/ci-deploy.yml`](../../.github/workflows/ci-deploy.yml) — CI validation, native `amd64`/`arm64` builds, GHCR `:production` manifest merge, and provenance attestation
- [`infra/scripts/pull-deploy.sh`](../../infra/scripts/pull-deploy.sh) — 2-minute GHCR & OCI Vault poller
- [`infra/scripts/deploy.sh`](../../infra/scripts/deploy.sh) — `flock`-locked health-gated rollout and automatic rollback orchestrator
- [`infra/scripts/healthcheck.sh`](../../infra/scripts/healthcheck.sh) — Reusable HTTP/JSON health probe helpers
- [`infra/scripts/fetch-oci-secrets.py`](../../infra/scripts/fetch-oci-secrets.py) — OCI Instance Principal secret fetcher, validator, `POSTGRES_URL` deriver, and RAM-backed env writer
- [`docs/authentication/vault.md`](../authentication/vault.md) — OCI Vault secret taxonomy, naming standards, and least-privilege target rules
- [`docs/database/README.md`](../database/README.md) — Datastore topology, live vs. target Neon status, and DataOps + Pulse read-only boundary
- [`docs/database/neon-migration-runbook.md`](../database/neon-migration-runbook.md) — End-to-end Neon PostgreSQL cutover, `pgcopydb --follow` rehearsal, fallback, and 14-day hold runbook
