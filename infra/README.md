# WikiMe Infrastructure & Production Deployment

> **Related Documentation:** [Platform Deployment Hub](../docs/deployment/README.md) · [Database Architecture Hub](../docs/database/README.md) · [Neon Migration Runbook](../docs/database/neon-migration-runbook.md) · [Secrets & Vault Architecture](../docs/authentication/vault.md) · [Auth & Secret Runbooks](../docs/authentication/runbooks/) · [Auth & Vault Scripts](../scripts/authentication/)

Production runs on a single Oracle Linux 9 VPS (`alpha-home-01`) using **rootless Podman** (`wikime-deploy` user with systemd lingering) behind **Caddy** (`wikime.dev` TLS reverse proxy):

- `wikime-postgres` (`postgres:16-alpine` / **PostgreSQL 16.16**, managed via Podman Quadlet `wikime-postgres.service`) on internal bridge network `wikime-net` with persistent volume `wikime_postgres_data` — **remains the active live production database until `V1_033` Phase 3 cutover completes** (`wikime_postgres_provider: "local"`). Target cloud PostgreSQL is Neon **PostgreSQL 18** (`alpha-home-01-wikime-postgres`, `flat-brook-78326106`, `aws-ap-southeast-1`, `wikime`, direct TLS `sslmode=verify-full`, roles `wikime_app` / `wikime_migrate` / `wikime_backup`, migrated from PG 16.16 via pinned ARM64 PG 18 `pg_dump`/`pg_restore`).
- `wikime-qdrant` (`qdrant/qdrant`, managed via Podman Quadlet `wikime-qdrant.service`) on `wikime-net` with persistent volume `wikime_qdrant_data` and `QDRANT_API_KEY` authentication (2,048-dim `wikime_memories_v1_2048`); target cloud vector store is Qdrant Cloud (free single-node tier, TLS + API key), gated on DataOps snapshot/restore verification before cloud vector cutover.
- `wikime-backend` bound strictly to `127.0.0.1:8100` (`/healthz` and `/api/v1/*` proxied by Caddy) and mounting private volume `wikime_uploads_data`
- `wikime-outbox-worker` (`python -m app.auth.worker`) running on `wikime-net` for lease-based asynchronous email outbox delivery & reconciliation (`min_size=0`, `max_inactive_connection_lifetime=60s`, adaptive idle polling backoff up to `360s` max on Neon for Neon Free auto-suspend compatibility)
- `wikime-knowledge-worker` (`python -m app.knowledge.worker`) running on `wikime-net` and mounting `wikime_uploads_data` for PostgreSQL `knowledge_jobs` extraction, AI analysis, Qdrant indexing, and 7-day draft cleanup (`min_size=0`, `max_inactive_connection_lifetime=60s`, adaptive idle polling backoff up to `360s` max on Neon for Neon Free auto-suspend compatibility)
- `wikime-ai` running on `wikime-net` (`:8080`, unpublished on host, `X-Internal-Service-Token`) for direct NVIDIA NIM HTTP adapters, structuring, conflict comparison, and hybrid RAG SSE streaming
- `wikime-web` bound strictly to `127.0.0.1:3001` (all other routes proxied by Caddy)
- `wikime-db-migrate` run as one-shot `migrate` and `seed-owner` jobs during deployment (PostgreSQL DDL + Qdrant collection initialization)
- `podman-restart.service` enabled under `wikime-deploy` to restart `unless-stopped` containers on reboot
- `wikime-auto-deploy.timer` polling GHCR and OCI Vault every 2 minutes via `wikime-auto-deploy.service` -> `/opt/wikime/bin/pull-deploy.sh` -> `/opt/wikime/bin/deploy.sh`

Host directory layout under `/opt/wikime`:

- `/opt/wikime/bootstrap.version` (`BOOTSTRAP_VERSION=1`)
- `/opt/wikime/env/prod.env` (mode `0600`, rendered by Ansible; secret-free when `wikime_oci_vault_enabled: "true"`)
- `/opt/wikime/env/oci-vault.env` (mode `0640`, rendered by Ansible; non-secret OCI Vault OCID/region config)
- `/opt/wikime/config/oci-secrets.json` (mode `0640`, non-secret env-var-to-OCI-secret-name mapping)
- `/opt/wikime/env/openbao.env` (mode `0600`, rendered by Ansible when `wikime_openbao_enabled: "true"`)
- `/opt/wikime/bin/pull-deploy.sh`, `/opt/wikime/bin/deploy.sh`, `/opt/wikime/bin/fetch-oci-secrets.py`, and `/opt/wikime/bin/healthcheck.sh`
- `/opt/wikime/releases/` (`deploy.lock`, `current.env`, `previous.env`)
- `/opt/wikime/logs/` (`failed-*.log`, `candidate-failed-*.log`)

