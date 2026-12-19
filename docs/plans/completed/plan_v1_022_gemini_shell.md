# Plan: V1_022 Gemini-style Dashboard Shell, Sidebar & Composer

## Phase 0: Governance
- [x] Register V1_022 in docs/PROGRESS.md
- [x] Load SPRINT.md
- [x] Create this plan

## Phase 1: Tokens & State
- [x] Add `--gx-*` tokens and glow utility to app/globals.css
- [x] Add isSidebarExpanded (persisted) and composerMode to stores/uiStore.ts
- [x] Add IBM Plex Sans weight 300 in app/layout.tsx

## Phase 2: Shell, Sidebar, Rail
- [x] Extract lib/mockHistory.ts and update HistoryDrawer import
- [x] Circular UserAvatar variant
- [x] Rebuild Sidebar (rail <-> expanded, mobile drawer kept)
- [x] Reduce TopActions to dashed temporary-chat control
- [x] Rework AppShell (canvas, glow, floating controls)

## Phase 3: Hero, Composer, Modes
- [x] Hero.tsx (replace Greeting)
- [x] ThinkMenu.tsx
- [x] ModeSwitcher.tsx
- [x] Rewrite ChatComposer (pill <-> card, attach, mic, submit)
- [x] Update app/(dashboard)/chat/page.tsx

## Phase 4: Verify
- [x] Vitest: sidebar, composer, top-actions
- [x] pnpm lint, typecheck, test, build
- [x] Playwright screenshots (collapsed, expanded, multi-line, mobile)
- [x] Update docs/FRONTEND_DESIGN.md

## Phase 5: Ship
- [x] Commit via git-commit skill, push origin main
- [x] Watch GitHub workflows
