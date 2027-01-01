# OCI Vault & Secrets Architecture (`alpha-vault-01`)

Authoritative specification for WikiMe secrets management, OCI Vault (`alpha-vault-01`, region `ap-mumbai-1`) trust boundaries, OCI naming conventions, active secret inventory, and operator commands.

---

## 1. Architecture & Trust Boundaries

### Production Runtime Flow (Read-Only Instance Principal on `alpha-home-01`)

Production runs on `alpha-home-01` with **read-only** access to OCI Vault:

1. **Identity & IAM Policy:** Compute instance `alpha-home-01` belongs to Dynamic Group `alpha-dg-instances-01`, which is granted read-only secret-bundle access by IAM Policy `alpha-policy-vault-read-01` targeting `alpha-vault-01`.
2. **Host-Side Fetcher:** On deployment or preflight check, the `wikime-deploy` user executes `infra/scripts/fetch-oci-secrets.py` (installed at `/opt/wikime/bin/fetch-oci-secrets.py`) using the host-installed `python39-oci-sdk` (`InstancePrincipalsSecurityTokenSigner` and `SecretsClient.get_secret_bundle_by_name`). No OCI CLI or in-container OCI SDK is used.
3. **Configuration Inputs (Non-Secret):**
   - `/opt/wikime/env/oci-vault.env` (`0640`): `OCI_VAULT_ENABLED`, `OCI_VAULT_OCID`, `OCI_REGION`, `OCI_SECRET_MAP_FILE`.
   - `/opt/wikime/config/oci-secrets.json` (`0640`): mapping of environment variable names to OCI Vault secret names, conditional `required` rules, and container targets.
   - `/opt/wikime/env/prod.env` (`0600`): non-secret application settings (ports, domain, database host/user/name, feature flags) when `wikime_oci_vault_enabled: "true"`.
4. **Validation Invariants (`fetch-oci-secrets.py`):**
   - Strictly decodes `BASE64` UTF-8 bundle payloads, strips trailing `\r\n`, and rejects empty values or embedded newlines.
   - Rejects insecure placeholder markers (`changeme`, `change-me`, `change_me`, `dev-secret`, `dev_secret`, `insecure`, `placeholder`).
   - Enforces `JWT_SECRET` length `>= 32` characters.
   - Enforces `OWNER_PASSWORD_HASH` starts with `$argon2id$` and contains no whitespace.