---

## 1. One-Time Server Bootstrap (Ansible)

Provision the host manually before enabling automated deployments:

```bash
cd infra/ansible
cp inventory/hosts.example.yml inventory/hosts.yml
cp group_vars/all/vault.example.yml group_vars/all/vault.yml
# Edit inventory/hosts.yml and group_vars/all/vault.yml, then encrypt the vault:
ansible-vault encrypt group_vars/all/vault.yml

ansible-playbook -i inventory/hosts.yml playbooks/bootstrap.yml --ask-vault-pass
```

The playbook configures firewalld (`80/tcp`, `443/tcp`, `443/udp`, `22/tcp`), SSH hardening, Caddy (`infra/ansible/playbooks/templates/Caddyfile.j2`, including unbuffered `/api/v1/chat` SSE and `>= 25 MiB` upload limits), the `wikime-deploy` rootless Podman user with systemd lingering, `wikime-net`, persistent volumes (`wikime_postgres_data`, `wikime_qdrant_data`, `wikime_uploads_data`), Quadlets `wikime-postgres.service` and `wikime-qdrant.service`, `podman-restart.service`, `wikime-auto-deploy.service` + `wikime-auto-deploy.timer`, `/opt/wikime/env/prod.env` (`0600`), `/opt/wikime/bin/*`, `/opt/wikime/bootstrap.version`, and optional GHCR credentials / deploy SSH key if provided.

---

## 2. Ansible Vault Variables & Argon2id Hash Generation

Variables in `infra/ansible/group_vars/all/vault.yml` (see `vault.example.yml`):

| Variable | Requirement | Purpose |
| --- | --- | --- |
| `vault_postgres_password` | Required | PostgreSQL password for user `wikime` |
| `vault_jwt_secret` | Required | >=32-char random HS256 signing key (`openssl rand -hex 32`) |
| `vault_owner_email` | Required | Initial owner email address |
| `vault_owner_password_hash` | Required | Argon2id password hash for the initial owner |
| `vault_deploy_ssh_public_key` | Optional | Ed25519 public key for `wikime-deploy`; not needed for zero-SSH pull deployment |
| `vault_ghcr_username` | Optional | GitHub username/org for `podman login` fallback when GHCR packages are private |
| `vault_ghcr_read_token` | Optional | Read-only PAT (`read:packages`) fallback when GHCR packages are private |
| `vault_resend_api_key` | Required when `wikime_resend_enabled: "true"` | Server-side Resend API key for verification & welcome emails (never `NEXT_PUBLIC_*`) |
| `vault_google_client_id` | Required when `wikime_google_oauth_enabled: "true"` | Google OIDC OAuth 2.0 Client ID |
| `vault_google_client_secret` | Required when `wikime_google_oauth_enabled: "true"` | Google OIDC OAuth 2.0 Client Secret (server-side only) |
| `vault_github_client_id` | Required when `wikime_github_oauth_enabled: "true"` | GitHub OAuth App Client ID |
| `vault_github_client_secret` | Required when `wikime_github_oauth_enabled: "true"` | GitHub OAuth App Client Secret (server-side only) |
| `vault_openbao_role_id` | Required when `wikime_openbao_enabled: "true"` | OpenBao AppRole `role_id` for deployment-time KV v2 secret injection |
| `vault_openbao_secret_id` | Required when `wikime_openbao_enabled: "true"` | OpenBao AppRole `secret_id` for deployment-time KV v2 secret injection |

Public GHCR packages (`wikime-web`, `wikime-backend`, `wikime-ai`, `wikime-db-migrate`) can be pulled anonymously without `vault_ghcr_username` or `vault_ghcr_read_token`. Leave the optional variables unset/empty unless using private GHCR packages or granting direct SSH access to `wikime-deploy`.

