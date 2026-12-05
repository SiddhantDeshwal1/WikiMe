# V1_016 Execution Plan — WikiMe Public Home, OLED Black Theme, Auth Capabilities, Email Outbox Worker & OpenBao Deployment Injection

## Architecture & Contracts
- **Senders:**
  - `RESEND_FROM_EMAIL`: `WikiMe <no-reply@wikime.dev>` (signup OTP / verification)
  - `RESEND_WELCOME_FROM_EMAIL`: `WikiMe <welcome-no-reply@wikime.dev>` (welcome email)
- **Public Auth Capabilities Endpoint:** `GET /api/v1/auth/capabilities`
  - Returns nonsecret JSON: `{"email_signup": {"enabled": bool}, "oauth": {"google": {"enabled": bool}, "github": {"enabled": bool}}}`
- **Visual System Tokens (`#000000` OLED):**
  - Canvas `#000000`, Rail `#070709`, Surface `#0E0E10`/`#0D0D10`, Raised `#16161B`, Hover `#1F1F26`, Hairline `rgba(255,255,255,0.09)`
  - Electric Blue Primary/Focus `#3B82F6` (hover `#2563EB`, focus `#60A5FA`)
  - Green Verification/Success/Healthy `#22C55E`
  - Red Error `#EF4444` (replacing all `#E09F3E` / amber)

---

## Phase 1: Database Migration & Schema (`wikime-db`)
- [x] Add `services/wikime-db/migrations/0003_outbox_worker_lease_and_delivery.sql` adding `claim_owner`, `claimed_at`, `lease_expires_at`, `provider_delivery_status`, `accepted_at`, `delivered_at`, `last_event_type`, `idempotency_window_expires_at`, and updated due-message index on `email_outbox`
- [x] Sync `services/wikime-db/schemas/schema.sql` with migration `0003`
- [x] Expand `services/wikime-db/tests/test_migrations.py` to test lease recovery fields, due-row index, idempotent re-run, and existing owner continuity

## Phase 2: Backend Hardening & Outbox Worker (`wikime-backend`)
- [x] Update `app/config.py` with `RESEND_WELCOME_FROM_EMAIL`, outbox poll/lease/batch/max-attempts/reconcile settings
- [x] Add `GET /api/v1/auth/capabilities` in `app/auth/router.py` & `app/auth/schemas.py`
- [x] Harden `/signup/start` and `/signup/resend` send-and-persist transaction boundaries so failed sends/resends never invalidate an active OTP or leave orphaned unpersisted codes
- [x] Update `app/auth/email.py` for separate OTP (`no-reply@wikime.dev`) & welcome (`welcome-no-reply@wikime.dev`) senders, OLED dark accessible HTML + text templates, lease-based multi-instance claims (`FOR UPDATE SKIP LOCKED`), bounded exponential backoff, stale claim recovery, accepted vs confirmed delivery status, and >24h Resend idempotency reconciliation
- [x] Create `app/auth/worker.py` (`python -m app.auth.worker`) with clean polling loop, structured metrics/counts logging, and graceful shutdown
- [x] Add backend unit/integration tests covering `/capabilities`, send-before/tx safety, worker claims, stale lease recovery, backoff, and >24h reconciliation

## Phase 3: Web Theme Tokens & Dashboard Continuity (`wikime-web`)
- [x] Migrate `app/globals.css`, `app/layout.tsx`, and `app/not-found.tsx` to OLED `#000000` + electric blue + green shared tokens and reduced-motion rules
- [x] Update dashboard pages, `AppShell`, `Sidebar`, `TopActions`, `UserAvatar`, `Chat*`, `QuickCaptureBar`, `ConflictResolutionDrawer`, overlays (`History`, `Library`, `Search`), and `/triage` components to remove amber and match the unified OLED theme

## Phase 4: Public Home Page, Auth Redesign & Provider Gating (`wikime-web`)
- [x] Update `lib/constants.ts`, `lib/dtos.ts`, and `lib/apiClient.ts` with `AUTH_CAPABILITIES` endpoint and OLED palette constants
- [x] Update `providers/AuthGuard.tsx` so `/` is public and accessible to both guests and signed-in users without blocking first paint
- [x] Replace `app/page.tsx` redirect with responsive public home page + `components/home/LandingPage.tsx` (header, promise hero, Capture -> Organize -> Recall walkthrough + app preview with honest mock disclaimers, 3 capability cards, final CTA, OpenGraph metadata)
- [x] Redesign `/login`, `/signup`, `OtpVerificationForm`, `SocialAuthButtons`, `/auth/callback`, and `ConnectedAccountsModal` using OLED tokens, prominent provider actions gated by `/api/v1/auth/capabilities`, and clear step/error states

## Phase 5: Infrastructure, Worker Deployment & OpenBao Injection
- [x] Add `wikime-outbox-worker` to `docker-compose.yml`, `.env.example`, and `infra/scripts/deploy.sh` / `pull-deploy.sh` / `healthcheck.sh`
- [x] Update `infra/ansible/group_vars/all/{main.yml,vault.example.yml}`, `infra/ansible/playbooks/bootstrap.yml`, and `templates/{prod.env.j2,openbao.env.j2}` to support `RESEND_WELCOME_FROM_EMAIL`, `/etc/hosts` internal OpenBao mapping (`10.0.0.143 bao.alpha.internal alpha-infra-private`), internal CA trust (`alpha-ca.crt`), and AppRole deployment-time secret injection in `deploy.sh`
- [x] Verify Caddy routing and live probe checks (`/`, `/login`, `/api/v1/auth/capabilities`, `/api/v1/auth/me`, `/api/v1/auth/refresh`)

## Phase 6: Docs, Tests, Verification & Multi-Commit Push
- [x] Synchronize docs in `services/{wikime-db,wikime-backend,wikime-web}/docs/` and `infra/README.md`
- [x] Update and expand Vitest unit/component tests and Playwright E2E tests for public `/`, signed-in `/`, `/login`, `/signup`, OTP, `/auth/callback`, `/chat`, capabilities gating, mobile/desktop widths, and keyboard/reduced-motion accessibility
- [x] Run DB pytest, backend pytest + ruff, web format/lint/typecheck/vitest/build/playwright, ansible-lint/syntax-check, shellcheck, and container builds
- [x] Commit in feature-scoped commits matching `git-commit` rules, archive artifacts, push to `origin main`, and inspect CI status
