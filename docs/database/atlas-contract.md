# MongoDB Atlas Integration Contract (Deferred)

> **Status:** **Deferred / Inactive.** WikiMe does **not** currently use MongoDB or MongoDB Atlas in production or local runtime. **No** MongoDB credentials, Vault secret entries, or `infra/config/oci-secrets.json` mappings may be provisioned until an owning WikiMe feature is formally approved and started.

This document defines the mandatory architectural, security, and DataOps recovery contract that any future WikiMe feature must satisfy before provisioning MongoDB Atlas.

---

## 1. Activation Gate & Vault Rules

1. **No Premature Credentials:** Do **not** create `alpha-home-01-wikime-mongodb-password` in `alpha-vault-01` or map `MONGODB_PASSWORD` in `infra/config/oci-secrets.json` while no active WikiMe service consumes MongoDB.
2. **Strict Naming Standard:** When activated, credentials must follow the OCI Vault naming convention (`alpha-home-01-wikime-mongodb-password`), provisioned strictly from the operator's laptop via `oci-secret-add` and injected into RAM-backed runtime env files via `fetch-oci-secrets.py`.
3. **Separate Roles / Users:** Provision distinct least-privilege MongoDB database users:
   - Application runtime user (scoped read/write on the specific WikiMe database only—never Atlas Project Owner or `atlasAdmin`).
   - DataOps backup user (`read` / `backup` privileges scoped to the WikiMe database for `mongodump`).

---

## 2. Mandatory Pre-Implementation Design Contract

Before writing application code or provisioning a cluster, the owning feature specification must document all six items below:

| Contract Area | Required Specification |
| --- | --- |
| **1. Document Ownership** | Explicit boundary separating **Neon PostgreSQL** (canonical auth, tenancy, RBAC, transactional outbox, audit logs, relational metadata) from **MongoDB Atlas** (e.g., flexible semi-structured payloads or canonical encrypted reversible PII token mappings if placed in Atlas rather than Neon). Never duplicate authoritative ownership across both engines. |
| **2. Collections & Validation** | Named collections, explicit `$jsonSchema` validator rules, and a `schema_version` field on every document. |
| **3. Indexes** | Compound and TTL indexes defined upfront (always leading with tenant boundary fields such as `org_id`, `workspace_id`, `user_id`), avoiding unindexed collection scans. |
| **4. Retention & Deletion** | Explicit TTL policies, hard-delete semantics aligned with `Flow C` user memory deletion, and orphan cleanup guarantees. |
| **5. Tenant Isolation** | Mandatory tenant keys (`org_id`, `workspace_id`, `user_id`) enforced at the repository layer (`wikime-db`) on every query and mutation. |
| **6. GridFS Decision** | Explicit decision on whether GridFS (`fs.files` / `fs.chunks`) is permitted or forbidden. Large binary media is excluded by WikiMe's zero-video-download policy; if GridFS is ever needed, document chunk sizes, consistency checks, and `mongodump` coverage. |

---

## 3. Network, TLS & Cluster Security Requirements

- **TLS Enforced:** All application and DataOps connections must use TLS (`mongodb+srv://` or `tls=true` with verified CA certificates). Never allow plaintext or `tlsAllowInvalidCertificates=true`.
- **Host IP Allowlist:** Restrict Atlas Network Access IP allowlist strictly to `alpha-home-01` outbound public IP(s) (never `0.0.0.0/0` in production).
- **Least-Privilege DB User:** Dedicated database user scoped solely to WikiMe's target database and collections; credentials assembled at runtime in RAM-backed env files, never committed to git or `/opt/wikime/env/prod.env`.

---

## 4. Mandatory DataOps Recovery Gate (Before Production Content)

Because MongoDB Atlas Free (`M0`) tiers do **not** include managed cloud snapshots or point-in-time recovery:

1. **DataOps Onboarding First:** Register the WikiMe Atlas database in DataOps (`alpha-home-01` independent backup worker) **before** storing any live production content.
2. **Encrypted Daily Logical Exports:** Schedule 24-hour `mongodump` exports (preserving collections, indexes, `$jsonSchema` metadata, and any GridFS buckets), client-side encrypted and uploaded to OCI Object Storage `alpha-database-backups` with 5 retained generations.
3. **Mandatory Isolated Restore Drill:** Complete a full remote SHA-256 hash verification and an isolated clean-target `mongorestore` drill (verifying documents, indexes, GridFS chunks if applicable, and representative application queries) using the independently held recovery key before Pulse marks the Atlas target `protected`.
4. **Pulse Read-Only Boundary:** Pulse reports Atlas backup/restore health exclusively via DataOps's local read-only status contract—never holding Atlas credentials, Vault access, encryption keys, or restore authority.
