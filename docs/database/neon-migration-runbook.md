# Neon PostgreSQL Migration Runbook (`alpha-home-01-wikime-postgres`)

This runbook governs the migration of WikiMe's canonical PostgreSQL database from the local `wikime-postgres` Podman Quadlet (**PostgreSQL 16.16**) on `alpha-home-01` to **Neon PostgreSQL 18** (`alpha-home-01-wikime-postgres`, project ID `flat-brook-78326106`, `V1_033`).

> **Live vs. Target Status:** **Neon PostgreSQL 18 (`alpha-home-01-wikime-postgres` / `flat-brook-78326106`) is now the active live production database (`POSTGRES_PROVIDER=neon`, cut over on `2026-12-11T12:29:03Z`)**. Local `wikime-postgres.service` is stopped and disabled, and `wikime_postgres_data` plus `/opt/wikime/backups/cutover-frozen-20261211.dump` are preserved untouched for the **14-day hold (until `2026-12-25`)**. Do not switch back to `local` without following the irreversible post-write boundary procedure below.

---

## 1. Target Cloud Architecture & Roles

| Attribute | Target Specification |
| --- | --- |
| **Provider / Project** | Neon PostgreSQL (`alpha-home-01-wikime-postgres`, project ID `flat-brook-78326106`, branch `main` / `br-lingering-base-bidlqex7`, direct endpoint `ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech`) |
| **Version Migration** | Local **PostgreSQL 16.16** (`postgres:16-alpine`) → Neon **PostgreSQL 18** (via pinned ARM64 `pgcopydb` supporting PG 18 + matching PG 18 client tools) |
| **Region** | `aws-ap-southeast-1` |
| **Database** | `wikime` |
| **Extension** | `pgcrypto` (required by `0001_initial_auth_schema.sql`) |
| **Connection Mode** | **Direct (non-pooled) endpoint** with TLS `sslmode=verify-full` |
| **Runtime Toggle** | `POSTGRES_PROVIDER=local\|neon` (`wikime_postgres_provider` in `infra/ansible/group_vars/all/main.yml`) |
| **Free-Plan Ceiling & Auto-Suspend** | 1 GB storage, 5 GB/month egress, 100 CU-hours/month shared quota; `wikime-outbox-worker` + `wikime-knowledge-worker` use `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff (`360s` max on Neon) to support Neon Free auto-suspend cleanly |

### Least-Privilege PostgreSQL Roles

| Role | Purpose | Privileges | Runtime Consumers |
| --- | --- | --- | --- |
| `wikime_migrate` | Schema owner & migration runner | Owns schema/objects, runs `wikime-db-migrate` (`migrate`, `seed-owner`), configures `ALTER DEFAULT PRIVILEGES` | `wikime-db-migrate` (one-shot deploy job) |
| `wikime_app` | Application runtime DML | `USAGE` on schema `public`; `SELECT, INSERT, UPDATE, DELETE` on tables and `USAGE, SELECT` on sequences; **no DDL or ownership** | `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, `wikime-ai` |
| `wikime_backup` | Independent cloud backup reader | Read-only `SELECT` across tables/sequences for logical exports; **no write or DDL privileges** | DataOps backup worker (`alpha-home-01` -> OCI `alpha-database-backups`) |

---

## 2. Phase 0–2 Pre-Cutover Preparation

