# V1_017 Execution Plan — OCI Vault Instance Principal Deployment-Time Secret Injection

## Architecture & Constraints
- **Vault:** `alpha-vault-01` (`ocid1.vault.oc1.ap-mumbai-1.fbvrk5lqaaetg.abrg6ljrsh7qr56gcdt3fbe5fuov4cwh62r5k3eaxrqdvlh66sb7lsuml5da`) in `ap-mumbai-1`
- **Auth:** OCI Instance Principal via pre-installed `python39-oci-sdk` (`InstancePrincipalsSecurityTokenSigner`); no OCI CLI install, no permanent API keys, no OCI SDK in app images.
- **Safety Invariants:**
  - Validate & fetch all mandatory/enabled secrets in Step 2 preflight **before** pulling/migrating/stopping any running containers.
  - Never print, echo, or log actual secret values.
  - Write scoped container env files (`backend.env`, `worker.env`, `migrate.env`, `web.env`) exclusively in RAM-backed `tmpfs` (`$XDG_RUNTIME_DIR` fallback `/dev/shm`) with mode `0600` and remove on exit.
  - Preserve `OCI_VAULT_ENABLED=false` rollback to `prod.env`; do **not** perform production cutover until all required secrets are uploaded to OCI Vault and verified.

---

## Phase 0: Governance & Sprint Tracking
- [x] Register `V1_017` in `docs/PROGRESS.md`
- [x] Update `SPRINT.md` with task metadata and checkpoints
- [x] Author `plan_v1_017_oci_vault_secrets.md`

## Phase 1: Mapping Config & Host Secret Fetcher (`infra/config/`, `infra/scripts/`)
- [x] Create non-sensitive `infra/config/oci-secrets.json` mapping env vars (`POSTGRES_PASSWORD`, `JWT_SECRET`, `OWNER_PASSWORD_HASH`, `RESEND_API_KEY`, `GOOGLE_CLIENT_SECRET`, `GITHUB_CLIENT_SECRET`) to OCI secret names, requiredness conditions, derived `POSTGRES_URL`, and per-container targets (`backend`, `worker`, `migrate`, `web`, `postgres`)
- [x] Create Python 3.9-compatible `infra/scripts/fetch-oci-secrets.py` using `oci.auth.signers.InstancePrincipalsSecurityTokenSigner` and `oci.secrets.SecretsClient.get_secret_bundle_by_name` with `(5, 10)`s timeouts, bounded exponential-backoff retries, strict Base64 decoding, newline/empty checks, `--check-only` verification mode, and `--write-dir` scoped `0600` env file generation

## Phase 2: Deployment Script Integration (`infra/scripts/deploy.sh`)
- [x] Update `infra/scripts/deploy.sh` to support `OCI_VAULT_ENV_FILE` (`/opt/wikime/env/oci-vault.env`), call `fetch-oci-secrets.py` in Step 2 preflight into `$XDG_RUNTIME_DIR` `tmpfs` directory, use per-container scoped env files (`migrate.env`, `backend.env`, `worker.env`, `web.env`) across migration/seed/candidate/active/rollback steps, preserve `OPENBAO_ENABLED` / `prod.env` fallback when `OCI_VAULT_ENABLED!=true`, and guarantee `0600` cleanup on `EXIT`

## Phase 3: Ansible Playbook, Templates & Docs (`infra/ansible/`, `infra/README.md`)
- [x] Add `templates/oci-vault.env.j2` and update `group_vars/all/main.yml`, `templates/prod.env.j2` (omit secrets when `wikime_oci_vault_enabled | bool`), `templates/wikime-postgres.container.j2`, and `playbooks/bootstrap.yml` (keep `wikime_oci_vault_enabled: "false"` until cutover)
- [x] Update `infra/README.md` with OCI Vault Instance Principal setup, secret mapping, rotation, verification, and rollback documentation

## Phase 4: Automated Testing & Host Pre-Cutover Verification
- [x] Add `infra/scripts/test_fetch_oci_secrets.py` (unit tests with mocked `oci` SDK covering Base64 decoding, retries/timeouts, missing mandatory secrets, conditional flags, `POSTGRES_URL` URL-encoding, scoped target isolation, and zero secret output)
- [x] Add `infra/scripts/test_deploy_oci_vault.sh` (end-to-end mocked `podman` + mocked `fetch-oci-secrets` test for `deploy.sh` verifying failure before stopping containers, scoped env files, and cleanup)
- [x] Run `test_fetch_oci_secrets.py`, `test_pull_deploy.sh`, `test_deploy_oci_vault.sh`, and `ansible-playbook --syntax-check`, plus read-only `fetch-oci-secrets.py --check-only` check on host (expecting current missing secrets to be reported cleanly without cutting over)

## Phase 5: Version Reconciliation and Safe Password Rotation
- [x] Correct the four confirmed `alpha-home-01-wikime-*` secret names and pin OCI version numbers in a non-secret release record.
- [x] Reconcile secret versions and image digests on each host poll; deploy on a secret-only change and reject mixed image revisions.
- [x] Preserve previous scoped env files in RAM and rotate the PostgreSQL role through protected stdin, restoring the old password and containers on failure.
- [x] Require a protected `LEGACY_ENV_FILE` for the first cutover when an existing app is running and no previous OCI version record exists.

## Phase 6: Cutover Controls and CI
- [x] Add an Ansible auto-deploy timer switch, explicit PostgreSQL restart control, and PostgreSQL-only Quadlet secret fetch.
- [x] Add a required infrastructure CI job and source-revision labels to published images.
- [x] Verify seven fetcher unit tests, five puller integration scenarios, four deploy integration scenarios, shell syntax, JSON parsing, Ansible syntax, and `git diff --check` locally.
- [ ] Run the host `--check-only` against the corrected mapping, verify a database backup, and perform the production cutover with the legacy RAM snapshot; this is a separate operational step.