Generate `vault_owner_password_hash` locally using Python `argon2-cffi` without exposing the password in shell history:

```bash
python3 -m pip install --user argon2-cffi
python3 -c 'import getpass; from argon2 import PasswordHasher; print(PasswordHasher().hash(getpass.getpass("Owner password: ")))'
```

Wrap the resulting `$argon2id$v=19$...` string in YAML quotes in `vault.yml`.

### Email Verification (Resend) & Social OAuth (Google / GitHub) Provisioning

In `infra/ansible/group_vars/all/main.yml`, Resend, Google OIDC (`alpha-home-01-wikime-web-client`, `wikime_google_oauth_enabled: "true"`), and OCI Vault are enabled for production, while GitHub OAuth remains disabled until its credentials are provisioned. When a feature is enabled, `playbooks/bootstrap.yml` checks its required configuration before rendering host files.

1. **Resend Transactional Email (`wikime.dev`) — Separate OTP & Welcome Senders**:
   - In the Resend dashboard, add and verify the `wikime.dev` domain (configure the required **SPF** and **DKIM** DNS records) so both sender identities are authorized:
     - `RESEND_FROM_EMAIL`: `WikiMe <no-reply@wikime.dev>` (`wikime_resend_from_email`) — used for signup OTP verification codes.
     - `RESEND_WELCOME_FROM_EMAIL`: `WikiMe <welcome-no-reply@wikime.dev>` (`wikime_resend_welcome_from_email`) — used for post-verification welcome emails dispatched by `wikime-outbox-worker`.
   - The production sending-scoped key is `alpha-home-01-wikime-resend-api-key` in OCI Vault and is injected only into backend and worker runtime env files. Never expose it via `NEXT_PUBLIC_*`.
   - Outbox worker tuning defaults (`OUTBOX_WORKER_POLL_SECONDS=5`, `OUTBOX_WORKER_BATCH_SIZE=10`, `OUTBOX_WORKER_LEASE_SECONDS=60`, `OUTBOX_MAX_ATTEMPTS=5`) can be adjusted in `group_vars/all/main.yml`. On Neon, `wikime-outbox-worker` and `wikime-knowledge-worker` use `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff (`360s` max on Neon) so idle workers release connections and allow Neon Free compute auto-suspend cleanly.

2. **Google OIDC (`Google Cloud Console`)**:
   - Configure the Google OAuth consent screen and create a **Web application** OAuth 2.0 Client ID under **APIs & Services -> Credentials**.
   - Register Authorized Redirect URIs:
     - Production: `https://wikime.dev/api/v1/auth/oauth/google/callback`
     - Local development: `http://localhost:3001/api/v1/auth/oauth/google/callback`
   - Production uses the OAuth 2.0 Web client `alpha-home-01-wikime-web-client` with `wikime_google_oauth_enabled: "true"` and non-secret `wikime_google_client_id` configured in `group_vars/all/main.yml`; `GOOGLE_CLIENT_SECRET` is injected from OCI Vault `alpha-home-01-wikime-google-client-secret` exclusively into `backend` (when OCI Vault is disabled, store fallback credentials in `vault_google_client_id` and `vault_google_client_secret` inside `group_vars/all/vault.yml`).

3. **GitHub OAuth (`GitHub Developer Settings`)**:
   - Under **Settings -> Developer settings -> OAuth Apps**, register OAuth applications (GitHub supports a single callback URL per OAuth App, so use separate Production and Local Dev apps):
     - Production Authorization callback URL: `https://wikime.dev/api/v1/auth/oauth/github/callback`
     - Local development Authorization callback URL: `http://localhost:3001/api/v1/auth/oauth/github/callback`
   - Store the production app credentials in `vault_github_client_id` and `vault_github_client_secret` inside `group_vars/all/vault.yml`, then set `wikime_github_oauth_enabled: "true"` in `group_vars/all/main.yml`.

