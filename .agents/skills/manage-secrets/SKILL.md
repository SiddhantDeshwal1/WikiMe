---
name: manage-secrets
description: >-
  Use this skill whenever the user asks about API keys, passwords, JWT secrets,
  password hashes, OCI Vault secrets, SSH access, or infra/config/oci-secrets.json.
  Enforces strict alpha-home-01 naming, active-keys-only mapping, laptop-only
  oci-secret-add commands, and read-only host --check-only verification.
---

# Secrets, OCI Vault & SSH Governance

## Canonical Documentation
Read the relevant guide before proposing or changing any secret, mapping, or access workflow:
- Overview & access model: [`docs/authentication/README.md`](../../../docs/authentication/README.md)
- OCI Vault (`alpha-vault-01`) architecture: [`docs/authentication/vault.md`](../../../docs/authentication/vault.md)
- SSH & host access policy: [`docs/authentication/ssh.md`](../../../docs/authentication/ssh.md)
- Runbooks:
  - Add a secret: [`docs/authentication/runbooks/add-secret.md`](../../../docs/authentication/runbooks/add-secret.md)
  - Remove a secret: [`docs/authentication/runbooks/remove-secret.md`](../../../docs/authentication/runbooks/remove-secret.md)
  - Rotate a secret: [`docs/authentication/runbooks/rotate-secret.md`](../../../docs/authentication/runbooks/rotate-secret.md)
  - Manage SSH / Vault access: [`docs/authentication/runbooks/manage-access.md`](../../../docs/authentication/runbooks/manage-access.md)

## Non-Negotiable Guardrails
1. **No Plaintext Secrets Anywhere:** Never generate, print, echo, or commit passwords, API keys, JWT secrets, hashes, or private keys in git, docs, logs, or agent output. Production secrets live only in OCI Vault `alpha-vault-01` (`ap-mumbai-1`).
2. **Strict Host Naming (`alpha-home-01`):** The server name is strictly `alpha-home-01` (never `alpha-home-server`). OCI secret names must follow `alpha-home-01-wikime-<key>`.
3. **`infra/config/oci-secrets.json` Active-Only Rule:** Declare **only** secrets actively used by WikiMe right now. Never pre-declare disabled OAuth keys, future databases, or unrelated global keys (e.g., `alpha-global-nvidia-api-key`, `global-nvidia-api-key`).
4. **Validate Naming & Mapping:** After any change to [`infra/config/oci-secrets.json`](../../../infra/config/oci-secrets.json), run the repository validators under `scripts/authentication/` and `infra/scripts/test_fetch_oci_secrets.py`.

## Standard Operator Workflow

### 1. Laptop-Only Secret Writes (`oci-secret-add`)
Secret creation and rotation happen **only from the operator's laptop** via `oci-secret-add` against `alpha-vault-01` — never create or write Vault secrets from `alpha-home-01` and never log plaintext values:

```bash
# Run on operator laptop only (never on alpha-home-01, never inline plaintext in git/docs):
oci-secret-add alpha-vault-01 alpha-home-01 wikime-<secret-slug>
```

### 2. Host Read-Only Verification (`--check-only`)
On `alpha-home-01`, verify Instance Principal Vault access and secret mapping readiness without writing files or printing secret values:

```bash
bash scripts/authentication/check-host-secrets.sh
```

Or invoke `/opt/wikime/bin/fetch-oci-secrets.py` directly on the host:

```bash
python3 /opt/wikime/bin/fetch-oci-secrets.py \
  --base-env /opt/wikime/env/prod.env \
  --map /opt/wikime/config/oci-secrets.json \
  --vault-env /opt/wikime/env/oci-vault.env \
  --check-only
```