5. **RAM-Only Scoped Env Materialization (`POSTGRES_PROVIDER=local|neon`):**
   - Secrets are written only to RAM-backed storage (`$XDG_RUNTIME_DIR` or `/dev/shm`) inside a `0700` temporary directory as `0600` container-scoped files:
     - `postgres.env` (`local` provider only): `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` (no `POSTGRES_URL`).
     - `qdrant.env` (`QDRANT_PROVIDER=local` only): `QDRANT_API_KEY` (mapped for local `wikime-qdrant.service` Quadlet; omitted under `QDRANT_PROVIDER=cloud`).
     - `backend.env`: non-secret base config + backend secrets (`POSTGRES_PASSWORD`, `JWT_SECRET`, `RESEND_API_KEY`, `GOOGLE_CLIENT_SECRET`, `QDRANT_API_KEY`, `AI_INTERNAL_TOKEN`) + derived `POSTGRES_URL`.
     - `worker.env`: non-secret base config + email outbox worker secrets (`POSTGRES_PASSWORD`, `JWT_SECRET`, `RESEND_API_KEY`) + derived `POSTGRES_URL`.
     - `knowledge-worker.env`: non-secret base config + knowledge ingestion worker secrets (`POSTGRES_PASSWORD` on `local`, `NVIDIA_API_KEY`, `QDRANT_API_KEY`) + derived `POSTGRES_URL`.
     - `ai.env`: non-secret base config + `wikime-ai` secrets (`POSTGRES_PASSWORD`, `NVIDIA_API_KEY`, `AI_INTERNAL_TOKEN`, `QDRANT_API_KEY`) + derived `POSTGRES_URL`.
     - `migrate.env`: migration subset (`POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_MIGRATE_USER`, `OWNER_EMAIL`, `OWNER_DISPLAY_NAME`, `DEFAULT_ORG_NAME`, `DEFAULT_WORKSPACE_NAME`, `MAX_RETRIES`, `RETRY_DELAY_SECONDS`) + DB password, `OWNER_PASSWORD_HASH`, `QDRANT_API_KEY` (`when:QDRANT_ENABLED=true`), and derived `POSTGRES_URL`.
     - `web.env`: **secret-free** allowlisted subset (`PORT`, `NODE_ENV`, `PUBLIC_WEB_URL`, `BACKEND_INTERNAL_URL`, `DOMAIN`, `WEB_HOST_PORT`).
   - `POSTGRES_URL` is derived at runtime using `urllib.parse.quote_plus` escaping:
     - On `POSTGRES_PROVIDER=neon` (**live production since `V1_033` Phase 3 cutover on `2026-12-11`**): uses target-scoped Neon passwords (`alpha-home-01-wikime-neon-app-password` for `backend`, `worker`, `knowledge_worker`, `ai` as `wikime_app`, and `alpha-home-01-wikime-neon-migrate-password` for `migrate` as `wikime_migrate`) + direct Neon endpoint `POSTGRES_HOST` + `?sslmode=verify-full` (and omits `postgres.env`).
     - On `POSTGRES_PROVIDER=local` (retired from production; 14-day local volume hold): used `POSTGRES_PASSWORD` (`alpha-home-01-wikime-postgres-password`).
   - Scoped files are passed via `podman run --env-file` and removed after container startup; containers never hold OCI credentials.
   - **DataOps & Pulse Boundary:** DataOps fetches its own read-only backup credential (`alpha-home-01-wikime-neon-backup-password`) independently under its dedicated OS user; Pulse receives **zero** Vault access, database credentials, or encryption keys.

### Operator Writes (Strictly Laptop-Only)

- **Trust boundary:** `alpha-home-01` has **read-only** OCI IAM permissions. It cannot create, update, rotate, or delete secrets in `alpha-vault-01`.
- **Laptop-only writes:** `oci-secret-add` and all `oci vault` administrative mutations run **strictly from the operator's laptop** using personal OCI CLI credentials. Never install or implement write scripts on `alpha-home-01`.

### Other Secret Mechanisms (Clarification)

| Mechanism | Status | Purpose & Rules |
| --- | --- | --- |
| **OCI Vault (`alpha-vault-01`)** | **Active (Primary)** | `wikime_oci_vault_enabled: "true"` in `infra/ansible/group_vars/all/main.yml`. Primary production secret source via Instance Principal. |
| **Ansible Vault (`infra/ansible/group_vars/all/vault.yml`)** | **Bootstrap Fallback** | Gitignored, `ansible-vault`-encrypted fallback used only when `wikime_oci_vault_enabled` is `"false"` (or for optional private GHCR/SSH bootstrap variables in `vault.example.yml`). |
| **OpenBao (`wikime_openbao_enabled`)** | **Disabled (Legacy)** | Set to `"false"` in `infra/ansible/group_vars/all/main.yml`. Legacy AppRole KV v2 flow is inactive. |
| **Local Dev `.env`** | **Local Dev Only** | `.env` and `.env.*` (except `!.env.example`) are gitignored. Local development uses synthetic dev values only—never real production keys. |

---

## 2. OCI Server & Infrastructure Naming Conventions

### Server Naming (`<namespace>-<role>-<index>`)

Server names follow `<namespace>-<role>-<index>`. The WikiMe production host is **`alpha-home-01`**, **NEVER** `alpha-home-server`.

