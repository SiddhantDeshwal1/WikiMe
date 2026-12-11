# Git Commit Summary — [V1_033] Retry GHCR Multi-Arch Manifest Inspect on Tag Propagation Lag

- **Task ID & Title:** `[V1_033]` Cloud Database Migration (Neon PostgreSQL) & Store Governance
- **Changes Summary:**
  - Updated `merge_service()` in `.github/workflows/ci-deploy.yml` to retry `docker buildx imagetools inspect --raw` (up to 6 attempts, 3s backoff) into a temp file before computing `sha256sum`, preventing transient GHCR `404 not found` failures immediately after `docker buildx imagetools create`.
- **Files Touched / Created:**
  - `.github/workflows/ci-deploy.yml`
  - `docs/history/GIT_V1_033_ci_manifest_retry.md`
- **Verification:**
  - Verified `.github/workflows/ci-deploy.yml` YAML syntax locally.
  - Watched `CI & Production Deploy` on `origin/main` through completion.
