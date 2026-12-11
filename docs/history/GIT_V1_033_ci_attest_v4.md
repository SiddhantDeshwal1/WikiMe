# Git Commit Summary — [V1_033] CI Attestation Fix (`attest-build-provenance@v4`)

- **Task ID & Title:** `[V1_033]` Cloud Database Migration (Neon PostgreSQL) & Store Governance
- **Changes Summary:**
  - Root cause of recent `main` CI failures (`48781461166`, `48783652408`): `actions/attest-build-provenance@v2` hit `InternalError: error creating tlog entry - (500) unexpected result from transparency log` during sequential GHCR provenance attestations.
  - Upgraded `actions/attest-build-provenance@v2` to `@v4` (backed by `actions/attest@v4.2.2` with updated Sigstore/tlog retry & idempotency handling) in `.github/workflows/ci-deploy.yml` and updated `docs/deployment/README.md`.
- **Files Touched / Created:**
  - `.github/workflows/ci-deploy.yml`
  - `docs/deployment/README.md`
  - `docs/history/GIT_V1_033_ci_attest_v4.md`
- **Verification:**
  - YAML syntax validation on `.github/workflows/ci-deploy.yml`
  - Watched `CI & Production Deploy` workflow execution on `origin/main`
