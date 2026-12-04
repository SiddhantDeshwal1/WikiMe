# WikiMe Infrastructure & Production Deployment

Production runs on a single Oracle Linux 9 VPS using **rootless Podman** (`wikime-deploy` user with systemd lingering) behind **Caddy** (`wikime.dev` TLS reverse proxy):

- `wikime-postgres` (`postgres:16-alpine`, managed via Podman Quadlet `wikime-postgres.service`) on internal bridge network `wikime-net`
- `wikime-backend` bound strictly to `127.0.0.1:8100` (`/api/v1/*` proxied by Caddy)
- `wikime-web` bound strictly to `127.0.0.1:3001` (all other routes proxied by Caddy)
- `wikime-db-migrate` run as one-shot `migrate` and `seed-owner` jobs during deployment
- `podman-restart.service` enabled under `wikime-deploy` to restart `unless-stopped` containers on reboot
- `wikime-auto-deploy.timer` polling GHCR every 2 minutes via `wikime-auto-deploy.service` -> `/opt/wikime/bin/pull-deploy.sh` -> `/opt/wikime/bin/deploy.sh`

Host directory layout under `/opt/wikime`:

- `/opt/wikime/bootstrap.version` (`BOOTSTRAP_VERSION=1`)
- `/opt/wikime/env/prod.env` (mode `0600`, rendered by Ansible)
- `/opt/wikime/bin/pull-deploy.sh`, `/opt/wikime/bin/deploy.sh`, and `/opt/wikime/bin/healthcheck.sh`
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

The playbook configures firewalld (`80/tcp`, `443/tcp`, `443/udp`, `22/tcp`), SSH hardening, Caddy (`infra/ansible/playbooks/templates/Caddyfile.j2`), the `wikime-deploy` rootless Podman user with systemd lingering, `wikime-net`, Quadlet `wikime-postgres.service`, `podman-restart.service`, `wikime-auto-deploy.service` + `wikime-auto-deploy.timer`, `/opt/wikime/env/prod.env` (`0600`), `/opt/wikime/bin/*`, `/opt/wikime/bootstrap.version`, and optional GHCR credentials / deploy SSH key if provided.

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

Public GHCR packages (`wikime-web`, `wikime-backend`, `wikime-db-migrate`) can be pulled anonymously without `vault_ghcr_username` or `vault_ghcr_read_token`. Leave the optional variables unset/empty unless using private GHCR packages or granting direct SSH access to `wikime-deploy`.

Generate `vault_owner_password_hash` locally using Python `argon2-cffi` without exposing the password in shell history:

```bash
python3 -m pip install --user argon2-cffi
python3 -c 'import getpass; from argon2 import PasswordHasher; print(PasswordHasher().hash(getpass.getpass("Owner password: ")))'
```

Wrap the resulting `$argon2id$v=19$...` string in YAML quotes in `vault.yml`.

### Email Verification (Resend) & Social OAuth (Google / GitHub) Provisioning

In `infra/ansible/group_vars/all/main.yml`, `wikime_resend_enabled`, `wikime_google_oauth_enabled`, and `wikime_github_oauth_enabled` default to `"false"` so existing deployments remain non-breaking until DNS records and OAuth applications are provisioned. When any flag is set to `"true"`, `playbooks/bootstrap.yml` runs pre-flight `ansible.builtin.assert` checks (`no_log: true`) verifying the corresponding `vault_*` secrets are populated without `CHANGE_ME_` placeholders.

1. **Resend Transactional Email (`wikime.dev`)**:
   - In the Resend dashboard, add and verify the `wikime.dev` domain (configure the required SPF and DKIM DNS records) so `WikiMe <no-reply@wikime.dev>` (`wikime_resend_from_email`) is authorized to send verification and welcome emails.
   - Generate a sending-scoped Resend API key, add `vault_resend_api_key` to encrypted `group_vars/all/vault.yml` (server-side only; never expose via `NEXT_PUBLIC_*`), and set `wikime_resend_enabled: "true"` in `group_vars/all/main.yml`.

2. **Google OIDC (`Google Cloud Console`)**:
   - Configure the Google OAuth consent screen and create a **Web application** OAuth 2.0 Client ID under **APIs & Services -> Credentials**.
   - Register Authorized Redirect URIs:
     - Production: `https://wikime.dev/api/v1/auth/oauth/google/callback`
     - Local development: `http://localhost:3001/api/v1/auth/oauth/google/callback`
   - Store the credentials in `vault_google_client_id` and `vault_google_client_secret` inside `group_vars/all/vault.yml`, then set `wikime_google_oauth_enabled: "true"` in `group_vars/all/main.yml`.

3. **GitHub OAuth (`GitHub Developer Settings`)**:
   - Under **Settings -> Developer settings -> OAuth Apps**, register OAuth applications (GitHub supports a single callback URL per OAuth App, so use separate Production and Local Dev apps):
     - Production Authorization callback URL: `https://wikime.dev/api/v1/auth/oauth/github/callback`
     - Local development Authorization callback URL: `http://localhost:3001/api/v1/auth/oauth/github/callback`
   - Store the production app credentials in `vault_github_client_id` and `vault_github_client_secret` inside `group_vars/all/vault.yml`, then set `wikime_github_oauth_enabled: "true"` in `group_vars/all/main.yml`.

