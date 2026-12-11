# Neon PostgreSQL Migration Runbook (`alpha-postgres-01`)

This runbook governs the migration of WikiMe's canonical PostgreSQL database from the local `wikime-postgres` Podman Quadlet (**PostgreSQL 16.16**) on `alpha-home-01` to **Neon PostgreSQL 18** (`alpha-postgres-01`, project ID `divine-mud-82226556`, `V1_033`).

> **Live vs. Target Status:** `wikime-postgres` (`wikime-postgres.service`, volume `wikime_postgres_data`) **remains the live production database until Phase 3 cutover completes**. Do not switch `wikime_postgres_provider` to `"neon"` in production without explicit cutover window approval, verified backups, and completed Phase 2 rehearsal evidence.

---

## 1. Target Cloud Architecture & Roles

| Attribute | Target Specification |
| --- | --- |
| **Provider / Project** | Neon PostgreSQL (`alpha-postgres-01`, project ID `divine-mud-82226556`) |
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
3. Verify Neon `alpha-postgres-01` (`divine-mud-82226556`, **PostgreSQL 18**) storage, compute (100 CU-hours/month shared quota accounting for `wikime-outbox-worker` and `wikime-knowledge-worker` using `min_size=0`, `max_inactive_connection_lifetime=60s`, and adaptive idle polling backoff up to `360s` max on Neon so idle compute auto-suspends cleanly), and monthly egress budget (including daily DataOps PG 18 `pg_dump` exports).

### 2.2 Neon Provisioning & Network Verification
1. Provision database `wikime`, extension `pgcrypto`, roles (`wikime_migrate`, `wikime_app`, `wikime_backup`), default privileges, and a **disposable rehearsal branch** in `alpha-postgres-01` (`divine-mud-82226556`, **PostgreSQL 18**).
2. From `alpha-home-01`, verify outbound DNS resolution, TLS verification (`sslmode=verify-full` with system CA bundle), `pgcrypto` availability, `0001`–`0004` + `memory_chunks` generated `tsvector` + GIN index compatibility on **PostgreSQL 18**, `asyncpg` DSN compatibility, and baseline round-trip query latency.
3. On the operator laptop only, provision `alpha-home-01-wikime-neon-app-password` and `alpha-home-01-wikime-neon-migrate-password` in `alpha-vault-01` (and `alpha-home-01-wikime-neon-backup-password` for DataOps). **Keep `infra/config/oci-secrets.json` active-only on `local` until Phase 3 cutover.**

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
- **Major-Version Upgrade Path (`PostgreSQL 16.16` → `PostgreSQL 18`):** Local `wikime-postgres` runs **PostgreSQL 16.16**, whereas Neon `alpha-postgres-01` (`divine-mud-82226556`) runs **PostgreSQL 18**. All migration and backup tooling must bridge major versions safely:
  - **Pinned ARM64 `pgcopydb` Supporting PG 18:** Run a pinned ARM64 `pgcopydb` container image whose bundled PostgreSQL client libraries (`pg_dump`, `pg_restore`, `libpq`) explicitly support **PostgreSQL 18** target servers (while reading logical replication from PG 16.16 `wikime-postgres`).
  - **Matching PG 18 Client Tools (`pg_dump` / `pg_restore`):** Both maintenance-window fallback exports/restores and Phase 4 DataOps Neon backups/restores must use **matching PostgreSQL 18 `pg_dump` / `pg_restore` client tools** (`pg_dump` 18 can dump from both PG 16.16 and PG 18; PG 16 client tools cannot talk to PG 18).
- **Outbound-only from `wikime-net`:** Run the pinned ARM64 `pgcopydb` container attached to `wikime-net` so it reaches `wikime-postgres:5432` internally and connects **outbound over TLS** (`sslmode=verify-full`) to Neon `alpha-postgres-01`. Never publish PostgreSQL ports on `0.0.0.0` or open inbound DB firewall rules on `alpha-home-01`.
- **RAM-backed `PGPASSFILE`:** Store source/target credentials only in a `0600` `pgpass` file inside `$XDG_RUNTIME_DIR` or `/dev/shm` (`PGPASSFILE`), never in CLI flags, `podman inspect` environment variables, logs, or `/opt/wikime` disk files. Remove the RAM `pgpass` file immediately on exit.

