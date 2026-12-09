# SSH Hardening & Zero-SSH Deployment Policy

WikiMe enforces key-only SSH administration on the Oracle Linux 9 production host and eliminates inbound SSH credentials from CI/CD altogether via an autonomous pull-based deployment loop.

See also: [Authentication Overview](README.md) · [Vault & Secrets](vault.md) · [Manage Access Runbook](runbooks/manage-access.md)

---

## 1. SSH Daemon (`sshd`) Hardening Policy

Ansible deploys `infra/ansible/playbooks/templates/sshd-hardening.conf.j2` to `/etc/ssh/sshd_config.d/99-wikime-hardening.conf` (`0644`, `root:root`):

```sshconfig
# Managed by Ansible - WikiMe SSH daemon hardening
PasswordAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
KbdInteractiveAuthentication no
```

| Directive | Value | Purpose |
| :--- | :--- | :--- |
| `PasswordAuthentication` | `no` | Disables password-based SSH logins |
| `PermitRootLogin` | `no` | Blocks direct `root` SSH login |
| `PubkeyAuthentication` | `yes` | Requires asymmetric public-key authentication |
| `KbdInteractiveAuthentication` | `no` | Disables challenge-response / keyboard-interactive auth |

Host firewall (`firewalld`) permits `ssh`, `http`, `https`, and `443/udp` (HTTP/3 QUIC), aligned with OCI VCN Security List / NSG ingress rules (`infra/ansible/playbooks/bootstrap.yml`, `infra/ansible/group_vars/all/main.yml`).

---

## 2. Pre-Lockout `authorized_keys` Guard

To prevent locking operators out of the VPS when disabling password authentication, `infra/ansible/playbooks/bootstrap.yml` (Section 7, lines 382–429) enforces pre-flight assertions before writing `99-wikime-hardening.conf`:

1. **Admin User (`wikime_admin_user`, default `opc`)**:
   - Resolves the admin user's home directory via `ansible.builtin.getent` (`passwd`).
   - Stats `<home>/.ssh/authorized_keys` and asserts both `stat.exists` and `stat.size > 0`.
   - Aborts with `"Refusing to disable SSH password authentication: non-empty authorized_keys must exist for <wikime_admin_user>."` if the check fails.
2. **Deploy User (`wikime-deploy`, conditional)**:
   - When `vault_deploy_ssh_public_key` is non-empty, stats `/home/wikime-deploy/.ssh/authorized_keys` and asserts `stat.exists` and `stat.size > 0` before hardening `sshd`.
3. **Configuration Validation**:
   - Runs `sshd -t` immediately after templating `/etc/ssh/sshd_config.d/99-wikime-hardening.conf` and only reloads `sshd` via handler if syntax validation succeeds.

---

## 3. `wikime-deploy` Account & Key Restrictions

- **Least-Privilege Service User**: `wikime-deploy` (`wikime_deploy_user` in `infra/ansible/group_vars/all/main.yml`) runs rootless Podman containers with `subuid`/`subgid` range `200000:65536` and `loginctl enable-linger` so user-scoped systemd units persist across sessions.
- **No Default SSH Access**: `vault_deploy_ssh_public_key` defaults to `""` (`infra/ansible/group_vars/all/vault.example.yml`) because production deployments do not use inbound SSH.
- **Forwarding Restrictions (When Key Is Configured)**: If `vault_deploy_ssh_public_key` is explicitly populated for break-glass or manual operations, `bootstrap.yml` (lines 207–228) creates `/home/wikime-deploy/.ssh` (`0700`), writes `/home/wikime-deploy/.ssh/authorized_keys` (`0600`), and prepends `wikime_deploy_ssh_key_options`:
  - `no-port-forwarding`
  - `no-X11-forwarding`
  - `no-agent-forwarding`

---

## 4. Zero-SSH CI/CD Architecture

WikiMe does **not** store SSH private keys, host IP addresses, or VPS deploy credentials in GitHub Actions:

```mermaid
flowchart LR
    GHA["GitHub Actions (.github/workflows/ci-deploy.yml)"] -->|"1. Build amd64/arm64 + Trivy secret scan + provenance attestations"| GHCR["GHCR (ghcr.io)"]
    Timer["VPS systemd user timer (wikime-auto-deploy.timer, every 2min)"] -->|"2. Triggers oneshot service"| Script["/opt/wikime/bin/pull-deploy.sh"]
    Script -->|"3. Autonomous pull & digest check"| GHCR
    Script -->|"4. Fetches runtime secrets"| Vault["OCI Vault (Instance Principal)"]
```

1. **CI Pipeline (`.github/workflows/ci-deploy.yml`)**:
   - `infra-check` validates `infra/config/oci-secrets.json`, deployment test scripts, `shellcheck`, and `bootstrap.yml --syntax-check`.
   - `prepare-source` formats `wikime-web` and runs `aquasecurity/trivy-action` (`scanners: secret`, `exit-code: '1'`).
   - On pushes to `main`, `build-images` and `publish-manifests` build native `linux/amd64` and `linux/arm64` images for `wikime-web`, `wikime-backend`, and `wikime-db-migrate`, push multi-arch manifests (`sha-<commit>`, `production`, `latest`) to GHCR using `GITHUB_TOKEN`, and attach build provenance attestations (`actions/attest-build-provenance@v2`).
   - Zero inbound SSH connections are initiated from GitHub runners.
2. **Autonomous VPS Pull (`wikime-auto-deploy.timer`)**:
   - `bootstrap.yml` provisions `wikime-auto-deploy.service` (`ExecStart=/opt/wikime/bin/pull-deploy.sh`) and `wikime-auto-deploy.timer` (`OnUnitActiveSec=2min`, `wikime_auto_deploy_enabled: "true"`) under the `wikime-deploy` systemd user instance.
   - The host polls GHCR autonomously on schedule, pulls updated digests, injects secrets via OCI Vault Instance Principal, runs migrations, and recreates containers locally without external SSH exposure.
