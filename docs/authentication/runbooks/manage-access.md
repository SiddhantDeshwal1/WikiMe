# Runbook: Manage Access (OCI IAM & Host SSH)

Standard operating procedure to inspect and update OCI Vault IAM access (`alpha-dg-instances-01`, `alpha-policy-vault-read-01`), enforce laptop-vs-host privilege separation, and onboard/offboard SSH access on `alpha-home-01`.

**Related docs:** [Vault Architecture](../vault.md) | [SSH Access](../ssh.md) | [Add a Secret](./add-secret.md) | [Rotate a Secret](./rotate-secret.md)

---

## 1. Privilege Separation: Laptop Admin vs. Host Runtime

WikiMe strictly separates secret administration from runtime consumption:

| Plane | Location | Identity / Mechanism | Allowed Operations |
| --- | --- | --- | --- |
| **Admin (Write)** | Operator's laptop only | OCI IAM user/session (`oci` CLI / Console) + Ansible Vault password | Create secrets, push new versions, schedule deletions, edit dynamic groups & IAM policies, run `bootstrap.yml` |
| **Runtime (Read-Only)** | `alpha-home-01` host | OCI Instance Principal (`alpha-dg-instances-01`) via `python39-oci-sdk` (`InstancePrincipalsSecurityTokenSigner`) | Read active/pinned secret bundles into RAM (`$XDG_RUNTIME_DIR` or `/dev/shm`) during `pull-deploy.sh`, `deploy.sh`, and `wikime-postgres.service` `ExecStartPre` |

**Invariants:**
- Never install OCI admin API keys, OCI CLI admin profiles, or Ansible Vault passwords on `alpha-home-01`.
- App containers (`wikime-backend`, `wikime-web`, `wikime-outbox-worker`, `wikime-postgres`) never hold OCI credentials or call OCI Vault APIs directly.

---

## 2. Inspect & Update `alpha-dg-instances-01` (Dynamic Group)

`alpha-dg-instances-01` identifies which OCI compute instance(s) may authenticate as an Instance Principal.

### Inspect (from Operator's Laptop)
In OCI Console (**Identity & Security -> Domains / Dynamic Groups -> `alpha-dg-instances-01`**) or via OCI CLI:

```bash
oci iam dynamic-group get --dynamic-group-id <DYNAMIC_GROUP_OCID>
```

Verify the matching rule is scoped tightly (e.g., matching only the authorized compute instance OCID `instance.id = '<ALPHA_HOME_01_INSTANCE_OCID>'` or dedicated compartment OCID) and contains no stale or decommissioned instances.

### Update (from Operator's Laptop)
1. Update the matching rule via OCI Console or OCI CLI:
   ```bash
   oci iam dynamic-group update \
     --dynamic-group-id <DYNAMIC_GROUP_OCID> \
     --matching-rule "<NEW_MATCHING_RULE>"
   ```
2. Allow 1–2 minutes for OCI IAM propagation, then verify read-only Instance Principal auth from `alpha-home-01`:
   ```bash
   python3 /opt/wikime/bin/fetch-oci-secrets.py \
     --base-env /opt/wikime/env/prod.env \
     --map /opt/wikime/config/oci-secrets.json \
     --vault-env /opt/wikime/env/oci-vault.env \
     --check-only
   ```

---

## 3. Inspect & Update `alpha-policy-vault-read-01` (Read-Only Policy)

`alpha-policy-vault-read-01` grants `alpha-dg-instances-01` **read-only** access to secret payloads in `alpha-vault-01`.

### Inspect (from Operator's Laptop)
In OCI Console (**Identity & Security -> Policies -> `alpha-policy-vault-read-01`**) or via OCI CLI:

```bash
oci iam policy get --policy-id <POLICY_OCID>
```

Confirm policy statements:
- Permit only `read` verbs (such as `Allow dynamic-group alpha-dg-instances-01 to read secret-family in compartment <COMPARTMENT>` or scoped `secret-bundles` read).
- **Never** grant `manage secret-family`, `manage vaults`, or `use` write/delete permissions to `alpha-dg-instances-01`.