4. **OCI Vault Instance Principal Secret Injection (Recommended)**:
   - See [Secrets & Vault Architecture](../docs/authentication/vault.md), [Auth & Secret Runbooks](../docs/authentication/runbooks/), and [Auth & Vault Scripts](../scripts/authentication/) for full key governance and rotation procedures.
   - Uses host-installed `python39-oci-sdk` with OCI Instance Principal authentication (`InstancePrincipalsSecurityTokenSigner`) and `SecretsClient.get_secret_bundle_by_name` against `alpha-vault-01` (`ap-mumbai-1`). No OCI CLI or in-container OCI SDK is needed.
   - Non-sensitive mapping lives in `infra/config/oci-secrets.json` (`/opt/wikime/config/oci-secrets.json`) under an **active-keys-only** rule (only actively consumed WikiMe secrets are mapped and fetched per enabled feature flags), and non-secret config lives in `/opt/wikime/env/oci-vault.env` and `/opt/wikime/env/prod.env`.
   - Active production secrets on `alpha-home-01` (currently `POSTGRES_PROVIDER=local`) map `POSTGRES_PASSWORD` (`alpha-home-01-wikime-postgres-password`), `JWT_SECRET`, `OWNER_PASSWORD_HASH`, `RESEND_API_KEY`, `GOOGLE_CLIENT_SECRET` (`alpha-home-01-wikime-google-client-secret`, `backend` only), and—when `KNOWLEDGE_RAG_ENABLED=true`—`NVIDIA_API_KEY` (`alpha-home-01-wikime-nvidia-api-key`, `ai` only), `AI_INTERNAL_TOKEN` (`alpha-home-01-wikime-ai-internal-token`, `backend`, `knowledge-worker`, `ai`), and `QDRANT_API_KEY` (`alpha-home-01-wikime-qdrant-api-key`, `migrate`, `knowledge-worker`, `ai`, `qdrant`) to the `alpha-home-01-wikime-*` OCI secrets. `alpha-global-nvidia-api-key` is unrelated to WikiMe (WikiMe uses host-scoped `alpha-home-01-wikime-nvidia-api-key`), and legacy `global-nvidia-api-key` is non-compliant with the `alpha-*` secret naming standard; neither is mapped in `oci-secrets.json`. `GITHUB_CLIENT_SECRET` remains disabled and unmapped while `GITHUB_OAUTH_ENABLED=false`.
   - **Neon Cutover (`POSTGRES_PROVIDER=local|neon`):** `infra/ansible/group_vars/all/main.yml` exposes `wikime_postgres_provider` (`"local"` until Phase 3 cutover), `wikime_postgres_host`, `wikime_postgres_port`, `wikime_postgres_sslmode` (`"disable"` on `local`, `"verify-full"` on `neon`), and `wikime_postgres_migrate_user`. Target Neon `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, `aws-ap-southeast-1`, direct endpoint `ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`) runs **PostgreSQL 18** (migrated from local **PostgreSQL 16.16** via pinned ARM64 PG 18 `pg_dump`/`pg_restore`). Neon secrets (`alpha-home-01-wikime-neon-app-password` for `wikime_app` on `backend`/`worker`/`knowledge_worker`/`ai`, and `alpha-home-01-wikime-neon-migrate-password` for `wikime_migrate` on `migrate`) are provisioned in `alpha-vault-01` at Phase 2/3 and added to `oci-secrets.json` only at Phase 3 cutover, keeping `oci-secrets.json` active-only until cutover. See [`docs/database/neon-migration-runbook.md`](../docs/database/neon-migration-runbook.md) for the PG 16.16 -> PG 18 rehearsed write-paused `pg_dump`/`pg_restore` cutover, irreversible post-write rollback boundary, and 14-day `wikime_postgres_data` hold.
   - **DataOps & Pulse Boundary:** Independent DataOps backups run on `alpha-home-01` under their own OS user using read-only `wikime_backup` (`alpha-home-01-wikime-neon-backup-password`, excluded from WikiMe `oci-secrets.json`) and matching PG 18 `pg_dump`/`pg_restore` client tools, pushing encrypted generations to OCI `alpha-database-backups`. Pulse consumes only a local read-only status contract with zero credentials or backup/restore authority.
   - The host's OCI Instance Principal retrieves and validates only the active enabled secrets; app containers never use OCI credentials or call Vault. Scoped `0600` env files exist only in RAM-backed `$XDG_RUNTIME_DIR` or `/dev/shm` during deployment. `backend` receives `POSTGRES_URL`, `POSTGRES_PASSWORD`, `JWT_SECRET`, enabled `RESEND_API_KEY` / OAuth secrets, and `AI_INTERNAL_TOKEN`; `worker` (`wikime-outbox-worker`) receives `POSTGRES_URL`, `POSTGRES_PASSWORD`, `JWT_SECRET`, and `RESEND_API_KEY`; `knowledge-worker` (`wikime-knowledge-worker`) receives `POSTGRES_URL`, `POSTGRES_PASSWORD`, `AI_INTERNAL_TOKEN`, and `QDRANT_API_KEY`; `ai` (`wikime-ai`) receives `POSTGRES_URL`, `POSTGRES_PASSWORD`, `NVIDIA_API_KEY`, `AI_INTERNAL_TOKEN`, and `QDRANT_API_KEY`; `migrate` receives `POSTGRES_URL`, `POSTGRES_PASSWORD`, `OWNER_PASSWORD_HASH`, and `QDRANT_API_KEY`; `web` receives only non-secret `web_allowed_keys`. The PostgreSQL and Qdrant Quadlets fetch only their scoped secrets via `--target postgres` and `--target qdrant`. If RAM storage or Vault is unavailable, deployment fails before changing running containers.
   - The two-minute timer compares image digests and OCI secret version numbers with the last successful release. A changed image or secret version causes a health-gated deployment. Updating a Vault value does not generate a new key; it applies the new CURRENT version at the next successful poll. An existing owner's login hash is not overwritten by `seed-owner`.
   - To verify vault access safely without writing files or printing values:
     ```bash
     python3 /opt/wikime/bin/fetch-oci-secrets.py \
       --base-env /opt/wikime/env/prod.env \
       --map /opt/wikime/config/oci-secrets.json \
       --vault-env /opt/wikime/env/oci-vault.env \
       --check-only
     ```
   - Preserve `wikime_postgres_data`. The new OCI PostgreSQL password differs from the existing database role password, so the first cutover requires a verified backup and a coordinated role password change; changing `POSTGRES_PASSWORD` alone does not update an initialized database. Later database password version changes use a locked role update, candidate checks, and restoration of the previous password and containers on failure. The previous OCI version must remain readable for rollback.
   - For first cutover, run Ansible with `-e wikime_auto_deploy_enabled=false` to stop the timer before staging changes. Preserve the legacy `prod.env` as a mode-0600 file in the deploy user's RAM-backed runtime directory **before** Ansible renders its secret-free replacement; supply its path through `LEGACY_ENV_FILE` to the first controlled deploy. Run `--check-only` against the rendered host configuration, then perform the controlled deployment with current immutable image digests. Verify database, HTTP, worker, and email health before rerunning Ansible with the timer enabled. Do not remove the PostgreSQL volume.
   - `wikime_postgres_restart_requested` defaults to false so staging a changed Quadlet does not restart the database before validation. Set it true only for an intentional controlled restart, then return it to false. To revert to Ansible-rendered `prod.env` after a database password change, first ensure its password matches the live database role; setting `OCI_VAULT_ENABLED=false` alone is not a complete rollback.

5. **OpenBao AppRole Deployment-Time Secret Injection (Legacy / Optional)**:
   - By default `wikime_openbao_enabled: "false"` preserves the existing Ansible Vault `/opt/wikime/env/prod.env` flow with zero changes.
   - To fetch runtime overrides (such as `RESEND_API_KEY`, `JWT_SECRET`, or OAuth client secrets) from an internal OpenBao instance at deployment time:
     - Configure `wikime_openbao_enabled: "true"`, `wikime_openbao_addr` (default `https://bao.alpha.internal:8200`), `wikime_openbao_ip` (`10.0.0.143`), `wikime_openbao_hosts_aliases` (`bao.alpha.internal alpha-infra-private`), `wikime_openbao_secret_path` (default `apps/data/wikimi/prod/backend`), `wikime_openbao_ca_cert_dest` (`/etc/pki/ca-trust/source/anchors/alpha-ca.crt`), and optionally `wikime_openbao_ca_cert_src` in `group_vars/all/main.yml`.
     - Store `vault_openbao_role_id` and `vault_openbao_secret_id` in encrypted `group_vars/all/vault.yml`.
     - Running `bootstrap.yml` idempotently manages the `/etc/hosts` internal mapping, installs the private CA certificate and runs `update-ca-trust extract` when `wikime_openbao_ca_cert_src` is set, and renders `/opt/wikime/env/openbao.env` (`0600`).
     - During each run of `/opt/wikime/bin/deploy.sh`, `resolve_runtime_env_file()` authenticates via `POST ${OPENBAO_ADDR}/v1/auth/approle/login`, reads `GET ${OPENBAO_ADDR}/v1/${OPENBAO_SECRET_PATH}` using `X-Vault-Token`, merges non-empty `.data.data` keys over `prod.env` into a temporary `0600` file for `podman run --env-file`, and deletes the temporary file on exit/cleanup without logging tokens or secret values.