| Hostname / Display Name | Namespace | Role | Index | Purpose |
| --- | --- | --- | --- | --- |
| `alpha-home-01` | `alpha` | `home` | `01` | Primary WikiMe application & reverse-proxy host (Oracle Linux 9) |
| `alpha-db-01` | `alpha` | `db` | `01` | Dedicated database node (if separated from `alpha-home-01`) |
| `alpha-cache-01` | `alpha` | `cache` | `01` | Dedicated in-memory cache / vector store node |
| `alpha-worker-01` | `alpha` | `worker` | `01` | Dedicated background worker / async processing node |
| `alpha-gateway-01` | `alpha` | `gateway` | `01` | Edge reverse-proxy / ingress gateway node |

### OCI Resource Naming (`<namespace>-<resource-type>-<purpose>-<index>`)

| Resource Name | OCI Resource Type | Purpose |
| --- | --- | --- |
| `alpha-vcn-01` | Virtual Cloud Network (VCN) | Primary `alpha` compartment network |
| `alpha-subnet-public-01` | Subnet | Public-facing subnet (HTTPS/SSH ingress) |
| `alpha-subnet-private-01` | Subnet | Private internal subnet |
| `alpha-igw-01` | Internet Gateway | Public internet egress/ingress for `alpha-vcn-01` |
| `alpha-nat-01` | NAT Gateway | Outbound internet access for private subnets |
| `alpha-rt-public-01` | Route Table | Routing rules for `alpha-subnet-public-01` |
| `alpha-sl-private-01` | Security List | Baseline firewall rules for `alpha-subnet-private-01` |
| `alpha-nsg-db-01` | Network Security Group | Fine-grained ingress/egress rules for database traffic |
| `alpha-vault-01` | OCI Vault | Primary KMS/Secrets Vault (`ap-mumbai-1`) |
| `alpha-key-01` | Master Encryption Key | KMS encryption key protecting secrets in `alpha-vault-01` |
| `alpha-dg-instances-01` | Dynamic Group | Instance Principal membership group containing `alpha-home-01` |
| `alpha-policy-vault-read-01` | IAM Policy | Read-only `secret-bundle` access for `alpha-dg-instances-01` on `alpha-vault-01` |
| `alpha-vol-db-01` | Block Volume | Persistent block storage for database data |
| `alpha-bucket-backup-01` | Object Storage Bucket | Encrypted database and state backups |

### 7 Strict Naming Rules

1. **Always lowercase:** Use lowercase ASCII (`a-z`, `0-9`, `-`) for every resource, server, and secret name.
2. **Hyphens only:** Never use underscores (`_`), dots, or spaces in OCI resource or secret names.
3. **2-digit zero-padded indexes:** Always suffix countable resources and servers with `01`, `02`, `03` (never `1` or `001`).
4. **Purpose, not hardware:** Name by role (`home`, `db`, `gateway`), never by CPU, RAM, or cloud shape (`arm`, `4cpu`, `flex`).
5. **Avoid redundant `server`:** Use `alpha-home-01`, **never** `alpha-home-server`.
6. **OCI display name == Linux OS hostname:** The OCI Compute instance display name must match `hostname` (`alpha-home-01`).
7. **Never encode secret versions in names:** Never append `-v1`, `-v2`, or dates to secret names; OCI Vault tracks version numbers natively.

---

## 3. Secret Naming Conventions & Vault Inventory

### Naming Patterns

- **General / Global Scope:** `<namespace>-<scope>-<application>-<credential>` (for cross-host shared credentials, `<scope>` is `global`, e.g., `alpha-global-nvidia-api-key`).
- **Database & Host-Scoped Services (Strict):** `<server-name>-<app-name>-<service>-<credential-type>`
  - Always use `password` (never `pass`) for password credentials.
  - Example: `alpha-home-01-wikime-postgres-password`.

### `infra/config/oci-secrets.json` Active-Keys-Only Rule

> **Rule:** `infra/config/oci-secrets.json` MUST contain **only** secrets actively used by WikiMe. Do **not** pre-add disabled OAuth secrets, future database passwords, or unrelated global AI keys until those integrations are provisioned and enabled.

### Vault Inventory

#### Active WikiMe Runtime Keys (in `infra/config/oci-secrets.json`)

