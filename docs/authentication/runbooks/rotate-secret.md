# Runbook: Rotate a Secret

Standard operating procedure to rotate OCI Vault secrets in `alpha-vault-01` (`ap-mumbai-1`) with zero secret leakage and automatic health-gated rollout/rollback on `alpha-home-01`.

**Related docs:** [Vault Architecture](../vault.md) | [Add a Secret](./add-secret.md) | [Remove a Secret](./remove-secret.md) | [Manage Access](./manage-access.md)

---

## How Automatic Vault Rotation Works on `alpha-home-01`

1. `wikime-auto-deploy.timer` fires every **2 minutes** under `wikime-deploy`, running `wikime-auto-deploy.service` -> `/opt/wikime/bin/pull-deploy.sh`.
2. `pull-deploy.sh` runs `fetch-oci-secrets.py --check-only --versions-file ...` and compares the fetched OCI `version_number` map against `/opt/wikime/releases/current-secrets.json`.
3. Even when container image digests are unchanged, any new `version_number` triggers `/opt/wikime/bin/deploy.sh` with `OCI_PIN_VERSIONS_FILE`.
4. `deploy.sh` (`resolve_oci_vault_env_files()`) fetches the new versions into RAM (`$XDG_RUNTIME_DIR` or `/dev/shm`) **and** pre-fetches the previous pinned versions (`--pin-versions "$CURRENT_SECRETS_FILE"`) into a separate RAM directory for rollback.

> **Critical Rule for All Rotations:** Always keep the **previous OCI Vault secret version readable** until the new deployment finishes and `/opt/wikime/releases/current-secrets.json` is updated. If the previous version is deleted or disabled before rollout, `deploy.sh` aborts (`"Previous OCI secret versions are unavailable; refusing deployment."`).

All Vault writes must be performed **from the operator's laptop only**.

---

## 1. General API Keys (`RESEND_API_KEY`, OAuth Client Secrets)

Applies to `RESEND_API_KEY` (`alpha-home-01-wikime-resend-api-key`) and OAuth client secrets (`GOOGLE_CLIENT_SECRET`, `GITHUB_CLIENT_SECRET`) when enabled.

1. **Create a new key at the provider** (Resend dashboard, Google Cloud Console, or GitHub OAuth App). Do **not** revoke the old key yet so live traffic and rollback remain unaffected during rollout.
2. **Push a new `CURRENT` Vault version from your laptop:**
   - Update the secret in `alpha-vault-01` with the new Base64-encoded value (via OCI Console or `oci vault secret update-base64`).
   - Keep the previous Vault version readable (`ENABLED` / not scheduled for deletion).
3. **Wait for automatic rollout (<= 2 minutes) or trigger manually:**
   - `pull-deploy.sh` detects the bumped `version_number` and invokes health-gated `deploy.sh`.
   - `deploy.sh` runs candidate health probes (`127.0.0.1:18100`, `127.0.0.1:13001`), recreates `wikime-backend`, `wikime-web`, and `wikime-outbox-worker`, verifies loopback + public HTTPS endpoints via Caddy, and updates `/opt/wikime/releases/current-secrets.json`.
   - If any check fails, `deploy.sh` automatically rolls back to the previous containers and `PREV_*_ENV_FILE`.
4. **Verify and revoke the old provider key:**
   - On `alpha-home-01` as `wikime-deploy`, verify the new version is recorded and worker/backend are healthy:
     ```bash
     cat /opt/wikime/releases/current-secrets.json
     journalctl --user -u wikime-auto-deploy -n 50 --no-pager
     podman logs --tail 50 wikime-outbox-worker
     ```
   - Only after verification succeeds, revoke the old API key in the provider dashboard.

---

## 2. Signing Keys (`JWT_SECRET`)

Applies to `JWT_SECRET` (`alpha-home-01-wikime-jwt-secret`).

### Constraints & Impact
- **Minimum length:** `>= 32` characters, single-line UTF-8, and free of placeholder markers (`changeme`, `dev-secret`, `insecure`, `placeholder`). Enforced by both `fetch-oci-secrets.py` (`validate_secret_value`) and `services/wikime-backend/app/config.py` (`validate_runtime_settings`).
- **Active 15-minute access tokens invalidate on restart:** `ACCESS_TOKEN_TTL_MINUTES` defaults to `15` (`app/config.py`). Access tokens are signed with `HS256` using `JWT_SECRET` (`create_access_token` / `decode_access_token` in `app/security.py`), so existing access JWTs fail signature verification as soon as `wikime-backend` restarts.
- **Refresh sessions remain intact:** Before rotating, confirm refresh token hashing in `services/wikime-backend/app/security.py` (`hash_refresh_token`) still uses plain `SHA-256` (`hashlib.sha256`) rather than `JWT_SECRET`. Because refresh tokens (`REFRESH_TOKEN_TTL_DAYS = 14`, cookie `wikime_refresh`) are opaque tokens hashed with `SHA-256`, active user sessions seamlessly mint new access tokens via `POST /api/v1/auth/refresh` without forcing re-login.
- **Pending signup OTPs:** `hash_otp_code` / `verify_otp_code` (`app/security.py`) bind 10-minute signup OTP challenges (`SIGNUP_OTP_TTL_SECONDS = 600`) with `HMAC-SHA256` keyed by `JWT_SECRET`. Any signup OTP issued immediately before restart will fail verification and require a resend.