### 2.1 Live Inventory & Capacity Gate
Before touching replication or provisioning:
1. Run read-only inventory on `alpha-home-01` (`wikime-postgres` **PostgreSQL 16.16** version confirmation, DB/table sizes, row counts, extensions, roles, indexes, `schema_migrations` checksums, current `wal_level`, replication slots/senders, host free disk, and running container digests).
2. Confirm no unexpected writers exist outside `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, `wikime-ai`, and `wikime-db-migrate`.
3. Verify Neon `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, **PostgreSQL 18**) storage, compute (100 CU-hours/month shared quota accounting for `wikime-outbox-worker` and `wikime-knowledge-worker` using `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff up to `360s` max on Neon so idle compute auto-suspends cleanly), and monthly egress budget (including daily DataOps PG 18 `pg_dump` exports).

### 2.2 Neon Provisioning & Network Verification
1. Provision database `wikime`, extension `pgcrypto`, roles (`wikime_owner`, `wikime_migrate`, `wikime_app`, `wikime_backup` with password authentication enabled), default privileges, and a **disposable rehearsal branch** in `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, default branch `main`, **PostgreSQL 18.7**).
2. From `alpha-home-01`, verify outbound DNS resolution, TLS verification (`sslmode=verify-full` with system CA bundle), `pgcrypto` availability, `0001`–`0004` + `memory_chunks` generated `tsvector` + GIN index compatibility on **PostgreSQL 18**, `asyncpg` DSN compatibility, and baseline round-trip query latency.
3. On the operator laptop only, provision `alpha-home-01-wikime-neon-app-password` and `alpha-home-01-wikime-neon-migrate-password` in `alpha-vault-01` (and `alpha-home-01-wikime-neon-backup-password` for DataOps). **Kept `infra/config/oci-secrets.json` active-only on `local` until Phase 3 cutover.**

### 2.3 Independent Local Backup & Logical Replication Setup
1. Take an independent compressed custom-format backup from `wikime-postgres` (**PostgreSQL 16.16**) before altering WAL settings and verify its restore/table-of-contents integrity (note: restoring to or exporting from Neon **PostgreSQL 18** requires **matching PG 18 `pg_dump`/`pg_restore` client tools**, since PG 16 client binaries cannot connect to a PG 18 server):
   ```bash
   podman exec wikime-postgres pg_dump -U wikime -d wikime -Fc > /opt/wikime/backups/pre-neon-cutover.dump
   pg_restore --list /opt/wikime/backups/pre-neon-cutover.dump >/dev/null
   ```
2. Configure `wikime-postgres` for logical replication with a strict WAL retention cap so a stalled replication slot can never exhaust host disk on `alpha-home-01`:
   - `wal_level = logical`
   - `max_wal_senders >= 4`
   - `max_replication_slots >= 4`
   - `max_slot_wal_keep_size` capped safely within host free disk (e.g., `512MB`–`1024MB`)
3. Restart `wikime-postgres.service` in a controlled window (`wikime_postgres_restart_requested=true`, then immediately back to `false`) and confirm `SHOW wal_level;` returns `logical`.

---

## 3. PostgreSQL 16.16 → PostgreSQL 18 Migration & Rehearsal (`pgcopydb --follow`)

### 3.1 Security, Tooling & Version-Bridge Rules
- **Major-Version Upgrade Path (`PostgreSQL 16.16` → `PostgreSQL 18`):** Local `wikime-postgres` runs **PostgreSQL 16.16**, whereas Neon `alpha-home-01-wikime-postgres` (`flat-brook-78326106`) runs **PostgreSQL 18**. All migration and backup tooling must bridge major versions safely:
  - **Pinned ARM64 `pgcopydb` Supporting PG 18:** Run a pinned ARM64 `pgcopydb` container image whose bundled PostgreSQL client libraries (`pg_dump`, `pg_restore`, `libpq`) explicitly support **PostgreSQL 18** target servers (while reading logical replication from PG 16.16 `wikime-postgres`).
  - **Matching PG 18 Client Tools (`pg_dump` / `pg_restore`):** Both maintenance-window fallback exports/restores and Phase 4 DataOps Neon backups/restores must use **matching PostgreSQL 18 `pg_dump` / `pg_restore` client tools** (`pg_dump` 18 can dump from both PG 16.16 and PG 18; PG 16 client tools cannot talk to PG 18).
- **Outbound-only from `wikime-net`:** Run the pinned ARM64 `pgcopydb` container attached to `wikime-net` so it reaches `wikime-postgres:5432` internally and connects **outbound over TLS** (`sslmode=verify-full`) to Neon `alpha-home-01-wikime-postgres`. Never publish PostgreSQL ports on `0.0.0.0` or open inbound DB firewall rules on `alpha-home-01`.
- **RAM-backed `PGPASSFILE`:** Store source/target credentials only in a `0600` `pgpass` file inside `$XDG_RUNTIME_DIR` or `/dev/shm` (`PGPASSFILE`), never in CLI flags, `podman inspect` environment variables, logs, or `/opt/wikime` disk files. Remove the RAM `pgpass` file immediately on exit.

