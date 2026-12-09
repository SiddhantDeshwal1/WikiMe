# Runbook: Remove a Secret

Standard operating procedure to safely decommission and schedule deletion of an obsolete or unused OCI Vault secret without breaking running containers or rollback paths.

**Related docs:** [Vault Architecture](../vault.md) | [Add a Secret](./add-secret.md) | [Rotate a Secret](./rotate-secret.md) | [Manage Access](./manage-access.md)

---

## Step 1: Search the Repository for All References

Before modifying anything, search the codebase for the env var name, Vault secret name, and related Ansible/feature flags:

```bash
rg -n "<ENV_KEY>|<secret-name>|<ansible_var>" \
  infra/config/oci-secrets.json \
  infra/ansible/group_vars/all/main.yml \
  infra/ansible/group_vars/all/vault.example.yml \
  infra/ansible/playbooks/bootstrap.yml \
  infra/ansible/playbooks/templates/ \
  infra/scripts/ \
  services/ \
  scripts/
```

Specifically check:
- [infra/config/oci-secrets.json](../../../infra/config/oci-secrets.json) (`secrets`, `derived`, `secret_keys`)
- [infra/ansible/group_vars/all/main.yml](../../../infra/ansible/group_vars/all/main.yml) (feature flags such as `wikime_resend_enabled`, `wikime_google_oauth_enabled`, `wikime_github_oauth_enabled`)
- [infra/ansible/playbooks/bootstrap.yml](../../../infra/ansible/playbooks/bootstrap.yml) (pre-flight assertions)
- [infra/scripts/test_fetch_oci_secrets.py](../../../infra/scripts/test_fetch_oci_secrets.py), [infra/scripts/test_deploy_oci_vault.sh](../../../infra/scripts/test_deploy_oci_vault.sh), and [infra/scripts/test_pull_deploy.sh](../../../infra/scripts/test_pull_deploy.sh)
- Application config validation (`services/wikime-backend/app/config.py`)

---

## Step 2: Disable Feature Flags, Update `oci-secrets.json`, and Deploy

Ensure no running container or deploy preflight still expects the secret:

1. **Disable feature flags / code dependencies first:**
   - If the secret is tied to an optional integration, set its flag to `"false"` in [infra/ansible/group_vars/all/main.yml](../../../infra/ansible/group_vars/all/main.yml) (or remove the code dependency in `services/` and publish new `:production` images).
2. **Remove the mapping from [infra/config/oci-secrets.json](../../../infra/config/oci-secrets.json):**
   - Delete the entry from `"secrets"` (and `"derived"`, if applicable) and remove the key from `"secret_keys"`.
3. **Validate locally:**

```bash
python3 scripts/authentication/validate-oci-secrets-map.py
python3 -m unittest infra/scripts/test_fetch_oci_secrets.py
```

4. **Update `alpha-home-01` host config via Ansible:**
   `bootstrap.yml` copies `infra/config/oci-secrets.json` to `/opt/wikime/config/oci-secrets.json` and renders `/opt/wikime/env/prod.env`:

```bash
cd infra/ansible
ansible-playbook -i inventory/hosts.yml playbooks/bootstrap.yml --ask-vault-pass
```

5. **Verify host Vault preflight without the removed secret:**

```bash
python3 /opt/wikime/bin/fetch-oci-secrets.py \
  --base-env /opt/wikime/env/prod.env \
  --map /opt/wikime/config/oci-secrets.json \
  --vault-env /opt/wikime/env/oci-vault.env \
  --check-only
```

6. **Redeploy so running containers drop the variable:**
   Wait for `wikime-auto-deploy.timer` (up to 2 minutes) or run a controlled deploy (`systemctl --user start wikime-auto-deploy.service` or `/opt/wikime/bin/deploy.sh` with current immutable `@sha256:` digests). Once deployed:
   - Confirm `/opt/wikime/releases/current-secrets.json` no longer lists the removed secret.
   - Confirm `wikime-backend`, `wikime-web`, and `wikime-outbox-worker` are healthy (`podman ps` and `journalctl --user -u wikime-auto-deploy -n 50`).

> **Important:** Wait until at least one clean deploy completes **after** removing the entry from `oci-secrets.json`. If a rollback to an older `current-secrets.json` snapshot is still possible, do not delete the Vault secret yet because `deploy.sh` re-fetches `--pin-versions "$CURRENT_SECRETS_FILE"` during deployment.

---

## Step 3: Schedule Deletion in OCI Vault from the Operator's Laptop

Once zero running containers, hosts, or external services read the secret, schedule deletion **only from the operator's laptop** (OCI Console or OCI CLI). Never attempt deletion from `alpha-home-01`.

1. Verify the secret is not read by any other host, service, CI job, or script.
2. In OCI Vault (`alpha-vault-01`, `ap-mumbai-1`), schedule secret deletion with the standard OCI pending deletion window (7–30 days; default 30 days):

```bash
oci vault secret schedule-secret-deletion \
  --secret-id <SECRET_OCID> \
  --time-of-deletion "$(date -u -d '+30 days' +%Y-%m-%dT%H:%M:%SZ)"
```

During the pending deletion window, the secret enters `PENDING_DELETION` and reads fail; if an unexpected consumer breaks, you can cancel deletion from the laptop before the window expires.

### Legacy Cleanup Example: `global-nvidia-api-key`

`alpha-vault-01` contains legacy secret `global-nvidia-api-key`, which is unrelated to WikiMe (per [infra/README.md](../../../infra/README.md)) and is not referenced in [infra/config/oci-secrets.json](../../../infra/config/oci-secrets.json). Before scheduling deletion on `global-nvidia-api-key`:

1. Confirm zero references in this repo (`rg -n "global-nvidia-api-key"` returns only documentation/legacy notes, no runtime mapping).
2. **Verify zero external readers** outside WikiMe (check any other instances in `alpha-dg-instances-01`, personal scripts, or non-WikiMe services in the compartment/tenancy).
3. Only after confirming zero external readers, schedule deletion from the operator's laptop with a 30-day pending deletion window.