> **Live Provider Note (`V1_056` Cutover Complete `2027-01-01`):** Production runs local PostgreSQL 18 (`POSTGRES_PROVIDER=local`), local Qdrant `v1.21.0` (`QDRANT_PROVIDER=local`, `QDRANT_ENABLED=true`, collection `wikime_memories_qwen3_8b_1024`), and Modal `wikime-inference` (`EMBEDDING_PROVIDER=modal-qwen3`, `RERANK_PROVIDER=modal-qwen3`). Per the active-only rule, `infra/config/oci-secrets.json` maps the **11 active runtime keys** below (`POSTGRES_PASSWORD`, `JWT_SECRET`, `OWNER_PASSWORD_HASH`, `RESEND_API_KEY`, `RESEND_WEBHOOK_SECRET`, `GOOGLE_CLIENT_SECRET`, `QDRANT_API_KEY`, `NVIDIA_API_KEY`, `EMBEDDING_API_KEY`, `RERANK_API_KEY`, and `AI_INTERNAL_TOKEN`). All existing `alpha-vault-01` secrets (`NEON_*`, `CLOUDFLARE_API_TOKEN`, etc.) remain `ACTIVE` and untouched in Vault; they are simply unmapped from `oci-secrets.json`.

| OCI Secret Name | Env Var | `required` Rule | Container Targets | Notes |
| --- | --- | --- | --- | --- |
| `alpha-home-01-wikime-postgres-password` | `POSTGRES_PASSWORD` | `when:POSTGRES_PROVIDER=local` | `postgres`, `migrate`, `backend`, `worker`, `ai`, `knowledge_worker` | Reused for local PG 18 (`wikime` role); derives `POSTGRES_URL` (`wikime-postgres:5432`) |
| `alpha-home-01-wikime-jwt-secret` | `JWT_SECRET` | `always` | `backend`, `worker` | Minimum 32 characters |
| `alpha-home-01-wikime-owner-password-hash` | `OWNER_PASSWORD_HASH` | `when_nonempty:OWNER_EMAIL` | `migrate` | Must be a valid `$argon2id$` hash with no whitespace |
| `alpha-home-01-wikime-resend-api-key` | `RESEND_API_KEY` | `when:RESEND_ENABLED=true` | `backend`, `worker` | Resend sending key (`wikime_resend_enabled: "true"`) |
| `alpha-home-01-wikime-resend-webhook-secret` | `RESEND_WEBHOOK_SECRET` | `when:RESEND_WEBHOOK_ENABLED=true` | `backend` | Resend Svix webhook signing secret (`wikime_resend_webhook_enabled: "true"`) |
| `alpha-home-01-wikime-google-client-secret` | `GOOGLE_CLIENT_SECRET` | `when:GOOGLE_OAUTH_ENABLED=true` | `backend` | Google OIDC client secret for `alpha-home-01-wikime-web-client` |
| `alpha-home-01-wikime-qdrant-01` | `QDRANT_API_KEY` | `when:QDRANT_ENABLED=true` | `qdrant`, `migrate`, `backend`, `ai`, `knowledge_worker` | Reused for local `wikime-qdrant` (`v1.21.0`, `http://wikime-qdrant:6333`, `wikime_memories_qwen3_8b_1024`) |
| `alpha-home-01-wikime-nvidia-api-key` | `NVIDIA_API_KEY` | `when:AI_ENABLED=true` | `ai`, `knowledge_worker` | NVIDIA NIM key for Nemotron 3.5 LLM/ASR (`wikime_ai_enabled: "true"`) |
| `alpha-home-01-wikime-embedding-api-key` | `EMBEDDING_API_KEY` | `when:EMBEDDING_PROVIDER=modal-qwen3` | `ai`, `knowledge_worker` | Modal `EmbedWorker` Bearer token (`wikime-embed-api`) |
| `alpha-home-01-wikime-rerank-api-key` | `RERANK_API_KEY` | `when:RERANK_PROVIDER=modal-qwen3` | `ai` | Modal `RerankWorker` Bearer token (`wikime-rerank-api`) |
| `alpha-home-01-wikime-ai-internal-token` | `AI_INTERNAL_TOKEN` | `when:AI_ENABLED=true` | `backend`, `ai` | Constant-time `X-Internal-Service-Token` authenticating `wikime-backend` -> `wikime-ai` `/internal/v1/*` |

