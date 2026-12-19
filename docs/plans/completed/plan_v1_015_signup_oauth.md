# Plan: V1_015 — Signup, Email Verification, and Social Authentication

## Overview
Add open email + password signup with 6-digit cryptographic OTP verification and retryable welcome emails via Resend (`WikiMe <no-reply@wikime.dev>`), real Google OIDC and GitHub OAuth sign-in/signup with short-lived one-use session exchange codes, explicit account linking/unlinking from the profile menu, production config/Ansible provisioning, updated auth contracts, and full automated test coverage while preserving the PostgreSQL-backed access JWT + rotating HttpOnly refresh cookie session model.

---

## Phase 1: Registration & Sprint Initialization
- [x] Register `V1_015: Signup, Email Verification, and Social Authentication` in `docs/PROGRESS.md`.
- [x] Load `V1_015` into `SPRINT.md` with assignee `@siddhantdeshwal1` and start timestamp.
- [x] Create `plan_v1_015_signup_oauth.md` with phased sequential checkboxes.

## Phase 2: Parallel Implementation Across 8 Subagents
- [x] Subagent 1 (Database Schema & Migration): Author `services/wikime-db/migrations/0002_signup_oauth_and_outbox.sql`, sync `services/wikime-db/schemas/schema.sql`, update `services/wikime-db/main.py` (`seed-owner` `email_verified_at` continuity), and expand `services/wikime-db/tests/test_migrations.py`.
- [x] Subagent 2 (Backend Settings, Crypto & Resend Outbox): Update `services/wikime-backend/requirements.txt` & `requirements.lock`, `app/config.py` (Resend/Google/GitHub/URL settings + production fail-fast checks), `app/security.py` (HMAC OTP, opaque tokens, PKCE), and create `app/auth/email.py` (`ResendEmailService` + retryable `email_outbox` delivery).
- [x] Subagent 3 (Backend Google OIDC & GitHub OAuth Clients): Create `services/wikime-backend/app/auth/oauth.py` implementing Google authorization-code + PKCE + RS256 OIDC `id_token` (`email_verified`) validation and GitHub authorization-code + PKCE + `/user` immutable subject ID + `/user/emails` verified email selection.
- [x] Subagent 4 (Backend Auth Repository, Schemas & Routes): Update `services/wikime-backend/app/auth/{schemas,repository,router}.py` and `app/main.py` for `/signup/{start,resend,verify}`, `/oauth/{provider}/{start,callback}`, `/oauth/{provider}/link/{start,callback}`, `/oauth/exchange`, and `/identities` (`GET`, `DELETE` with last-method unlink guard).
- [x] Subagent 5 (Frontend Auth Flows, OTP & OAuth Callback): Update `lib/constants.ts`, `lib/dtos.ts`, `lib/apiClient.ts`, `providers/AuthGuard.tsx`, `components/auth/LoginForm.tsx`, and create `SocialAuthButtons.tsx`, `OtpVerificationForm.tsx`, `SignupFlow.tsx`, `app/(auth)/signup/page.tsx`, and `app/(auth)/auth/callback/page.tsx`.
- [x] Subagent 6 (Frontend Profile Menu & Connected Accounts): Create `services/wikime-web/components/auth/ConnectedAccountsModal.tsx` and integrate into `components/layout/UserAvatar.tsx` with Connect actions, safe Disconnect confirmation, and last-sign-in-method protection.
- [x] Subagent 7 (Environment Templates, Compose & Ansible Deployment): Update `.env.example`, `docker-compose.yml`, `infra/ansible/group_vars/all/{main.yml,vault.example.yml}`, `infra/ansible/playbooks/bootstrap.yml`, `infra/ansible/playbooks/templates/prod.env.j2`, and `infra/README.md`.
- [x] Subagent 8 (Auth API, DB & Web Documentation Contracts): Update `services/wikime-backend/docs/{LOGIN_API_REQUIREMENTS.md,API_CONTRACTS.md}`, `services/wikime-web/docs/{LOGIN_WEB_REQUIREMENTS.md,BACKEND_AUTH_REQUIREMENTS.md,API_CONTRACTS.md}`, and `services/wikime-db/docs/{SCHEMAS_AND_DDL.md,LOGIN_DB_REQUIREMENTS.md}`.

## Phase 3: Integration, Automated Test Suites & Quality Gates
- [x] Write and run PostgreSQL migration & concurrency tests in `services/wikime-db/tests/test_migrations.py`.
- [x] Write and run backend integration tests in `services/wikime-backend/tests/` covering OTP send, expiry, resend invalidation, cooldown, attempt lockout, delivery failure, duplicate email, concurrent atomic verification, one-time welcome outbox queueing, mocked Google/GitHub signup/sign-in/invalid-state/consent-refusal/unverified-email/email-collision/explicit-link/identity-conflict/unlink-protection/one-use-exchange, and unchanged password login/refresh/logout.
- [x] Write and run frontend Vitest component tests and Playwright E2E tests (desktop + mobile) covering `/login` <-> `/signup` navigation, 6-slot OTP entry/paste/correction/resend, OAuth callback success/error, Connected Accounts link/unlink, and reload session persistence.
- [x] Run all repo quality gates (`ruff`, `pytest`, `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, `pnpm test:e2e`, `ansible-lint`, `shellcheck`, and Podman container image builds) and update `SPRINT.md` + `docs/PROGRESS.md`.