### 3.2 Phase 2 Rehearsal Checklist (Against Disposable PG 18 Neon Branch)
Run the full rehearsal against the disposable Neon **PostgreSQL 18** rehearsal branch before scheduling cutover:
- [ ] Verify the pinned ARM64 `pgcopydb` container version and confirm its bundled `pg_dump`/`pg_restore`/`psql` client tools support **PostgreSQL 18**.
- [ ] Start `pgcopydb clone --follow` (PG 16.16 → PG 18) with RAM-backed `PGPASSFILE` and direct `sslmode=verify-full` target URI.
- [ ] Verify initial snapshot copy and schema migration compatibility (`0001`–`0004`) on **PostgreSQL 18**, explicitly checking `pgcrypto` functions/defaults, `memory_chunks` generated weighted `tsvector` column (`tsv`), **GIN indexes** (`idx_memory_chunks_tsv` and related indexes), and `schema_migrations`.
- [ ] Insert/update synthetic test rows on a local test table or validate WAL streaming catch-up and pause/resume recovery (`--resume` / slot continuity).
- [ ] Verify full parity on the PG 18 rehearsal branch: row counts across all 23 tables (`organizations`, `workspaces`, `users`, `user_credentials`, `workspace_members`, `refresh_sessions`, `items`, `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks`, `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, `api_idempotency_keys`, `audit_logs`, `signup_challenges`, `oauth_identities`, `oauth_states`, `auth_exchange_codes`, `email_outbox`, `schema_migrations`), checksums, constraints, GIN/B-tree indexes, and sequence `last_value` parity.
- [ ] Rehearse and time the **matching PG 18 `pg_dump` / `pg_restore`** fallback path against the disposable PG 18 branch (confirming client-tool compatibility for both cutover fallback and DataOps).
- [ ] Record end-to-end `pgcopydb` rehearsal duration, fallback `pg_dump`/`pg_restore` duration, and WAL growth rate.
- [ ] Drop/reset the disposable rehearsal branch and confirm zero stray replication slots remain on `wikime-postgres` (`SELECT * FROM pg_replication_slots;`).

### 3.3 Maintenance-Window Fallback (Matching PG 18 `pg_dump` / `pg_restore`)
If `pgcopydb --follow` encounters logical replication incompatibilities, slot invalidation, or unexplained lag during the cutover window, abort replication and fall back to a deterministic cold cutover using **matching PostgreSQL 18 client tools**:
1. Freeze application writes (`wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, and `wikime-ai` stopped).
2. Using **PG 18 `pg_dump`**, run a consistent `pg_dump -Fc --no-owner --no-acl` from `wikime-postgres` (PG 16.16) into `/opt/wikime/backups/`.
3. Reset/create clean schema on Neon `wikime` (**PostgreSQL 18**) as `wikime_migrate`, run **PG 18 `pg_restore --no-owner --no-acl -d <neon_direct_uri>`**, and verify `ALTER DEFAULT PRIVILEGES` grants for `wikime_app` and `wikime_backup`.
4. Verify all table row counts, `schema_migrations` checksums (`0001`–`0004`), `pgcrypto`, `memory_chunks` generated `tsvector` + GIN indexes, and sequence values before switching `POSTGRES_PROVIDER=neon`.
5. Use the Phase 2 measured fallback `pg_dump` + `pg_restore` timing so the maintenance window duration is bounded in advance.

---

## 4. Phase 3 Production Cutover Procedure

> **Approval Gate:** Execute Phase 3 **only** after explicit operator cutover window approval, verified laptop-provisioned Neon secrets in `alpha-vault-01`, verified Phase 2 rehearsal parity, and a fresh pre-cutover `pg_dump`.

### Step 1: Pre-Cutover Checks
1. Confirm `alpha-home-01-wikime-neon-app-password` and `alpha-home-01-wikime-neon-migrate-password` exist and pass validation in `alpha-vault-01`.
2. Confirm clean target `wikime` database on Neon `alpha-postgres-01` (`divine-mud-82226556`, **PostgreSQL 18**, `pgcrypto` installed, `wikime_migrate` / `wikime_app` / `wikime_backup` roles and default privileges configured).
3. Take a fresh `pg_dump -Fc` of `wikime-postgres` (PG 16.16) and verify with `pg_restore --list`.
4. Disable auto-deploy polling during the cutover window (`systemctl --user stop wikime-auto-deploy.timer` or Ansible `-e wikime_auto_deploy_enabled=false`).

### Step 2: Initial Sync & Catch-Up
1. Start `pgcopydb clone --follow` from `wikime-postgres` (on `wikime-net`) to Neon `wikime` (`sslmode=verify-full`) using a RAM-backed `PGPASSFILE`.
2. Monitor catch-up until initial table copy completes and streaming replication reaches steady state near zero lag.

