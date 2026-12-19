# Execution Checklist (`V1_042`): Dashboard GPU Fix, Sidebar/Profile Submenu UX, Settings AnimatedSidebar & Sub-Routes, Personalized Hero, Typography/Icon Alignment & Redis + Browser Caching

- **Author/Assignee:** `@siddhantdeshwal1`
- **Task:** `V1_042` (added alongside active `V1_033` per user confirmation)
- **Started:** `2026-12-13 17:42:13`

## Phase 0 — Governance & Planning
- [x] Register `V1_042` in `docs/PROGRESS.md`
- [x] Add `V1_042` alongside `V1_033` in `SPRINT.md`
- [x] Create root `plan_v1_042_dashboard_ux_cache.md` before modifying code/infra

## Phase 1 — Server-Side Caching & Disposable `wikime-redis` Infrastructure
- [x] Add `redis>=5.2.0,<6.0.0` to `services/wikime-backend/requirements.txt` and recompile `services/wikime-backend/requirements.lock`
- [x] Create `services/wikime-backend/app/cache.py` (async Redis client, compact versioned/keyed read-through cache, explicit write/mutation invalidation, weak `ETag` builder, graceful fail-open when `REDIS_URL` is unset/unreachable) & wire into `app/config.py` and `app/main.py`
- [x] Collapse `app/auth/deps.py` (`get_auth_context`) 2 sequential Neon queries into 1 SQL JOIN + Redis cache, and add Redis caching + `ETag` / `Cache-Control: private` headers + mutation invalidation across `app/auth/router.py` and `app/chat/router.py`
- [x] Add server-only disposable `wikime-redis` container (`redis:7.4-alpine`, `--save "" --appendonly no --maxmemory 128mb --maxmemory-policy allkeys-lru`) to `infra/ansible/` (`main.yml`, `wikime-redis.container.j2`, `bootstrap.yml`, `prod.env.j2`), `infra/scripts/deploy.sh`, `infra/scripts/test_deploy_oci_vault.sh`, and `docs/database/README.md`
- [x] Add and verify `services/wikime-backend/tests/test_redis_cache.py` & `infra/scripts/test_deploy_oci_vault.sh`

## Phase 2 — Idle `/chat` GPU Optimization, Personalized Typewriter Hero, Unified Font & Icon Weight
- [x] Replace animated SVG `feGaussianBlur` filters in `components/chat/PlanetaryHorizonBg.tsx` and remove infinite drift loops in `app/globals.css` (plus duplicate `@view-transition` conflict), achieving 0% idle GPU repainting
- [x] Optimize `components/ui/glyph-mound-voice-input.tsx` (`ctx.filter` replacement when voice mode active) and enforce `strokeWidth={2}` across UI icons
- [x] Create `components/chat/heroTemplates.ts` (~100 personalized greeting/recall templates) and update `components/chat/Hero.tsx` with live typewriter + backspace + blinking cursor (`aria-hidden` text + stable `sr-only` heading, reduced-motion static fallback)
- [x] Align `/chat`, `/settings`, `/settings/*`, `/profile`, `Sidebar`, drawers, and portals to `AlertStack`'s `IBM Plex Sans` weight/typeface scale (remove Hero `font-light` and non-code UI `font-mono`)

## Phase 3 — Shadcn `DropdownMenu01` Submenu & Chat Sidebar UX
- [x] Create `components/ui/avatar.tsx` and `components/ui/dropdown-menu.tsx` (shadcn API wrapping `@radix-ui/react-dropdown-menu` with `w-3xs rounded-2xl`, bottom-slide/fade entrance & destructive item support)
- [x] Update `components/layout/UserAvatar.tsx` (matching `DropdownMenu01` with real user data, green online dot, `My Profile`, `My Subscription`, `My Invoice`, `Account Settings`, `Signout`), `components/chat/ThinkMenu.tsx`, and `components/ui/ai-chat-input.tsx` model popover
- [x] Update `components/layout/Sidebar.tsx`: remove Settings button from rail & expanded footer, remove remount `key`, expand collapsed rail on clicking anywhere inside `<aside>` rail, switch primary routes to `<Link prefetch>`, update icons to `strokeWidth={2}`
- [x] Update `components/layout/AppShell.tsx` to preserve shared providers/modals/Toaster while routing `/profile` and `/settings*` into `SettingsSidebarShell`

## Phase 4 — Settings `AnimatedSidebar`, Dedicated `/settings/*` Routes, Clean `/profile` & `/settings`, and Browser Caching
- [x] Create `components/ui/animated-sidebar-utils/{ease.ts,shared-layout-bg.tsx}` and `components/ui/animated-sidebar.tsx` (with Next.js `<Link href prefetch>` navigation)
- [x] Build `components/settings/SettingsSidebarShell.tsx` containing strictly the 5 required fields (`Profile` -> `/settings/profile`, `Accounts` -> `/settings/account`, `Privacy` -> `/settings/privacy`, `Manage subscriptions` -> `/settings/subscription`, `Export / import data` -> `/settings/data`) plus `"← Back to chat"` & `UserAvatar`
- [x] Clean `ProfileView.tsx` (remove `Personal · owner` pill and `"Select a day on the calendar..."` caption; update `/profile` and add `/settings/profile`)
- [x] Clean `SettingsView.tsx` (`/settings` shows Connected Accounts and Privacy Testing Data only) and create `/settings/account`, `/settings/privacy`, `/settings/subscription`, `/settings/data` views & pages
- [x] Migrate `ConnectedAccountsSection` to TanStack Query (`['auth-identities', userId]`), add user/workspace-scoped `sessionStorage` query cache persistence + logout/tenant cleanup in `QueryProvider.tsx`, add prefetching & query invalidations, and finish `strokeWidth={2}` icon & font sweep across drawers/modals

## Phase 5 — Tests, Docs, Visual Inspection, Feature Commits & CI Watch
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` with all `V1_042` specifications
- [x] Update/add Vitest unit tests (`sidebar`, `settings-page`, `hero`, `profile`, `dropdown-menu`, `query-cache`, etc.) and Playwright E2E tests
- [x] Run full verification gates: `diff -u AGENTS.md GEMINI.md`, `shellcheck`, `ansible-playbook --syntax-check`, `test_deploy_oci_vault.sh`, `uv run pytest`, `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, `pnpm exec playwright test --workers=1`, and inspect live desktop/mobile screenshots
- [x] Create feature-grouped commits (`GENAI=YES ...`), close `SPRINT.md`/`docs/PROGRESS.md`, archive `GIT.md` & plan to `docs/history/`, push to `origin main`, and watch GitHub Actions until all jobs pass