#### Valid Non-WikiMe Global Key (Excluded from `oci-secrets.json`)

| OCI Secret Name | Status | Notes |
| --- | --- | --- |
| `alpha-global-nvidia-api-key` | Valid global key | Shared outside WikiMe; MUST remain excluded from `infra/config/oci-secrets.json` (WikiMe uses host-scoped `alpha-home-01-wikime-nvidia-api-key`) |

#### Legacy Non-Compliant Key (Audit Finding)

| OCI Secret Name | Issue | Remediation |
| --- | --- | --- |
| `global-nvidia-api-key` | Missing `alpha-` namespace prefix; duplicate of `alpha-global-nvidia-api-key` | Pending verification that no workload references it, followed by **laptop-only** deletion via `docs/authentication/runbooks/remove-secret.md` |

#### Approved Cutover & Future Names (Not Yet in `infra/config/oci-secrets.json`)

Provision in `alpha-vault-01` and add to `infra/config/oci-secrets.json` **only** at Phase 2/3 cutover or when the corresponding service/feature is enabled (local disposable `wikime-redis` for cache and post-commit wake signaling requires zero Vault secrets and remains excluded from `oci-secrets.json`):

| Category | Approved OCI Secret Name | Target Env Var / Role | Activation Gate |
| --- | --- | --- | --- |
| Neon Backup (DataOps) | `alpha-home-01-wikime-neon-backup-password` | `wikime_backup` read-only role | Provisioned in Vault; consumed by DataOps worker only (excluded from WikiMe `oci-secrets.json`) |
| Neon Admin (Break-Glass) | `alpha-home-01-wikime-neon-owner-password` | `wikime_owner` project owner (`alpha-home-01-wikime-postgres`) | Optional operator break-glass secret in `alpha-vault-01`; excluded from `oci-secrets.json` |
| Legacy Local PG (Hold) | `alpha-home-01-wikime-postgres-password` | `POSTGRES_PASSWORD` (pre-cutover) | Unmapped from `oci-secrets.json` after Phase 3 cutover; retain during 14-day local volume hold (`2026-12-25`) |
| Modal Inference (`V1_056`) | `alpha-home-01-wikime-embedding-api-key` | `EMBEDDING_API_KEY` (`when:EMBEDDING_PROVIDER=modal-qwen3`, `targets: ["ai", "knowledge_worker"]`) | Already created in `alpha-vault-01`; map in `oci-secrets.json` only at `V1_056` Phase 5 cutover |
| Modal Inference (`V1_056`) | `alpha-home-01-wikime-rerank-api-key` | `RERANK_API_KEY` (`when:RERANK_PROVIDER=modal-qwen3`, `targets: ["ai"]`) | Already created in `alpha-vault-01`; map in `oci-secrets.json` only at `V1_056` Phase 5 cutover |
| Email Webhooks (`V1_046`) | `alpha-home-01-wikime-resend-webhook-secret` | `RESEND_WEBHOOK_SECRET` (`backend` only) | Deploy verified `/api/v1/webhooks/resend` endpoint first (`wikime_resend_webhook_enabled: "false"`); provision from laptop, map in `oci-secrets.json` (`targets: ["backend"]`, `required: "when:RESEND_WEBHOOK_ENABLED=true"`), flip `wikime_resend_webhook_enabled: "true"`, then activate Resend webhook subscription |
| OAuth | `alpha-home-01-wikime-github-client-secret` | `GITHUB_CLIENT_SECRET` | Enable only when `wikime_github_oauth_enabled: "true"` |
| Databases (Deferred) | `alpha-home-01-wikime-mongodb-password` | `MONGODB_PASSWORD` | Deferred; requires [`docs/database/atlas-contract.md`](../database/atlas-contract.md) & owning feature |
| Databases | `alpha-home-01-wikime-cassandra-password` | `CASSANDRA_PASSWORD` | Future only |
| Vector / Cache / Search | `alpha-home-01-wikime-redis-password` | `REDIS_PASSWORD` | Deferred in v1; if ever enabled, local Redis is disposable/in-memory (provision only if Redis auth is enabled) |
| Vector / Cache / Search | `alpha-home-01-wikime-elasticsearch-password` | `ELASTICSEARCH_PASSWORD` | Future only |
| Global AI | `alpha-global-gemini-api-key` | Non-WikiMe / future global scope | Shared global key (excluded from `oci-secrets.json`) |
| Global AI | `alpha-global-openai-api-key` | Non-WikiMe / future global scope | Shared global key (excluded from `oci-secrets.json`) |