6. **Apply Updated Environment (`/opt/wikime/env/prod.env`)**:
   - Re-run `ansible-playbook -i inventory/hosts.yml playbooks/bootstrap.yml --ask-vault-pass` to render `/opt/wikime/env/prod.env` (and `/opt/wikime/env/openbao.env` when enabled). Note `prod.env` renders `RESEND_FROM_EMAIL` and `RESEND_WELCOME_FROM_EMAIL` unquoted so Podman `--env-file` does not inject literal quote characters.
   - Recreate or redeploy `wikime-backend`, `wikime-outbox-worker`, and `wikime-web` (via `/opt/wikime/bin/deploy.sh` or the next release) so running containers pick up the updated environment values.

---

## 3. Native Parallel Dual-Arch CI & GHCR Publishing (Zero SSH Secrets)

> See [Platform Deployment Hub](../docs/deployment/README.md) for the end-to-end release architecture.

`.github/workflows/ci-deploy.yml` uses **Option 1 native parallel dual-arch builds** with **zero QEMU emulation** and **zero GitHub SSH secrets**:

1. **Quality Gates** (on pull requests and `main` pushes): `web-quality-and-tests` (including `pnpm format:check`), `backend-tests`, `ai-tests`, `db-migration-tests`, `infra-lint` (`ansible-lint`, `ansible-playbook --syntax-check`, `shellcheck`), plus PR `container-smoke`.
2. **Native Parallel Builds (`push` to `main`)**:
   - `linux/amd64` builds natively on `ubuntu-latest`
   - `linux/arm64` builds natively on `ubuntu-24.04-arm`
   - Architecture-specific images (`wikime-web`, `wikime-backend`, `wikime-ai`, `wikime-db-migrate`, using `context: .` for Python services) are pushed by digest to GHCR without QEMU overhead.