### Step 3: Short Write Freeze & Zero-Lag Parity Gate
1. Stop `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, and `wikime-ai` on `alpha-home-01` to freeze all application writes.
2. Verify zero active non-replication writers in `wikime-postgres` (`SELECT pid, usename, application_name, state FROM pg_stat_activity WHERE datname = 'wikime';`).
3. Wait for `pgcopydb --follow` to drain remaining WAL events to zero lag (`sent_lsn == write_lsn == flush_lsn == replay_lsn`), record the final replication end position/LSN, and cleanly stop `pgcopydb` (confirming replication slot cleanup).
4. Verify exact parity on Neon `wikime`:
   - Identical row counts for every table in `public`.
   - Identical `schema_migrations` versions and SHA-256 checksums (`0001`–`0004`).
   - Sequence `last_value` parity (`>=` max ID / source `last_value`).
   - Ownership and grants verified for `wikime_migrate`, `wikime_app`, and `wikime_backup`.

### Step 4: Provider Switch & Live Verification
1. Update `infra/ansible/group_vars/all/main.yml` and `infra/config/oci-secrets.json` for `neon`:
   - `wikime_postgres_provider: "neon"`
   - `wikime_postgres_host`: `<alpha-postgres-01 direct endpoint>`
   - `wikime_postgres_port: 5432`
   - `wikime_postgres_sslmode: "verify-full"`
   - `wikime_postgres_user: "wikime_app"`
   - `wikime_postgres_migrate_user: "wikime_migrate"`
   - `oci-secrets.json` mapped to `alpha-home-01-wikime-neon-app-password` (`backend`, `worker`, `knowledge_worker`, `ai`) and `alpha-home-01-wikime-neon-migrate-password` (`migrate`), removing the local `postgres` container target while preserving active `NVIDIA_API_KEY`, `AI_INTERNAL_TOKEN`, and `QDRANT_API_KEY` (`wikime-qdrant`) entries.
2. Run Ansible bootstrap (`wikime_auto_deploy_enabled=false` initially) to render updated `/opt/wikime/env/prod.env` and `/opt/wikime/config/oci-secrets.json`.
3. Run `scripts/authentication/check-host-secrets.sh` (`--check-only`) and verify Neon Vault secrets resolve cleanly.
4. Execute controlled `/opt/wikime/bin/deploy.sh` with pinned current digests:
   - `wikime-db-migrate` connects as `wikime_migrate` over `sslmode=verify-full`, verifies `schema_migrations` checksums (`0001`–`0004`), verifies Qdrant collection `wikime_memories_v1_2048` when enabled, and confirms idempotent `seed-owner` (without overwriting existing owner credentials).
   - `wikime-backend`, `wikime-outbox-worker`, `wikime-knowledge-worker`, and `wikime-ai` connect as `wikime_app` over `sslmode=verify-full`.
5. Run live probes:
   - `GET /healthz` (`"database": "ok"`)
   - `GET /api/v1/auth/capabilities`
   - Login / refresh / logout / Google OAuth readiness
   - Outbox worker lease & healthcheck (`podman healthcheck run wikime-outbox-worker`)
   - Knowledge worker & `wikime-ai` healthchecks when `KNOWLEDGE_RAG_ENABLED=true`
   - Confirm `wikime-outbox-worker` and `wikime-knowledge-worker` release idle connections (`min_size=0`, `max_inactive_connection_lifetime=60s`) and back off idle polling up to `360s` max on Neon so Neon Free compute auto-suspends cleanly during idle periods
6. Re-enable `wikime-auto-deploy.timer` (`wikime_auto_deploy_enabled=true`) and monitor day-1 metrics (error logs, `asyncpg` TLS latency, Neon auto-suspend behavior, CU-hours, and egress).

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
1. Register WikiMe Neon (`alpha-postgres-01` / `divine-mud-82226556` / `wikime`, **PostgreSQL 18**, direct TLS `sslmode=verify-full`) in DataOps using the read-only `wikime_backup` role (`alpha-home-01-wikime-neon-backup-password` in `alpha-vault-01`) and **matching PG 18 `pg_dump`/`pg_restore` client tools**.
2. Run 24-hour client-side encrypted logical exports pushed to OCI Object Storage bucket `alpha-database-backups` (keeping 5 verified generations; failed runs never delete prior generations).
3. Pass remote SHA-256 hash verification and an **isolated clean PG 18 Neon branch restore drill** using the independently held recovery key and matching PG 18 `pg_restore` before Pulse marks WikiMe PostgreSQL `protected`.
4. Maintain strict **DataOps + Pulse read-only boundary**: Pulse consumes only DataOps's local read-only status contract and never holds DB passwords, Vault access, encryption keys, or backup/restore execution authority.
