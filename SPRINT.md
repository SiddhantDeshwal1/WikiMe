# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_033 - Cloud Database Migration (Neon PostgreSQL) & Store Governance
- **Started:** 2026-12-11 10:57:00

## Sprint Checklist (`V1_033`)

- [x] Phase 0: Register task, align `/home/opc/services/dataops/PLAN.md`, establish live DB/host inventory, and verify Neon `alpha-postgres-01` capacity
- [x] Phase 1: Make deployment, OCI Vault fetcher (`POSTGRES_PROVIDER=local|neon`), Ansible, `wikime-db-migrate`, `wikime_db`, `wikime-backend`, and `wikime-ai` independent of local PostgreSQL (without switching prod yet)
- [ ] Phase 2: Provision `wikime` DB/roles/rehearsal branch in `alpha-postgres-01`, rehearse outbound-only `pgcopydb --follow`, and verify fallback
- [ ] Phase 3: Execute approved production PostgreSQL cutover to Neon with write freeze, zero-lag verification, and 14-day local volume hold
- [ ] Phase 4: Establish independent DataOps encrypted backup & isolated restore verification for WikiMe Neon
- [ ] Phase 5: Sync architecture/roadmap docs (disposable local Redis, Qdrant Cloud gating, Atlas integration contract) and verify all gates
