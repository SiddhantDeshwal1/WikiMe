# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_021 - Establish Root Agent Architecture, Docs Hierarchy, Skills, and OCI Vault Standards
- **Started:** 2026-12-09 19:43:00
- **Finished:** 2026-12-09 19:46:34

## Sprint Checklist

- [x] Phase 0: Register `V1_021` in `docs/PROGRESS.md`, initialize `SPRINT.md`, and create `plan_v1_021_agent_auth_vault_architecture.md`
- [x] Phase 1: Create root `AGENTS.md`, synchronize `GEMINI.md` identically, update `RULES.md`, remove `OPENCODE.md` and duplicate `skills/`, and create `.agents/skills/{manage-secrets,manage-database,deploy-service}/SKILL.md`
- [x] Phase 2: Create `docs/architecture/{overview,network,servers}.md`, `docs/authentication/{README,vault,ssh}.md`, `docs/authentication/runbooks/*.md`, `docs/database/README.md`, `docs/deployment/README.md`, and link from `infra/README.md`
- [x] Phase 3: Remove inactive `alpha-home-server-*` entries from `infra/config/oci-secrets.json`, add `scripts/authentication/` validators/wrappers, and add checks to `.github/workflows/ci-deploy.yml`
- [x] Phase 4: Verify all tests, naming checks, `AGENTS.md == GEMINI.md` parity, commit in logical groups, push to `origin main`, and confirm GitHub Actions runs pass
