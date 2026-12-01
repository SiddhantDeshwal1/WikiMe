# WikiMe Infrastructure & Production Deployment

Production runs on a single Oracle Linux 9 VPS using **rootless Podman** (`wikime-deploy` user) behind **Caddy** (`wikime.dev` TLS reverse proxy):

- `wikime-postgres` (`postgres:16-alpine`) on internal bridge network `wikime-net`
- `wikime-backend` bound strictly to `127.0.0.1:8100` (`/api/v1/*` proxied by Caddy)
- `wikime-web` bound strictly to `127.0.0.1:3001` (all other routes proxied by Caddy)
- `wikime-db-migrate` run as one-shot `migrate` and `seed-owner` jobs during deployment

Host directory layout under `/opt/wikime`:

- `/opt/wikime/bootstrap.version` (`BOOTSTRAP_VERSION=1`)
- `/opt/wikime/env/prod.env` (mode `0600`, rendered by Ansible)
- `/opt/wikime/bin/deploy.sh` & `/opt/wikime/bin/healthcheck.sh`
- `/opt/wikime/releases/` (`deploy.lock`, `current.env`, `previous.env`)
- `/opt/wikime/logs/` (`failed-*.log`, `candidate-failed-*.log`)

---

## 1. One-Time Server Bootstrap (Ansible)

Provision the host manually before enabling CI/CD deployments:

```bash
cd infra/ansible
cp inventory/hosts.example.yml inventory/hosts.yml
cp group_vars/all/vault.example.yml group_vars/all/vault.yml
# Edit inventory/hosts.yml and group_vars/all/vault.yml, then encrypt the vault:
ansible-vault encrypt group_vars/all/vault.yml

ansible-playbook -i inventory/hosts.yml playbooks/bootstrap.yml --ask-vault-pass
```

The playbook configures firewalld (`80/tcp`, `443/tcp`, `443/udp`, `22/tcp`), SSH hardening, Caddy (`infra/ansible/templates/Caddyfile.j2`), the `wikime-deploy` rootless Podman user, `wikime-net`, `wikime-postgres`, `/opt/wikime/env/prod.env` (`0600`), `/opt/wikime/bin/*`, and `/opt/wikime/bootstrap.version`.

---

## 2. Ansible Vault Variables & Argon2id Hash Generation

Required variables in `infra/ansible/group_vars/all/vault.yml` (see `vault.example.yml`):

| Variable | Purpose |
| --- | --- |
| `vault_deploy_ssh_public_key` | Ed25519 public key authorized for `wikime-deploy` |
| `vault_ghcr_username` | GitHub username/org for GHCR `podman login` |
| `vault_ghcr_read_token` | Read-only PAT (`read:packages`) for pulling images |
| `vault_postgres_password` | PostgreSQL password for user `wikime` |
| `vault_jwt_secret` | >=32-char random HS256 signing key (`openssl rand -hex 32`) |
| `vault_owner_email` | Initial owner email address |
| `vault_owner_password_hash` | Argon2id password hash for the initial owner |

Generate `vault_owner_password_hash` locally using Python `argon2-cffi` without exposing the password in shell history:

```bash
python3 -m pip install --user argon2-cffi
python3 -c 'import getpass; from argon2 import PasswordHasher; print(PasswordHasher().hash(getpass.getpass("Owner password: ")))'
```

Wrap the resulting `$argon2id$v=19$...` string in YAML quotes in `vault.yml`.

---

## 3. GitHub Actions Secrets

Configure the following repository/environment (`production`) secrets for `.github/workflows/ci-deploy.yml`:

| Secret | Description |
| --- | --- |
| `VPS_HOST` | VPS public IP or hostname |
| `VPS_USER` | SSH user (`wikime-deploy`) |
| `VPS_PORT` | SSH port (default `22`) |
| `DEPLOY_SSH_KEY` | Dedicated Ed25519 private key matching `vault_deploy_ssh_public_key` |
| `VPS_KNOWN_HOSTS` | Host key line (`ssh-keyscan -H <VPS_HOST>`) for strict host verification |

(`GITHUB_TOKEN` is provided automatically by GitHub Actions to push `@sha256:` images to GHCR.)

---

## 4. Health-Gated Deployment (`deploy.sh`)

CI invokes `/opt/wikime/bin/deploy.sh` with immutable `@sha256:` digests for `wikime-web`, `wikime-backend`, and `wikime-db-migrate`:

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

## 5. Manual Rollback & Recovery

Inspect release metadata and failure logs as `wikime-deploy`:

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
