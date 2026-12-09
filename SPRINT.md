# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_017 - OCI Vault Instance Principal Deployment-Time Secret Injection
- **Started:** 2026-12-06 18:39:30
- **Finished:** 2026-12-09 15:32:52

## Checkpoints
- [x] Register `V1_017` in `docs/PROGRESS.md`, update `SPRINT.md`, and author `plan_v1_017_oci_vault_secrets.md`
- [x] Phase 1: Create `infra/config/oci-secrets.json` and `infra/scripts/fetch-oci-secrets.py` (Python 3.9 + `oci` SDK Instance Principal, retries/timeouts, strict Base64 decode, scoped env generation, `--check-only` mode)
- [x] Phase 2: Integrate OCI Vault fetch into `infra/scripts/deploy.sh` (ephemeral `$XDG_RUNTIME_DIR` scoped env files, pre-stop validation, safe cleanup, `prod.env` rollback continuity)
- [x] Phase 3: Update Ansible (`group_vars/all/main.yml`, `bootstrap.yml`, `templates/prod.env.j2`, `templates/oci-vault.env.j2`, `templates/wikime-postgres.container.j2`) and `infra/README.md`
- [x] Phase 4: Add automated tests (`infra/scripts/test_fetch_oci_secrets.py`, `infra/scripts/test_deploy_oci_vault.sh`), run all infra tests, Ansible syntax checks, and read-only host OCI Vault readiness verification (no production cutover)
- [x] Phase 5: Reconcile pinned OCI versions on the server, rotate PostgreSQL credentials with rollback, and cover secret-only deployments in tests
- [x] Phase 6: Gate image publication on infra checks, reject mixed image revisions, and add timer control for cutover
