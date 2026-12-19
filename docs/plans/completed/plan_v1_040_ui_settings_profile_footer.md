# Plan: V1_040 — Alert Stacks, `/settings`, `/profile` AI Token Heatmap, Privacy Consent `ModalCard`, Dark 3D Footer & Non-Sticky `HomeNav`

- **Task ID:** `V1_040`
- **Assignee:** `@siddhantdeshwal1`

## Phase 0 — Governance & Baseline Setup
- [x] Register `V1_040` in `docs/PROGRESS.md`
- [x] Add `V1_040` alongside open `V1_033` in `SPRINT.md`
- [x] Create root `plan_v1_040_ui_settings_profile_footer.md`
- [x] Install `motion` in `services/wikime-web` and self-host Latin `Outfit` `.woff2` in `services/wikime-web/app/fonts/`
- [x] Add `--success`, `--warning`, `--color-success`, `--color-warning`, and `.wm-footer` base styling to `services/wikime-web/app/globals.css`

## Phase 1 — Parallel Implementation (6 Subagents)
- [x] Subagent 1 (`DB & Backend`): Migration `0005`, `TokenUsageRepository`, `wikime-ai` token capture/fallback, `wikime-backend` `daily_ai_token_usage` upsert, `GET /api/v1/usage/tokens`, `PATCH /api/v1/auth/preferences`, + `wikime-db`/`wikime-ai`/`wikime-backend` pytest coverage
- [x] Subagent 2 (`AlertStack`): `components/ui/alert-stack.tsx` (variants `success|info|warning|error` with borders matching icon colors), smooth enter/dismiss motion, `"You're all caught up."` empty state, `AppShell` Sonner styling, + unit tests
- [x] Subagent 3 (`Privacy ModalCard & Contracts`): `dtos.ts`, `constants.ts`, `apiClient.ts`, `authStore.ts`, `PrivacyConsentModal.tsx` (`ModalCard` `"We value your privacy"` + `"Share data for testing purposes"` checkbox), + unit tests
- [x] Subagent 4 (`Green ActivityHeatmap & /profile`): `activity-heatmap-utils/{motion-tokens.ts,activity-heatmap.module.css}`, `components/ui/activity-heatmap.tsx` (green 5-level scale), `ProfileView.tsx`, `app/(dashboard)/profile/page.tsx`, + unit tests
- [x] Subagent 5 (`/settings & Nav`): Extract shared `ConnectedAccountsList`, build `SettingsView.tsx` & `app/(dashboard)/settings/page.tsx`, update `Sidebar.tsx` (`Settings` -> `/settings`) & `UserAvatar.tsx` (`Profile`, `Settings`, `Connected accounts`), + unit tests
- [x] Subagent 6 (`Non-Sticky HomeNav & Dark 3D Footer`): Non-sticky `HomeNav.tsx`, update `homeConfig.ts` & `fonts.ts`, create `HomeFooter.tsx` & cropped satin-blue 3D `HomeFooterWordmark.tsx`, wire `LandingPage.tsx`, + unit & E2E checks

## Phase 2 — Cross-Integration, Docs & End-to-End Verification
- [x] Wire `PrivacyConsentModal` & `AlertStack` cleanly inside `AppShell.tsx` and confirm cross-module TypeScript compatibility
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` with mandatory AlertStack specification, `/profile`, `/settings`, `PrivacyConsentModal`, Dark 3D Footer, and non-sticky `HomeNav`
- [x] Expand Playwright E2E coverage (`auth.spec.ts`, `home-redesign.spec.ts`, plus `/profile`, `/settings`, and `AlertStack` checks)
- [x] Run full verification gates (`format:check`, `lint`, `typecheck`, `vitest`, `build`, `playwright`, `pytest` for `db`/`ai`/`backend`, `AGENTS.md == GEMINI.md`) and inspect screenshots

## Phase 3 — Feature-Grouped Commits, Push & CI
- [x] Create clean feature-grouped commits (`git-commit` workflow, `GENAI=YES`, `SPRINT.md` `Finished:`, `GIT.md` & `plan_*.md` archived in `docs/history/`)
- [ ] Push to `origin main` and watch GitHub Actions until all jobs pass
