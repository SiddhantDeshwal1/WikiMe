# Plan: V1_021 - Root Agent Architecture, Docs Hierarchy, Skills & OCI Vault Standards

## Phase 1: Governance & Task Setup
- [x] Check current timestamp (`2026-12-09 19:43:00`) and register `V1_021` in `docs/PROGRESS.md`
- [x] Load `V1_021` into `SPRINT.md`
- [x] Create `plan_v1_021_agent_auth_vault_architecture.md`

## Phase 2: Parallel Implementation (7 Subagents)
- [x] Subagent 1 (`docs/architecture/{overview,network,servers}.md`)
- [x] Subagent 2 (`docs/authentication/{README,ssh}.md`)
- [x] Subagent 3 (`docs/authentication/vault.md`)
- [x] Subagent 4 (`docs/authentication/runbooks/{add-secret,remove-secret,rotate-secret,manage-access}.md`)
- [x] Subagent 5 (`docs/database/README.md`, `docs/deployment/README.md`, `infra/README.md` links)
- [x] Subagent 6 (`AGENTS.md`, `GEMINI.md` identical, `RULES.md`, delete `OPENCODE.md` & duplicate `skills/`, `.agents/skills/*`)
- [x] Subagent 7 (`infra/config/oci-secrets.json` active-only cleanup, `scripts/authentication/*`, `.github/workflows/ci-deploy.yml`)

## Phase 3: Verification & Integration
- [x] Verify exact parity (`diff -u AGENTS.md GEMINI.md`) and removal of `OPENCODE.md` & duplicate `skills/`
- [x] Run `scripts/authentication/validate-oci-secrets-map.py` and `scripts/authentication/test_oci_naming.py`
- [x] Run `infra/scripts/test_fetch_oci_secrets.py`, `test_pull_deploy.sh`, `test_deploy_oci_vault.sh`, and syntax/link checks
- [x] Verify all markdown links across new docs resolve and zero secrets are exposed

## Phase 4: Git Commits, Push & CI Verification
- [x] Complete `V1_021` sprint (`SPRINT.md` `Finished:` timestamp + `docs/PROGRESS.md` checkboxes)
- [x] Stage & commit logically (`GENAI=YES ...: [V1_021] ...`) per `git-commit` skill
- [x] Generate `GIT.md` -> archive `GIT_V1_021.md` and `plan_v1_021_agent_auth_vault_architecture.md` to `docs/history/`
- [x] Push to `origin main` and monitor GitHub Actions workflows until every job completes green