### 3.2 Phase 2 Rehearsal Results (`pgcopydb --follow` Outcome & Measured PG 18 `pg_dump` / `pg_restore` Cutover)
During Phase 2 rehearsal on `alpha-home-01` against disposable Neon **PostgreSQL 18.7** branch `rehearsal-migration` (`alpha-home-01-wikime-postgres` / `flat-brook-78326106`, branched from `main`):
- [x] Verified pinned ARM64 `ghcr.io/dimitri/pgcopydb:latest` (`0.18.27`, compatible with PG 14–18) and `docker.io/library/postgres:18-alpine` (`pg_dump` / `pg_restore` `18.7`).
- [x] Tested `pgcopydb clone --follow` (PG 16.16 -> PG 18) with RAM-backed `PGPASSFILE` (`:ro,Z` SELinux mount) and `sslmode=verify-full&sslrootcert=system`. **`pgcopydb` created publication/slot `pgcopydb` on source and failed on Neon with `ERROR: permission denied for function pg_replication_origin_oid`** because Neon roles (`neon_superuser`) have `rolsuper = f`. Per Step 2.5, follow mode was stopped without exposing local PostgreSQL publicly, and the temporary source slot/publication/`wikime_repl` role were removed (`0` replication slots remaining).
- [x] Rehearsed and timed the **write-paused `pg_dump` / `pg_restore` (`postgres:18-alpine`)** cutover against `alpha-home-01-wikime-postgres` (`rehearsal-migration`):
  - `pg_dump -Fc --no-owner --no-acl`: **`0.32s`** (`84,798` bytes).
  - `pg_restore --no-owner --no-acl --exit-on-error` (filtering `EXTENSION - pgcrypto` via `--use-list` since `pgcrypto 1.4` is pre-created in Neon `wikime`, using `PGSSLMODE=verify-full` + `PGSSLROOTCERT=system`): **`16.11s`** (**`16.43s`** total dump+restore).
  - Verified `wikime-db-migrate` (`app_role=wikime_app`, `0` newly applied, `0001`–`0004` checksums verified, `wikime_app` default privileges applied), parity (`23` tables, `76` indexes, `292` PG 18 constraints vs `111` PG 16 non-`NOT NULL` constraints, `users=3`, `workspaces=3`), and `asyncpg` TLS (`sslmode=verify-full`) least-privilege checks (`ddl_blocked=True`, `bak_dml_blocked=True`), then deleted `rehearsal-migration`.

### 3.3 Approved Maintenance-Window Cutover (`pg_dump` / `pg_restore`, PG 18 Client Tools)
Because Neon denies `pg_replication_origin_oid`, Phase 3 uses the rehearsed write-paused `pg_dump` / `pg_restore` cutover (~15–30s write freeze window):
1. Freeze application writes (`wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, and `wikime-ai` stopped).
2. Run a consistent `pg_dump -Fc --no-owner --no-acl --no-comments` from `wikime-postgres` (PG 16.16) into `/opt/wikime/backups/` (or `pg_dump` 18 over `wikime-net`).
3. Filter `EXTENSION - pgcrypto` from `pg_restore --list`, run **PG 18 `pg_restore --no-owner --no-acl --exit-on-error --use-list=... -d wikime`** against Neon direct endpoint (`PGSSLMODE=verify-full`, `PGSSLROOTCERT=system`, RAM-backed `PGPASSFILE` mounted `:ro,Z`) as `wikime_migrate`, and grant `SELECT` on all restored tables/sequences to `wikime_backup`.
4. Run `wikime-db-migrate migrate` (verifies `0001`–`0004` checksums and ensures `wikime_app` + `ALTER DEFAULT PRIVILEGES` grants) and verify all 23 table row counts, `76` indexes, `292` constraints, and sequence values before switching `POSTGRES_PROVIDER=neon`.

---

## 4. Phase 3 Production Cutover Procedure

> **Approval Gate:** Execute Phase 3 **only** after explicit operator cutover window approval, verified laptop-provisioned Neon secrets in `alpha-vault-01`, verified Phase 2 rehearsal parity, and a fresh pre-cutover `pg_dump`.

### Step 1: Pre-Cutover Checks
1. Confirm `alpha-home-01-wikime-neon-app-password` and `alpha-home-01-wikime-neon-migrate-password` exist and pass validation in `alpha-vault-01` (along with any active `V1_032` AI/Qdrant secrets if `AI_ENABLED`/`QDRANT_ENABLED` are active).
2. Confirm clean target `wikime` database on Neon `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, branch `main`, **PostgreSQL 18.7**, `pgcrypto 1.4` installed, `wikime_owner` / `wikime_migrate` / `wikime_app` / `wikime_backup` roles and default privileges configured).
3. Take a fresh `pg_dump -Fc` of `wikime-postgres` (PG 16.16) and verify with `pg_restore --list`.
4. Disable auto-deploy polling during the cutover window (`systemctl --user stop wikime-auto-deploy.timer` or Ansible `-e wikime_auto_deploy_enabled=false`).

