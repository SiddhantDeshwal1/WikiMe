# Server Naming, Host Layout & Rootless Podman

## 1. Server Naming Convention & Invariants

All OCI compute hosts follow the `<namespace>-<role>-<index>` naming standard:

- **`<namespace>`**: Environment or infrastructure namespace (e.g., `alpha`).
- **`<role>`**: Primary workload role (`home`, `infra`, `db`, `monitor`, `worker`, `gateway`).
- **`<index>`**: Zero-padded two-digit sequence (`01`, `02`, ...).

### Strict Invariants

1. **Canonical Production Server Name**: The active production server name is **`alpha-home-01`** — never `alpha-home-server`. OCI Vault secret names mirror this canonical prefix (`alpha-home-01-wikime-*`).
2. **Hostname Parity**: The OCI compute instance **Display Name** must strictly equal the **Linux OS hostname** (`hostnamectl` / `hostname`) so inventory, Vault mappings, and operational logs remain unambiguous.

### Recommended Server Roles

| Server Name | Role | Status | Purpose |
| :--- | :--- | :--- | :--- |
| `alpha-home-01` | Primary Single-Node Host | Active | Oracle Linux 9 host running Caddy + rootless Podman (`wikime-web`, `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, `wikime-ai`, `wikime-postgres`, `wikime-qdrant`) |
| `alpha-home-02` | Secondary / Standby App Host | Planned | Horizontal app expansion or active-standby failover node in `alpha-subnet-public-01` |
| `alpha-infra-01` | Primary Shared Infra Node | Planned | Internal platform services (secret brokers, registries, CI runners) |
| `alpha-infra-02` | Secondary Shared Infra Node | Planned | Redundant internal platform node in `alpha-subnet-private-01` (e.g., future isolated `wikime-qdrant` / `wikime-ai` / optional cache tier) |
| `alpha-db-01` | Dedicated Database Host | Planned | Isolated PostgreSQL primary in `alpha-subnet-private-01` protected by `alpha-nsg-db-01` |
| `alpha-monitor-01` | Observability Host | Planned | Metrics, log aggregation, and alerting stack |
| `alpha-worker-01` | Async Worker Host | Planned | Dedicated background ingestion and AI worker compute |
| `alpha-gateway-01` | Dedicated Edge Proxy | Planned | Standalone TLS termination and ingress routing edge |

## 2. `/opt/wikime/` Host Directory Layout

Provisioned by `infra/ansible/playbooks/bootstrap.yml` with base ownership `wikime-deploy:wikime-deploy` and mode `0750`:

```text
/opt/wikime/                              # 0750 wikime-deploy:wikime-deploy
├── bootstrap.version                     # 0640 BOOTSTRAP_VERSION=1 marker checked by deploy.sh
├── bin/                                  # 0750 deployment & secret tooling
│   ├── deploy.sh                         # 0750 flock-locked, health-gated rollout & rollback script
│   ├── pull-deploy.sh                    # 0750 GHCR digest & OCI Vault version poller
│   ├── fetch-oci-secrets.py              # 0750 OCI Instance Principal secret resolver
│   └── healthcheck.sh                    # 0750 shared HTTP/container probe helpers
├── config/                               # 0750 non-secret configuration
│   └── oci-secrets.json                  # 0640 env-var-to-OCI-secret-name & target mapping
├── env/                                  # 0750 environment definitions
│   ├── prod.env                          # 0600 non-secret runtime config when OCI Vault is enabled
│   ├── oci-vault.env                     # 0640 OCI_VAULT_ENABLED, OCI_VAULT_OCID, OCI_REGION, map path
│   └── openbao.env                       # 0600 optional legacy OpenBao AppRole config (if enabled)
├── releases/                             # 0750 release state & locking
│   ├── deploy.lock                       # Exclusive flock lock for deployments
│   ├── current.env                       # Active web/backend/ai/migrate image digests
│   ├── previous.env                      # Last known-good digests for automatic/manual rollback
│   └── current-secrets.json              # Last deployed OCI secret version numbers
├── logs/                                 # 0750 failure diagnostics
│   ├── failed-*.log                      # Activation / live-check failure logs
│   └── candidate-failed-*.log            # Pre-cutover candidate failure logs
└── backups/                              # 0750 database backup staging directory
```

## 3. `wikime-deploy` Rootless Podman User Setup

`infra/ansible/playbooks/bootstrap.yml` configures an unprivileged service user (`wikime-deploy`) on Oracle Linux 9 so containers never run as `root`:

- **OS Prerequisites (`wikime_packages`)**: `acl`, `podman`, `fuse-overlayfs`, `slirp4netns`, `passt`, `shadow-utils`, `policycoreutils-python-utils`, `logrotate`, `tar`, `jq`, `dnf-plugins-core`.
- **User & Subordinate IDs**:
  - User `wikime-deploy`, primary group `wikime-deploy`, shell `/bin/bash`, home `/home/wikime-deploy`.
  - Subordinate UID and GID ranges `200000-265535` (`65536` IDs) allocated in `/etc/subuid` and `/etc/subgid`.
- **Systemd Lingering**: `loginctl enable-linger wikime-deploy` (`/var/lib/systemd/linger/wikime-deploy`) and `user@<uid>.service` keep rootless containers and user timers running across logouts and reboots.
- **Rootless Networking & Storage**:
  - Bridge network `wikime-net` created under `wikime-deploy`.
  - Persistent volume `wikime_postgres_data` created under `wikime-deploy` for PostgreSQL.
  - Persistent volume `wikime_qdrant_data` created under `wikime-deploy` for Qdrant 2,048-dim vectors.
  - Persistent private volume `wikime_uploads_data` created under `wikime-deploy`, mounted exclusively by `wikime-backend` and `wikime-knowledge-worker` for validated uploaded files.
- **Systemd User Units (`/home/wikime-deploy/.config/`)**:
  - `.config/containers/systemd/wikime-postgres.container` (`0640`): Podman Quadlet generating `wikime-postgres.service` (`MemoryMax=512M`, `Restart=always`, pre-start `fetch-oci-secrets.py --target postgres` into `%t/wikime-pg/postgres.env`).
  - `.config/containers/systemd/wikime-qdrant.container` (`0640`): Podman Quadlet generating `wikime-qdrant.service` (`Restart=always`, volume `wikime_qdrant_data`, pre-start `fetch-oci-secrets.py --target qdrant` into `%t/wikime-qdrant/qdrant.env` for `QDRANT_API_KEY`).
  - `.config/systemd/user/wikime-auto-deploy.service` (`0640`): Oneshot unit invoking `/opt/wikime/bin/pull-deploy.sh`.
  - `.config/systemd/user/wikime-auto-deploy.timer` (`0640`): Polls every `2min` (`OnBootSec=45s`, `OnActiveSec=2min`, `OnUnitActiveSec=2min`, `AccuracySec=15s`, `Persistent=true`).
  - `/usr/lib/systemd/user/podman-restart.service`: Enabled so containers marked `--restart=unless-stopped` (`wikime-backend`, `wikime-web`, `wikime-outbox-worker`, `wikime-knowledge-worker`, `wikime-ai`) start automatically on boot.
- **SSH Hardening & Optional Deploy Key**:
  - `/etc/ssh/sshd_config.d/99-wikime-hardening.conf` enforces `PasswordAuthentication no`, `PermitRootLogin no`, `PubkeyAuthentication yes`, and `KbdInteractiveAuthentication no`.
  - Automated CI/CD uses pull-based GHCR deployment with zero inbound SSH secrets; if `vault_deploy_ssh_public_key` is optionally supplied, it is written to `/home/wikime-deploy/.ssh/authorized_keys` (`0600`) with `no-port-forwarding,no-X11-forwarding,no-agent-forwarding`.
