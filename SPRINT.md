# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_013 - Frontend Auth MVP & Oracle Linux Deployment
- **Started:** 2026-12-01 11:31:14
- **Finished:** 2026-12-01 15:33:28

## Checkpoints
- [x] Phase 1: Reconcile `services/wikime-web` (Next 15 / React 19 / Tailwind 4, scripts, tests, Playwright) and deliver responsive `/login`, `/chat`, placeholders, and `V1_008` cookie-backed auth
- [x] Phase 2: Implement minimal real authentication slice in `services/wikime-backend` (`/api/v1/auth/login`, `/refresh`, `/logout`, `/me`, `/healthz`, Argon2id, lockout, strict CORS)
- [x] Phase 3: Convert `services/wikime-db` into one-shot `wikime-db-migrate` with forward-only versioned migrations and idempotent `seed-owner`
- [x] Phase 4: Build multi-stage production Dockerfiles (`wikime-web`, `wikime-backend`, `wikime-db-migrate`) and GitHub Actions CI/CD (quality gates, native parallel `ubuntu-latest` + `ubuntu-24.04-arm` multi-arch GHCR `:production` / `:sha-<sha>` / `:latest` manifests + provenance attestations, zero SSH secrets)
- [x] Phase 5: Author Oracle Linux 9 Ansible bootstrap (rootless Podman, Quadlet `wikime-postgres.service`, `podman-restart.service`, 2-minute `wikime-auto-deploy.timer` -> `pull-deploy.sh` -> `deploy.sh` pull-based deployment, host Caddy on port 3001/8100, firewalld, SSH hardening, `/opt/wikime`) and health-gated rollback
- [x] Phase 6: Run automated test suites (Vitest 14/14, backend pytest 10/10, DB pytest 6/6), lint/typecheck/build checks, container smoke builds, `shellcheck`, and `ansible-lint`