### Step 2: Short Write Freeze & Deterministic Export/Restore (~15–30s)
1. Stop `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, and `wikime-ai` on `alpha-home-01` to freeze all application writes.
2. Verify zero active non-replication writers in `wikime-postgres` (`SELECT pid, usename, application_name, state FROM pg_stat_activity WHERE datname = 'wikime';`).
3. Take the final write-frozen `pg_dump -Fc --no-owner --no-acl --no-comments`, filter `EXTENSION - pgcrypto`, and restore into Neon `wikime` using PG 18 `pg_restore` as `wikime_migrate` (`PGSSLMODE=verify-full`, `PGSSLROOTCERT=system`).

### Step 3: Parity Gate
1. Grant `SELECT` on all tables/sequences to `wikime_backup`, run `wikime-db-migrate migrate` (`app_role=wikime_app`) to verify `0001`–`0004` checksums and runtime privileges.
2. Verify exact parity on Neon `wikime`:
   - Identical row counts for all 23 tables in `public`.
   - Identical `schema_migrations` versions and SHA-256 checksums (`0001`–`0004`), `76` indexes, `292` constraints, and `audit_logs_sequence_num_seq` `last_value`.
   - Ownership and grants verified for `wikime_migrate`, `wikime_app`, and `wikime_backup`.

### Step 4: Provider Switch & Live Verification (`Executed 2026-12-11T12:29:03Z`)
1. Updated [`infra/ansible/group_vars/all/main.yml`](../../infra/ansible/group_vars/all/main.yml) and [`infra/config/oci-secrets.json`](../../infra/config/oci-secrets.json) for `neon` (`wikime_postgres_provider: "neon"`, `wikime_postgres_host: "ep-square-dust-bilvm8pa.c-5.ap-southeast-1.aws.neon.tech"`, `wikime_postgres_sslmode: "verify-full"`, `wikime_postgres_user: "wikime_app"`, `wikime_postgres_migrate_user: "wikime_migrate"`, `wikime_ai_enabled: "false"`, `wikime_qdrant_enabled: "false"` pending `V1_032` secrets).
2. Bootstrapped host config via Ansible, verified `fetch-oci-secrets.py --check-only` (`6` mandatory secrets), and ran controlled `pull-deploy.sh` -> `deploy.sh`:
   - `wikime-db-migrate` connected as `wikime_migrate` (`sslmode=verify-full`), verified `0001`–`0004` checksums, granted `wikime_app` runtime permissions, and preserved `admin@wikime.dev`.
   - Write freeze dump (`0.35s`, `84,798` bytes) + PG 18 `pg_restore` (`13.65s`) passed 100% parity (`23` tables, `76` indexes, `111` non-`NOT NULL` constraints, `seq=1:false`).
   - All live probes passed (`127.0.0.1:8100/healthz`, `127.0.0.1:8080/healthz`, `https://wikime.dev/`, `/login`, `/api/v1/auth/capabilities`, `wikime-outbox-worker`, `wikime-knowledge-worker`).
   - Stopped and disabled `wikime-postgres.service` while preserving `wikime_postgres_data` and `/opt/wikime/backups/cutover-frozen-20261211.dump` through **2026-12-25**; re-enabled `wikime-auto-deploy.timer`.
   - **Follow-up noted during live monitoring:** 2 pre-existing `2026-12-09` `email_outbox` rows (`delivery_status='accepted'`) receive `401 Unauthorized` on Resend `GET /emails/{id}`, preventing `wikime-outbox-worker` idle backoff (`reconciled_checked=2` every 5s). Resolve or update those rows / Resend key read scope so Neon Free compute auto-suspends cleanly.