> **`V1_056` Vault Continuity Note:** Existing `alpha-vault-01` secrets (`NEON_*`, `CLOUDFLARE_API_TOKEN`, `alpha-home-01-wikime-postgres-password`, and `alpha-home-01-wikime-qdrant-01`) remain `ACTIVE` and untouched. At `V1_056` cutover, local PostgreSQL 18 reuses `alpha-home-01-wikime-postgres-password` and local `wikime-qdrant` reuses `alpha-home-01-wikime-qdrant-01`.

---

## 4. Operator & Agent Commands

### Laptop-Only Secret Creation / Rotation (`oci-secret-add`)

Run **only on the operator laptop** (never on `alpha-home-01`). `oci-secret-add` prompts securely for the secret value via hidden input—**never pass plaintext secret values in CLI arguments, shell history, or git-tracked files**.

```bash
# Active WikiMe runtime secrets (alpha-home-01)
oci-secret-add alpha-vault-01 alpha-home-01 wikime-postgres-password
oci-secret-add alpha-vault-01 alpha-home-01 wikime-jwt-secret
oci-secret-add alpha-vault-01 alpha-home-01 wikime-owner-password-hash
oci-secret-add alpha-vault-01 alpha-home-01 wikime-resend-api-key
oci-secret-add alpha-vault-01 alpha-home-01 wikime-google-client-secret
oci-secret-add alpha-vault-01 alpha-home-01 wikime-nvidia-api-key
oci-secret-add alpha-vault-01 alpha-home-01 wikime-ai-internal-token
oci-secret-add alpha-vault-01 alpha-home-01 wikime-qdrant-01

# Neon cutover & backup secrets (alpha-home-01-wikime-postgres; map app/migrate in oci-secrets.json only at cutover)
oci-secret-add alpha-vault-01 alpha-home-01 wikime-neon-app-password
oci-secret-add alpha-vault-01 alpha-home-01 wikime-neon-migrate-password
oci-secret-add alpha-vault-01 alpha-home-01 wikime-neon-backup-password
# Optional break-glass project owner password:
# oci-secret-add alpha-vault-01 alpha-home-01 wikime-neon-owner-password

# Approved future service secrets (provision only when enabling the service)
# Resend webhook signing secret (V1_046: provision AFTER deploying endpoint, before enabling subscription)
oci-secret-add alpha-vault-01 alpha-home-01 wikime-resend-webhook-secret
oci-secret-add alpha-vault-01 alpha-home-01 wikime-github-client-secret
oci-secret-add alpha-vault-01 alpha-home-01 wikime-mongodb-password
oci-secret-add alpha-vault-01 alpha-home-01 wikime-cassandra-password
oci-secret-add alpha-vault-01 alpha-home-01 wikime-redis-password
oci-secret-add alpha-vault-01 alpha-home-01 wikime-elasticsearch-password
```

#### Resend Webhook Activation Order (`V1_046`)

1. Deploy `V1_046` with `wikime_resend_webhook_enabled: "false"` so `POST /api/v1/webhooks/resend` is live without rejecting traffic before the signing secret is mapped.
2. From the **operator laptop only**, store the Resend Svix signing secret in `alpha-vault-01`:
   ```bash
   oci-secret-add alpha-vault-01 alpha-home-01 wikime-resend-webhook-secret
   ```
