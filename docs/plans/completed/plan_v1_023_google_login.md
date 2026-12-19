# Plan: V1_023 — Enable Google OIDC Login in Production

## Phase 0: Governance & Isolation
- [x] Register `V1_023: Enable Google OIDC Login in Production` in `docs/PROGRESS.md`
- [x] Add `V1_023` alongside active `V1_022` in `SPRINT.md` without modifying `services/wikime-web/`
- [x] Create `plan_v1_023_google_login.md` at repository root

## Phase 1: Infra & OCI Vault Mapping
- [x] Update `infra/config/oci-secrets.json` to map active `GOOGLE_CLIENT_SECRET` -> `alpha-home-01-wikime-google-client-secret` (`required: "when:GOOGLE_OAUTH_ENABLED=true"`, `targets: ["backend"]`) and include `GOOGLE_CLIENT_SECRET` in `secret_keys`
- [x] Update `infra/ansible/group_vars/all/main.yml` setting `wikime_google_oauth_enabled: "true"` and `wikime_google_client_id: "72613350826-huvvbkm7ihapoa32lkeh4k1e71g40drb.apps.googleusercontent.com"`
- [x] Exclude OAuth env flags (`GOOGLE_*` / `GITHUB_*`) from `worker.env` in `infra/scripts/fetch-oci-secrets.py` so `wikime-outbox-worker` passes `validate_runtime_settings` without receiving `GOOGLE_CLIENT_SECRET`

## Phase 2: Tests & Backend Readiness
- [x] Add `GOOGLE_OAUTH_ENABLED=true` test coverage in `infra/scripts/test_fetch_oci_secrets.py` (verifying `backend.env`-only injection, `worker.env` OAuth exclusion, and fail-closed `404`)
- [x] Expand `scripts/authentication/test_oci_naming.py` to test active `GOOGLE_CLIENT_SECRET` flag consistency
- [x] Verify backend OIDC runtime validation rules (`config.py`, `worker.py`), Ansible assertions (`bootstrap.yml`), and Ansible syntax check

## Phase 3: Documentation Sync
- [x] Update `docs/authentication/vault.md` to promote `alpha-home-01-wikime-google-client-secret` to active runtime keys
- [x] Update `infra/README.md` runtime secret injection summary for active Google OAuth

## Phase 4: Local Gate Verification
- [x] Run `validate-oci-secrets-map.py`, `test_oci_naming.py`, `test_fetch_oci_secrets.py`, `test_deploy_oci_vault.sh`, `test_pull_deploy.sh`, `py_compile`, and Ansible `--syntax-check`

## Phase 5: Commit, Push & Watch CI
- [x] Record completion in `SPRINT.md` and `docs/PROGRESS.md`, generate `GIT.md` -> archive to `docs/history/`
- [x] Commit selectively (never staging `V1_022` `services/wikime-web/` files), push to `origin main`, and watch GitHub Actions workflows to completion