---

## 5. Irreversible Post-Write Rollback Boundary & 14-Day Local Hold

### Pre-Write Rollback (Safe)
If verification fails **before** Neon `wikime` receives any new production writes (e.g., `migrate` checksum mismatch, TLS error, or candidate probe failure while traffic is still frozen):
1. Revert `wikime_postgres_provider` to `"local"` (and `oci-secrets.json` to `alpha-home-01-wikime-postgres-password`).
2. Re-apply Ansible / restart `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, and `wikime-ai` against `wikime-postgres`.

### Irreversible Post-Write Boundary
**Once Neon `wikime` accepts live production writes** (new logins, refresh token rotations, signups, OAuth exchanges, knowledge jobs/drafts, or outbox deliveries), **do not roll back directly to the frozen `wikime-postgres` volume**. Doing so would silently discard post-cutover writes and split user session families.
- `deploy.sh` explicitly guards against silent provider rollback across cutover (`POSTGRES_PROVIDER` drift check).
- If an emergency retreat from Neon were ever required after live writes, it must follow a new maintenance window: freeze writes on Neon, `pg_dump` the authoritative Neon state, restore into a clean local PostgreSQL database, verify parity, and only then switch `POSTGRES_PROVIDER=local`.

### 14-Day `wikime_postgres_data` Hold
1. After cutover succeeds, stop and disable `wikime-postgres.service` so no local process accidentally reads or writes stale data (`systemctl --user stop wikime-postgres.service`).
2. Keep the `wikime_postgres_data` Podman volume and the pre-cutover `pg_dump` artifact **untouched for at least 14 days**.
3. Remove `wikime_postgres_data` only after 14 days of stable Neon operation AND verified Phase 4 DataOps + Pulse protection.

---

## 6. Phase 4 Handoff: DataOps + Pulse Recovery Gate

Cutover is not operationally complete until independent cloud recovery is proven:
1. Register WikiMe Neon (`alpha-home-01-wikime-postgres` / `flat-brook-78326106` / `wikime`, **PostgreSQL 18**, direct TLS `sslmode=verify-full`) in DataOps using the read-only `wikime_backup` role (`alpha-home-01-wikime-neon-backup-password` in `alpha-vault-01`) and **matching PG 18 `pg_dump`/`pg_restore` client tools**.
2. Run 24-hour client-side encrypted logical exports pushed to OCI Object Storage bucket `alpha-database-backups` (keeping 5 verified generations via paginated delete-marker pruning + 30-day OCI Object Lifecycle expiration on non-current versions; failed runs never delete prior generations). The tracked runner `infra/scripts/neon-backup-dataops.py` and Ansible templates `wikime-neon-backup.{service,timer}.j2` enforce verified `tmpfs` storage for ephemeral `pgpass`, stream `pg_dump` directly into public-key-only `gpg --encrypt` (zero plaintext dump on disk), and download back + SHA-256 hash uploaded bytes before pruning.
3. Pass remote SHA-256 hash verification and an **isolated clean PG 18 Neon branch restore drill** using the independently held recovery key and matching PG 18 `pg_restore` before Pulse marks WikiMe PostgreSQL `protected`.
4. Maintain strict **DataOps + Pulse read-only boundary**: Pulse consumes only DataOps's local read-only status contract and never holds DB passwords, Vault access, encryption keys, or backup/restore execution authority.