### Update (from Operator's Laptop)
Update statements via OCI Console or `oci iam policy update`, then re-run `fetch-oci-secrets.py --check-only` on `alpha-home-01` to confirm continued read access.

---

## 4. SSH Access Onboarding & Offboarding (`bootstrap.yml` + `99-wikime-hardening.conf`)

### Host SSH Hardening Baseline
[infra/ansible/playbooks/bootstrap.yml](../../../infra/ansible/playbooks/bootstrap.yml) deploys [sshd-hardening.conf.j2](../../../infra/ansible/playbooks/templates/sshd-hardening.conf.j2) to `/etc/ssh/sshd_config.d/99-wikime-hardening.conf`:

```text
PasswordAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
KbdInteractiveAuthentication no
```

Before writing `99-wikime-hardening.conf` and validating with `sshd -t`, `bootstrap.yml` asserts:
1. `/home/<wikime_admin_user>/.ssh/authorized_keys` (`opc` by default) exists and has `size > 0`.
2. If `vault_deploy_ssh_public_key` is non-empty, `/home/wikime-deploy/.ssh/authorized_keys` exists and has `size > 0`.

### `wikime-deploy` Onboarding / Offboarding
In the zero-SSH pull-deploy architecture, CI/CD does not connect over SSH, so `vault_deploy_ssh_public_key` defaults to `""` in [vault.example.yml](../../../infra/ansible/group_vars/all/vault.example.yml).

- **Onboard a `wikime-deploy` SSH key (only if direct SSH to `wikime-deploy` is needed):**
  1. Set `vault_deploy_ssh_public_key` in encrypted `infra/ansible/group_vars/all/vault.yml` to the Ed25519 public key.
  2. Run `bootstrap.yml`:
     ```bash
     cd infra/ansible
     ansible-playbook -i inventory/hosts.yml playbooks/bootstrap.yml --ask-vault-pass
     ```
  3. `bootstrap.yml` creates `/home/wikime-deploy/.ssh` (`0700`) and writes `/home/wikime-deploy/.ssh/authorized_keys` (`0600`) prefixed with `wikime_deploy_ssh_key_options` from [main.yml](../../../infra/ansible/group_vars/all/main.yml):
     `no-port-forwarding,no-X11-forwarding,no-agent-forwarding`.
- **Offboard a `wikime-deploy` SSH key:**
  1. Clear `vault_deploy_ssh_public_key: ""` in encrypted `group_vars/all/vault.yml` (or replace it with the remaining authorized key and re-run `bootstrap.yml`).
  2. **Important:** Because `bootstrap.yml` guards `/home/wikime-deploy/.ssh/authorized_keys` with `when: vault_deploy_ssh_public_key | default('') | trim | length > 0`, setting the variable to `""` does **not** delete an existing `authorized_keys` file on `alpha-home-01`. When disabling SSH for `wikime-deploy` completely, also remove `/home/wikime-deploy/.ssh/authorized_keys` on `alpha-home-01`:
     ```bash
     sudo rm -f /home/wikime-deploy/.ssh/authorized_keys
     ```

### Admin (`opc` / `wikime_admin_user`) Onboarding / Offboarding
- **Onboard an admin key:**
  1. Append the operator's Ed25519 public key to `/home/opc/.ssh/authorized_keys` (`0600`, owned by `opc:opc`).
  2. Verify the new operator can log in from a separate SSH session before closing your active session.
  3. Run `sudo sshd -t` (or `bootstrap.yml`) if SSH daemon config was modified.
- **Offboard an admin:**
  1. Remove the departed operator's public key line from `/home/opc/.ssh/authorized_keys` (ensure at least one active admin key remains so `bootstrap.yml` assertions continue to pass and you do not lock yourself out).
  2. Kill any active SSH sessions belonging to the offboarded operator and inspect `/etc/ssh/sshd_config.d/99-wikime-hardening.conf` (`sshd -t`).
  3. Rotate any shared credentials the offboarded person had access to (OCI IAM credentials/API keys, `ansible-vault` passphrase, and Vault secrets via [rotate-secret.md](./rotate-secret.md)).
