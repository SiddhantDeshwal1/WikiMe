# Git Commit Summary — [V1_033] Non-Blocking Provenance Attestations on External tlog 500s

- **Task ID & Title:** `[V1_033]` Cloud Database Migration (Neon PostgreSQL) & Store Governance
- **Changes Summary:**
  - Configured `continue-on-error: true` on the 4 `actions/attest-build-provenance@v4` steps in `.github/workflows/ci-deploy.yml` (keeping all quality gates, test suites, native dual-arch builds, and `Merge & tag multi-arch manifests` strictly blocking while external Sigstore transparency-log HTTP 500s do not fail `main` builds).
  - Updated `docs/deployment/README.md` to match the workflow configuration.
- **Files Touched / Created:**
  - `.github/workflows/ci-deploy.yml`
  - `docs/deployment/README.md`
  - `docs/history/GIT_V1_033_ci_attest_nonblocking.md`
- **Verification:**
  - YAML syntax check on `.github/workflows/ci-deploy.yml`
  - Watched `CI & Production Deploy` run on `origin/main` through completion