4. **Apply Updated Environment (`/opt/wikime/env/prod.env`)**:
   - Re-run `ansible-playbook -i inventory/hosts.yml playbooks/bootstrap.yml --ask-vault-pass` to render `/opt/wikime/env/prod.env` (note `prod.env` renders `RESEND_FROM_EMAIL=WikiMe <no-reply@wikime.dev>` unquoted so Podman `--env-file` does not inject literal quote characters).
   - Recreate or redeploy `wikime-backend` (via `/opt/wikime/bin/deploy.sh` or the next release) so running containers pick up the updated `/opt/wikime/env/prod.env` values.

---

## 3. Native Parallel Dual-Arch CI & GHCR Publishing (Zero SSH Secrets)

`.github/workflows/ci-deploy.yml` uses **Option 1 native parallel dual-arch builds** with **zero QEMU emulation** and **zero GitHub SSH secrets**:

1. **Quality Gates** (on pull requests and `main` pushes): `web-quality-and-tests`, `backend-tests`, `db-migration-tests`, `infra-lint` (`ansible-lint`, `ansible-playbook --syntax-check`, `shellcheck`), plus PR `container-smoke`.
2. **Native Parallel Builds (`push` to `main`)**:
   - `linux/amd64` builds natively on `ubuntu-latest`
   - `linux/arm64` builds natively on `ubuntu-24.04-arm`
   - Architecture-specific images are pushed by digest to GHCR without QEMU overhead.
3. **Multi-Arch Manifests & Provenance Attestations**:
   - `docker buildx imagetools create` merges the `amd64` and `arm64` digests into multi-arch OCI manifests for `wikime-web`, `wikime-backend`, and `wikime-db-migrate` tagged with `:production`, `:sha-<sha>`, and `:latest`.
   - `actions/attest-build-provenance` signs and pushes build provenance attestations for each published multi-arch manifest using the automatic `GITHUB_TOKEN` (`packages: write`, `attestations: write`, `id-token: write`).
4. **No Inbound VPS SSH from CI**: GitHub Actions does not store `VPS_HOST`, `DEPLOY_SSH_KEY`, or any SSH secrets; the VPS pulls `:production` manifests autonomously.

---

## 4. Pull-Based 2-Minute Auto-Deploy & Health-Gated Deployment (`pull-deploy.sh` & `deploy.sh`)

On the VPS, `wikime-auto-deploy.timer` (systemd user unit under `wikime-deploy`) fires every **2 minutes** and triggers `wikime-auto-deploy.service`:

1. `wikime-auto-deploy.service` executes `/opt/wikime/bin/pull-deploy.sh`.
2. `pull-deploy.sh` resolves the remote GHCR `:production` manifest digests for `wikime-web`, `wikime-backend`, and `wikime-db-migrate` (anonymously for public GHCR packages, or using the optional Vault-provisioned `podman login` credentials if private) and compares them against `/opt/wikime/releases/current.env`.
3. If all three `:production` digests match the active release, `pull-deploy.sh` exits cleanly with no downtime.
4. When a new `:production` digest is detected, `pull-deploy.sh` invokes `/opt/wikime/bin/deploy.sh` with the immutable `@sha256:` digests:

   1. Acquires exclusive `flock` on `/opt/wikime/releases/deploy.lock`.
   2. Runs preflight checks (`bootstrap.version == 1`, >=2 GB free on `/opt/wikime`, `podman`, `caddy`, `prod.env` mode `0600`, `wikime-postgres` running/healthy).
   3. Saves active digests into `/opt/wikime/releases/previous.env`.
   4. Pulls all three images by `@sha256:` digest.
   5. Executes `migrate` and idempotent `seed-owner` via `wikime-db-migrate`.
   6. Launches candidate containers on `127.0.0.1:18100` and `127.0.0.1:13001`.
   7. Probes candidate `/api/healthz`, backend `/healthz` (`"database":"ok"`), and synthetic `POST /api/v1/auth/login` using `healthcheck-probe@invalid.local` (expects HTTP `401` JSON without risking `OWNER_EMAIL` lockout).
   8. Cleans up candidates and recreates `wikime-backend` (`127.0.0.1:8100`) and `wikime-web` (`127.0.0.1:3001`).
   9. Verifies loopback health and live HTTPS endpoints (`/login` -> `200`, `/api/v1/auth/me` -> `401`, `/api/v1/auth/refresh` -> `401`).
   10. Writes `/opt/wikime/releases/current.env` and prunes dangling images.

If activation or live verification (Steps 8–9) fails, `deploy.sh` automatically captures logs to `/opt/wikime/logs/failed-<timestamp>.log`, restores `previous.env` containers, verifies their health, and exits non-zero.

---

## 5. VPS Operations, Logs & Manual Rollback

Inspect auto-deploy timer, service logs, PostgreSQL Quadlet, and `podman-restart.service` as `wikime-deploy`:

```bash
systemctl --user status wikime-auto-deploy.timer
journalctl --user -u wikime-auto-deploy -n 100
systemctl --user status wikime-postgres.service podman-restart.service
```

Inspect release metadata, failure logs, and running containers as `wikime-deploy`:

```bash
cat /opt/wikime/releases/current.env
cat /opt/wikime/releases/previous.env
ls -lt /opt/wikime/logs/
podman ps -a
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