3. **Multi-Arch Manifests & Provenance Attestations**:
   - `docker buildx imagetools create` merges the `amd64` and `arm64` digests into multi-arch OCI manifests for `wikime-web`, `wikime-backend`, `wikime-ai`, and `wikime-db-migrate` tagged with `:production`, `:sha-<sha>`, and `:latest`.
   - `actions/attest-build-provenance` signs and pushes build provenance attestations for each published multi-arch manifest using the automatic `GITHUB_TOKEN` (`packages: write`, `attestations: write`, `id-token: write`).
4. **No Inbound VPS SSH from CI**: GitHub Actions does not store `VPS_HOST`, `DEPLOY_SSH_KEY`, or any SSH secrets; the VPS pulls `:production` manifests autonomously.

---

## 4. Pull-Based 2-Minute Auto-Deploy & Health-Gated Deployment (`pull-deploy.sh` & `deploy.sh`)

On the VPS, `wikime-auto-deploy.timer` (systemd user unit under `wikime-deploy`) fires every **2 minutes** and triggers `wikime-auto-deploy.service`:

1. `wikime-auto-deploy.service` executes `/opt/wikime/bin/pull-deploy.sh`.
2. `pull-deploy.sh` resolves the remote GHCR `:production` manifest digests for `wikime-web`, `wikime-backend`, `wikime-ai`, and `wikime-db-migrate` (anonymously for public GHCR packages, or using the optional Vault-provisioned `podman login` credentials if private) and compares them against `/opt/wikime/releases/current.env`.
3. If all four `:production` digests match the active release, `pull-deploy.sh` exits cleanly with no downtime.
4. When a new `:production` digest is detected, `pull-deploy.sh` invokes `/opt/wikime/bin/deploy.sh` with the immutable `@sha256:` digests:

   1. Acquires exclusive `flock` on `/opt/wikime/releases/deploy.lock`.
   2. Runs preflight checks (`bootstrap.version == 1`, >=2 GB free on `/opt/wikime`, `podman`, `caddy`, `prod.env` mode `0600`, OpenBao runtime secret merge if `OPENBAO_ENABLED=true`, `wikime-postgres` running/healthy, and `wikime-qdrant` running/healthy when `KNOWLEDGE_RAG_ENABLED=true`).
   3. Saves active digests into `/opt/wikime/releases/previous.env`.
   4. Pulls all four images by `@sha256:` digest.
   5. Executes `migrate` (PostgreSQL DDL + Qdrant `wikime_memories_v1_2048` setup) and idempotent `seed-owner` via `wikime-db-migrate`.
   6. Launches candidate containers on `127.0.0.1:18100`, `127.0.0.1:13001`, and internal `wikime-ai` candidate check.
   7. Probes candidate `/api/healthz`, backend `/healthz` (`"database":"ok"`), `wikime-ai` `/healthz`, and synthetic `POST /api/v1/auth/login` using `healthcheck-probe@wikime.dev` (expects HTTP `401` JSON without risking `OWNER_EMAIL` lockout).
   8. Cleans up candidates and recreates `wikime-backend` (`127.0.0.1:8100`, mounting `wikime_uploads_data`), `wikime-web` (`127.0.0.1:3001`), `wikime-outbox-worker` (`python -m app.auth.worker`), `wikime-knowledge-worker` (`python -m app.knowledge.worker`, mounting `wikime_uploads_data`), and `wikime-ai` (internal `wikime-net:8080`).
   9. Verifies loopback health, worker process healthcheck, and live HTTPS endpoints (`/` -> `200`, `/login` -> `200`, `/api/v1/auth/capabilities` -> `200` JSON, `/api/v1/auth/me` -> `401`, `/api/v1/auth/refresh` -> `401`).
   10. Writes `/opt/wikime/releases/current.env`, prunes dangling images, and removes any temporary runtime env file.