### Procedure
1. Generate a 64-character hex key locally on your laptop without logging it:
   ```bash
   openssl rand -hex 32
   ```
2. Push the new `CURRENT` version to `alpha-home-01-wikime-jwt-secret` in `alpha-vault-01` from your laptop, keeping the previous version readable.
3. Wait up to 2 minutes for `wikime-auto-deploy.timer` (or run `systemctl --user start wikime-auto-deploy.service` as `wikime-deploy`).
4. Verify `current-secrets.json` shows the new `version_number` and live auth endpoints pass (`https://wikime.dev/api/v1/auth/capabilities` `200`, `/api/v1/auth/me` `401`).

---

## 3. Database Password (`POSTGRES_PASSWORD`)

Applies to `POSTGRES_PASSWORD` (`alpha-home-01-wikime-postgres-password`) and the derived `POSTGRES_URL` injected into `migrate`, `backend`, and `worker`.

### Critical Warnings
- **NEVER drop or remove the `wikime_postgres_data` Podman volume.**
- **NEVER delete or disable the previous Vault secret version before rotation finishes.** `deploy.sh` requires the previous version in `CURRENT_SECRETS_FILE` to obtain `OLD_DB_PASSWORD` for both comparison and automatic rollback.
- Changing `POSTGRES_PASSWORD` in Vault alone does not alter an already-initialized PostgreSQL data directory; `deploy.sh` performs a locked live `ALTER ROLE` rotation.

### How `deploy.sh` Rotates `POSTGRES_PASSWORD` Safely
1. **Exclusive lock:** Acquires `flock` on `/opt/wikime/releases/deploy.lock` so concurrent polls/deploys cannot collide.
2. **Dual RAM snapshot:** `resolve_oci_vault_env_files()` fetches the new `CURRENT` secret set into `OCI_TMP_DIR` and the previous pinned snapshot (`--pin-versions "$CURRENT_SECRETS_FILE"`) into `OCI_OLD_TMP_DIR` (both in RAM with mode `0700`/`0600`).
3. **Locked PostgreSQL role update:** `rotate_database_password_if_needed()` compares `POSTGRES_PASSWORD` in `${OCI_TMP_DIR}/postgres.env` against `OLD_DB_PASSWORD` in `${OCI_OLD_TMP_DIR}/postgres.env`. When they differ, it records `OLD_DB_PASSWORD`, sets `DB_PASSWORD_ROTATED=1`, and runs `ALTER ROLE wikime PASSWORD '...';` inside `wikime-postgres` via a `0600` temp file in `OCI_TMP_DIR` (password passed via environment variable, never argv or logs).
4. **Migration, candidate & live gates:** `deploy.sh` runs `migrate` / `seed-owner`, boots candidate containers (`127.0.0.1:18100`, `127.0.0.1:13001`) with the new `POSTGRES_URL`, verifies `/healthz` (`"database":"ok"`) and synthetic auth login, recreates active containers, and verifies live Caddy HTTPS + worker health.
5. **Automatic rollback on any failure (`on_exit()`):** If migration, candidate probes, activation, or live health checks fail while `DB_PASSWORD_ROTATED=1`, `on_exit()` immediately restores `OLD_DB_PASSWORD` via `ALTER ROLE wikime PASSWORD ...` and restores previous containers using `PREV_*_ENV_FILE`.
6. **Quadlet `wikime-postgres.service` consistency:** `wikime-postgres.container` runs `ExecStartPre=.../fetch-oci-secrets.py ... --target postgres --write-dir %t/wikime-pg` (`EnvironmentFile=%t/wikime-pg/postgres.env`) and cleans `%t/wikime-pg` in `ExecStartPost`. On subsequent reboots/restarts of `wikime-postgres.service`, it fetches the active `CURRENT` Vault version automatically without needing a manual `postgres.env` edit.

### Procedure
1. Ensure a recent PostgreSQL backup exists and `wikime-postgres.service` is healthy (`systemctl --user status wikime-postgres.service`).
2. Generate a strong random password on your **laptop** (avoid shell special-character quoting issues by using hex/alphanumeric, e.g. `openssl rand -hex 24`) and push a new `CURRENT` version to `alpha-home-01-wikime-postgres-password` in `alpha-vault-01`. Keep the previous version readable.
3. Wait up to 2 minutes for `wikime-auto-deploy.timer` (or run `systemctl --user start wikime-auto-deploy.service` as `wikime-deploy`).
4. Monitor the rollout and verify database + service health as `wikime-deploy`:
   ```bash
   journalctl --user -u wikime-auto-deploy -n 80 --no-pager
   cat /opt/wikime/releases/current-secrets.json
   podman exec -i wikime-postgres psql -U wikime -d wikime -c "SELECT 1;"
   ```
5. Leave `wikime_postgres_restart_requested: "false"` in `group_vars/all/main.yml`; `wikime-postgres` does not need a restart after a live `ALTER ROLE` rotation.
