# Execution Plan: V1_013 - Frontend Auth MVP & Oracle Linux Deployment

## Phase 0: Task Registration & Sprint Setup
- [x] Register `V1_013` in root `docs/PROGRESS.md`
- [x] Load `V1_013` into root `SPRINT.md` and `V1_008` into `services/wikime-web/SPRINT.md`
- [x] Add `V1_013` MVP slice checkpoints to `services/wikime-backend/SPRINT.md` and `services/wikime-db/SPRINT.md`
- [x] Create `plan_v1_013_mvp_deploy.md` in working directory

## Phase 1: Parallel Implementation Swarm (9 Subagents)
- [x] Agent 1 (`web-reconcile`): Reconcile `services/wikime-web` structure (`src/`, duplicate configs, `package.json`, `tsconfig.json`, `/api/healthz`, `next.config.ts`, ESLint/Prettier/Vitest/Playwright configs)
- [x] Agent 2 (`web-auth-core`): Implement `authStore.ts`, `lib/apiClient.ts` (in-memory JWT + single-flight refresh + logout), `lib/constants.ts`, `providers/AuthGuard.tsx` (reload session bootstrap, remove guest bypass)
- [x] Agent 3 (`web-ui-pages`): Polish `/login` (`LoginForm.tsx` accessibility, password toggle, generic error, rate-limit feedback, remove `/register` link/route), `UserAvatar.tsx` (logout + dynamic user menu), responsive `/chat` & placeholder MVP states
- [x] Agent 4 (`backend-auth`): Implement `services/wikime-backend` minimal auth slice (`/api/v1/auth/{login,refresh,logout,me}`, `/healthz` DB check, Argon2id, rotating refresh cookies, lockout, strict CORS, locked dependencies)
- [x] Agent 5 (`db-migrate`): Convert `services/wikime-db` to one-shot `wikime-db-migrate` (`migrate` + idempotent `seed-owner`, forward-only `migrations/0001_initial_auth_schema.sql`, locked dependencies)
- [x] Agent 6 (`containers-ci`): Author production non-root Dockerfiles for `wikime-web`, `wikime-backend`, `wikime-db-migrate` + `.github/workflows/ci-deploy.yml` (PR/main gates, multi-arch GHCR, provenance attestations, SSH deploy)
- [x] Agent 7 (`infra-ansible`): Author idempotent Oracle Linux 9 Ansible bootstrap (`infra/ansible/`), Caddyfile (`wikime.dev` -> `127.0.0.1:3001` & `127.0.0.1:8100`), firewalld, SSH hardening, Vault template, rootless Podman setup
- [x] Agent 8 (`infra-deploy-script`): Author `infra/scripts/deploy.sh` (10-step `flock`-locked health-gated Podman deployment with candidate verification & automatic rollback) and root `.env.example` / `docker-compose.yml` alignment
- [x] Agent 9 (`test-suites`): Author comprehensive unit/integration/E2E tests across `wikime-web` (Vitest/RTL + Playwright), `wikime-backend` (pytest), and `wikime-db` (pytest migration/idempotency tests)

## Phase 2: Integration & Verification Gates
- [x] Run frontend `format:check`, `typecheck`, `lint`, Vitest (`14/14` passed), and `next build`
- [x] Run backend `ruff check` (`0` issues) and `pytest` (`10/10` passed against live PostgreSQL 16)
- [x] Run DB `ruff check` (`0` issues) and `pytest` (`6/6` passed against live PostgreSQL 16)
- [x] Run `ansible-lint` (`production` profile, `0` failures), `ansible-playbook --syntax-check`, `shellcheck` (`0` issues), and Podman container builds + runtime smoke tests (`wikime-web`, `wikime-backend`, `wikime-db-migrate`)
- [x] Update `SPRINT.md` files and `docs/PROGRESS.md` with verified status (Playwright E2E runs in CI `web-quality-and-tests`; live VPS bootstrap/deploy pending manual Ansible run)