If activation or live verification (Steps 8–9) fails, `deploy.sh` automatically captures logs to `/opt/wikime/logs/failed-<timestamp>.log`, restores `previous.env` containers, verifies their health, and exits non-zero.

---

## 5. VPS Operations, Logs & Manual Rollback

Inspect auto-deploy timer, service logs, PostgreSQL Quadlet, and `podman-restart.service` as `wikime-deploy`:

```bash
systemctl --user status wikime-auto-deploy.timer
journalctl --user -u wikime-auto-deploy -n 100
systemctl --user status wikime-postgres.service wikime-qdrant.service podman-restart.service
```

Inspect release metadata, failure logs, running containers, and worker/AI logs/health as `wikime-deploy`:

```bash
cat /opt/wikime/releases/current.env
cat /opt/wikime/releases/previous.env
ls -lt /opt/wikime/logs/
podman ps -a
podman logs --tail 100 wikime-outbox-worker
podman logs --tail 100 wikime-knowledge-worker
podman logs --tail 100 wikime-ai
podman healthcheck run wikime-outbox-worker
```

Inspect `email_outbox` delivery/reconciliation state and permanently failed rows in PostgreSQL as `wikime-deploy`:

```bash
podman exec -i wikime-postgres psql -U wikime -d wikime -c \
  "SELECT delivery_status, provider_delivery_status, COUNT(*) FROM email_outbox GROUP BY 1, 2 ORDER BY 1, 2;"

podman exec -i wikime-postgres psql -U wikime -d wikime -c \
  "SELECT id, template_type, attempt_count, last_error, next_attempt_at, updated_at FROM email_outbox WHERE delivery_status = 'failed' ORDER BY updated_at DESC LIMIT 20;"
```

To manually roll back to the previous release (migrations are forward-only and backward-compatible):

```bash
source /opt/wikime/releases/previous.env
/opt/wikime/bin/deploy.sh \
  --web-image "${WEB_IMAGE}" \
  --backend-image "${BACKEND_IMAGE}" \
  --migrate-image "<known-good-migrate-image@sha256:...>"
```

Check Caddy status/logs if public HTTPS checks fail:

```bash
sudo systemctl status caddy
sudo journalctl -u caddy -n 100 --no-pager
```
