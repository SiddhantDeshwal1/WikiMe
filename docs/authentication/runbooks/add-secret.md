# Runbook: Add a Secret

Standard operating procedure to provision a new runtime secret in OCI Vault (`alpha-vault-01`, `ap-mumbai-1`) and wire it into WikiMe on `alpha-home-01`.

**Related docs:** [Vault Architecture](../vault.md) | [Rotate a Secret](./rotate-secret.md) | [Remove a Secret](./remove-secret.md) | [Manage Access](./manage-access.md)

---

## Preconditions

- Secret creation and OCI Vault writes happen **only from the operator's laptop** (admin OCI CLI / Console session). `alpha-home-01` has read-only Instance Principal access via `alpha-policy-vault-read-01` and cannot create or modify secrets.
- Never paste plaintext secrets into chat, tickets, shell history logs, `infra/ansible/group_vars/all/main.yml`, or `infra/config/oci-secrets.json`.

---

## Step 1: Validate Naming Against `vault.md`

Check the naming rules in [vault.md](../vault.md) before creating anything:

- **WikiMe host-scoped secrets (standard):** `alpha-home-01-wikime-<kebab-suffix>`
  - Examples currently active in [infra/config/oci-secrets.json](../../../infra/config/oci-secrets.json):
    - `alpha-home-01-wikime-postgres-password`
    - `alpha-home-01-wikime-jwt-secret`
    - `alpha-home-01-wikime-owner-password-hash`
    - `alpha-home-01-wikime-resend-api-key`
- **Cross-host shared secrets:** `alpha-global-<kebab-suffix>`
- **Deprecated prefixes:** Do not create new `alpha-home-server-*` or unprefixed `global-*` secrets.

Also verify any value constraints enforced by [infra/scripts/fetch-oci-secrets.py](../../../infra/scripts/fetch-oci-secrets.py) (`decode_secret_bundle` and `validate_secret_value`):
- Decodes as single-line UTF-8 (no embedded newlines, non-empty, no insecure markers such as `changeme`, `dev-secret`, `insecure`, or `placeholder`).
- `JWT_SECRET`: minimum **32 characters**.
- `OWNER_PASSWORD_HASH`: valid `$argon2id$` hash with no whitespace.

---

## Step 2: Create the Secret from the Operator's Laptop

Run the laptop helper from your workstation (never on `alpha-home-01`):

```bash
oci-secret-add alpha-vault-01 alpha-home-01 <suffix>
```

Credential generation guidance:
- **Database passwords (`POSTGRES_PASSWORD`) & signing keys (`JWT_SECRET`):** Always auto-generate a high-entropy random value locally (e.g., `openssl rand -hex 32` for `JWT_SECRET`, or an auto-generated random password for DB roles) and pipe/prompt securely so it is never echoed to terminal history or chat.
- **Argon2id hashes (`OWNER_PASSWORD_HASH`):** Generate locally with `argon2-cffi` via `getpass` (see [infra/README.md](../../../infra/README.md)).
- **Third-party API keys / OAuth secrets:** Copy directly from the provider console into the laptop Vault prompt; never commit to git.

---

## Step 3: Wire Into `oci-secrets.json` (Only If Actively Used Now)

Only add an entry to [infra/config/oci-secrets.json](../../../infra/config/oci-secrets.json) if the feature/service is **actively used right now** (or behind an explicit `when:<FLAG>=true` / `when_nonempty:<KEY>` guard whose prerequisite is ready). Do not pre-register unused secrets.

1. Add the mapping under `"secrets"` and list the env key in `"secret_keys"` in [infra/config/oci-secrets.json](../../../infra/config/oci-secrets.json):
   - `"secret_name"`: exact OCI Vault secret name (`alpha-home-01-wikime-<suffix>`).
   - `"required"`: `"always"`, `"optional"`, `"when:<ENV_KEY>=<value>"`, or `"when_nonempty:<ENV_KEY>"`.
   - `"targets"`: least-privilege container targets from `["backend", "worker", "migrate", "web", "postgres"]`. Keep `"web"` secret-free (`web_allowed_keys` controls `web.env`).
2. If the secret introduces or enables a non-secret configuration/feature flag (such as `wikime_google_oauth_enabled`, `wikime_google_client_id`, etc.):
   - Update [infra/ansible/group_vars/all/main.yml](../../../infra/ansible/group_vars/all/main.yml) (and [prod.env.j2](../../../infra/ansible/playbooks/templates/prod.env.j2) if a new non-secret env var is required).
3. Validate the mapping locally before committing or deploying:

```bash
python3 scripts/authentication/validate-oci-secrets-map.py
```

4. Commit and push repository changes, and run Ansible bootstrap if `group_vars/all/main.yml`, `templates/prod.env.j2`, or `oci-secrets.json` changed on the host (`bootstrap.yml` copies `infra/config/oci-secrets.json` to `/opt/wikime/config/oci-secrets.json` and renders `/opt/wikime/env/prod.env`):

```bash
cd infra/ansible
ansible-playbook -i inventory/hosts.yml playbooks/bootstrap.yml --ask-vault-pass
```

---

## Step 4: Verify on `alpha-home-01` and Deploy

SSH to `alpha-home-01` as `opc` / `wikime-deploy` and run a read-only Vault check (writes zero files, prints zero secret values):

```bash
python3 /opt/wikime/bin/fetch-oci-secrets.py \
  --base-env /opt/wikime/env/prod.env \
  --map /opt/wikime/config/oci-secrets.json \
  --vault-env /opt/wikime/env/oci-vault.env \
  --check-only
```

Or run the repository host verification wrapper:

```bash
bash scripts/authentication/check-host-secrets.sh
```

Confirm output reports `OK <ENV_KEY> <- <secret_name>` (or `SKIPPED` if intentionally gated off by a feature flag) and exits `0`.

Then apply the change to running containers using one of:
- **Automatic (default):** Wait up to **2 minutes** for `wikime-auto-deploy.timer` (under `wikime-deploy`) to run `wikime-auto-deploy.service` -> `/opt/wikime/bin/pull-deploy.sh`. When `fetch-oci-secrets.py --check-only --versions-file` differs from `/opt/wikime/releases/current-secrets.json`, `pull-deploy.sh` automatically triggers health-gated `/opt/wikime/bin/deploy.sh`.
- **Controlled manual trigger (as `wikime-deploy`):**
  ```bash
  systemctl --user start wikime-auto-deploy.service
  ```
  Or invoke `/opt/wikime/bin/deploy.sh` directly with the current immutable `@sha256:` image digests from `/opt/wikime/releases/current.env`.

Verify completion as `wikime-deploy`:

```bash
journalctl --user -u wikime-auto-deploy -n 50 --no-pager
cat /opt/wikime/releases/current-secrets.json
podman ps --format 'table {{.Names}}\t{{.Status}}'
```
