# V1_043 Execution Checklist — OLED Black Theme, Limits, Settings Search Sidebar & Smooth Chat Sidebar

## Phase 0 — Governance & Planning
- [x] Register `V1_043` in `docs/PROGRESS.md`
- [x] Add `V1_043` alongside `V1_033` in `SPRINT.md`
- [x] Create `plan_v1_043_oled_limits_sidebar_polish.md`

## Phase 1 — Database & Backend 5-Hour + Weekly Token Usage Windows
- [x] Create `services/wikime-db/migrations/0006_token_usage_windows.sql` (`ai_token_usage_events` + index)
- [x] Extend `services/wikime-db/wikime_db/repositories/usage.py` (`record_daily_usage` inserts event row cleanly + `get_window_usage`)
- [x] Extend `services/wikime-backend/app/config.py`, `app/chat/schemas.py`, `app/chat/router.py` (`TOKEN_LIMIT_5H`, `TOKEN_LIMIT_WEEKLY`, `five_hour_limit`, `weekly_limit` in `GET /api/v1/usage/tokens` + Redis cache invalidation)
- [x] Update & run `services/wikime-db/tests` and `services/wikime-backend/tests`

## Phase 2 — OLED Theme, `RateLimitMeter`, `Gauge`, Curvy `AlertStack` & Thinner `MicIcon`
- [x] Update `services/wikime-web/app/globals.css`, `app/layout.tsx`, `PlanetaryHorizonBg.tsx`, and `dropdown-menu.tsx` for consistent `#000000` OLED black surfaces + `RateLimitMeter` tokens (`--green`, `--amber`, soft foregrounds, keyframe/reduced-motion rules)
- [x] Create `components/ui/rate-limit-meter-utils/{fmt.tsx,motion.ts,styles.ts}` and `components/ui/rate-limit-meter.tsx`
- [x] Create `components/ui/gauge.tsx` (circular SVG gauge, zero slider, `green -> blue -> yellow -> red` remaining-% helper) & shared `hooks/useTokenUsageSummary.ts`
- [x] Update `components/ui/alert-stack.tsx` and `components/layout/AppShell.tsx` Toaster to `rounded-2xl` curvy borders with smooth transitions
- [x] Make `MicIcon` thinner in `components/ui/ai-chat-input.tsx` (`strokeWidth="1.4"`)

## Phase 3 — Profile, UserAvatar Submenu, Settings Search Sidebar & Chat Sidebar Motion
- [x] Update `lib/dtos.ts`, `components/profile/ProfileView.tsx` (remove `"Open settings"` button, render 5-hour and weekly `RateLimitMeter` cards above `ActivityHeatmap`)
- [x] Update `components/layout/UserAvatar.tsx` (remove `"My Invoice"` button, add display-only Weekly Limit card with thin colored pill bar on left + matching `Gauge` on right)
- [x] Update `components/ui/animated-sidebar.tsx` & `components/settings/SettingsSidebarShell.tsx` (desktop `collapsible="none"`, remove `WikiMeMark` + `"Settings"` + collapse triggers + all `"Back to chat"` buttons; top borderless `"Back to app"` with curvy `Undo2` `strokeWidth={2}`, live Settings search bar right below, bigger/thicker/curvier nav icons)
- [x] Update `components/layout/Sidebar.tsx` & `hooks/useCanvasMotion.ts` (add circular `Gauge` trigger + OLED submenu above `<UserAvatar>` in footer; bigger/thicker/curvier icons; remove `PanelLeftOpen` `"Expand sidebar"` button from rail while keeping click-anywhere-on-collapsed-rail expansion & header collapse; 60fps smooth `motion.aside` expand/collapse animation)

## Phase 4 — Docs, Tests, Verification, Commits, Push & CI
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` with V1_043 conventions & curvy AlertStack spec
- [x] Update & add Vitest unit tests (`__tests__/rate-limit-gauge.test.tsx`, `settings-page.test.tsx`, `sidebar.test.tsx`, `alert-stack.test.tsx`, `activity-heatmap.test.tsx`)
- [x] Update & run Playwright E2E tests (`e2e/motion.spec.ts`, `e2e/profile-settings.spec.ts` + full suite) & inspect production desktop screenshots
- [x] Run `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, and Python/infra test suites
- [x] Archive docs, create feature-grouped commits (`GENAI=YES`), push to `origin/main`, and watch GitHub Actions until passing