3. Add `"RESEND_WEBHOOK_SECRET"` (`secret_name: "alpha-home-01-wikime-resend-webhook-secret"`, `required: "when:RESEND_WEBHOOK_ENABLED=true"`, `targets: ["backend"]`) to `infra/config/oci-secrets.json` (and `"RESEND_WEBHOOK_SECRET"` to `secret_keys`), set `wikime_resend_webhook_enabled: "true"` in `infra/ansible/group_vars/all/main.yml`, update host config, and verify on `alpha-home-01` via `--check-only` before activating the Resend webhook subscription for `email.delivered`, `email.delivery_delayed`, `email.bounced`, `email.complained`, and `email.failed`.

> **Global keys:** Use `global` as the scope argument instead of a server name when provisioning shared cross-host keys (e.g., `oci-secret-add alpha-vault-01 global gemini-api-key` or `oci-secret-add alpha-vault-01 global openai-api-key` -> `alpha-global-*`).

### Argon2id Owner Hash Generation (Operator Laptop)

Generate `alpha-home-01-wikime-owner-password-hash` locally without exposing the plaintext password in shell history:

```bash
python3 -m pip install --user argon2-cffi
python3 -c 'import getpass; from argon2 import PasswordHasher; print(PasswordHasher().hash(getpass.getpass("Owner password: ")))'
```

Paste the resulting `$argon2id$...` string when prompted by `oci-secret-add alpha-vault-01 alpha-home-01 wikime-owner-password-hash`.

### Server-Side Read-Only Verification (`alpha-home-01`)

Verify Instance Principal access, mapping completeness (including `QDRANT_API_KEY` -> `alpha-home-01-wikime-qdrant-01` when `QDRANT_ENABLED=true`), and secret validation invariants on `alpha-home-01` as `wikime-deploy` without writing env files or printing secret values:

```bash
# Repository wrapper script
scripts/authentication/check-host-secrets.sh

# Direct host command
python3 /opt/wikime/bin/fetch-oci-secrets.py \
  --base-env /opt/wikime/env/prod.env \
  --map /opt/wikime/config/oci-secrets.json \
  --vault-env /opt/wikime/env/oci-vault.env \
  --check-only
```

`--check-only` prints only non-secret validation status (resolved secret names, OCI Vault version numbers, and target containers) and exits non-zero if `alpha-home-01-wikime-qdrant-01` or any required active secret is missing, empty, or contains placeholder text/embedded newlines.

---

## 5. Industry Practices Checklist

- [ ] **Separate credentials per database and per application:** Never share passwords across PostgreSQL, MongoDB, Cassandra, Redis, Elasticsearch, or separate apps.
- [ ] **Cryptographically random secret generation:** Generate DB passwords and `JWT_SECRET` (`>= 32` chars, e.g., `openssl rand -hex 32`) randomly—never reuse human passwords or placeholders.
- [ ] **Non-secret config stays out of Vault:** Store hostnames, ports, DB names, non-secret usernames, and feature flags in `/opt/wikime/env/prod.env` via `infra/ansible/group_vars/all/main.yml`.
- [ ] **Runtime URL assembly:** Assemble connection DSNs (`derived.POSTGRES_URL`) at deploy time using `quote_plus`-encoded credentials rather than storing full URLs in Vault.
- [ ] **Zero secret leakage in logs/stdout:** Never print secret values to stdout, stderr, systemd journals, or CI logs; verify with `--check-only` and `no_log: true` in Ansible.
- [ ] **RAM-only, least-privilege scoping:** Materialize `0600` runtime env files only in `$XDG_RUNTIME_DIR` or `/dev/shm`, keep `web.env` secret-free, and clean up temporary files after container start.
- [ ] **Native version pinning, clean names:** Pin and track immutable OCI Vault `version_number` metadata (`--versions-file` / `--pin-versions`), never version suffixes in secret names.
