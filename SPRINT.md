# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_016 - WikiMe Public Home Page, OLED Theme, Auth Hardening, Email Outbox Worker & OpenBao Deployment Injection
- **Started:** 2026-12-05 09:35:22
- **Finished:** 2026-12-05 10:00:08

## Checkpoints
- [x] Register `V1_016` in `docs/PROGRESS.md`, update `SPRINT.md`, and author `plan_v1_016_home_auth_email.md`
- [x] Phase 1: Add forward-only DB migration `0003_outbox_worker_lease_and_delivery.sql`, sync `schema.sql`, and expand migration tests
- [x] Phase 2: Implement backend OTP persistence/resend hardening, separate OTP/welcome senders, `GET /api/v1/auth/capabilities`, and dedicated `wikime-outbox-worker`
- [x] Phase 3: Apply unified OLED `#000000` + electric blue/green token system across dashboard shell, chat, composer, overlays, triage, and conflicts
- [x] Phase 4: Build public `/` landing page, update `AuthGuard`, redesign auth screens, and wire `/api/v1/auth/capabilities` gating
- [x] Phase 5: Add `wikime-outbox-worker` and OpenBao AppRole deployment-time secret injection + internal host/CA routing to Compose, `deploy.sh`, and Ansible
- [x] Phase 6: Update documentation contracts, expand unit/integration/E2E tests, verify all test suites and builds, commit by feature, and push to `origin main`
