# Implementation Plan: `V1_039` — Chat & Homepage UI Polish, 60fps Transitions, Motion Principles & Frontend Docs

- **Task:** `V1_039`
- **Assignee:** `@siddhantdeshwal1`
- **Constraint:** Leave `ThoughtChain` (`components/ui/thought-chain.tsx` and its integration in `StreamingMessage.tsx`) completely untouched.

---

## Phase 0: Governance & Planning
- [x] Register `V1_039` in `docs/PROGRESS.md`
- [x] Add `V1_039` alongside `V1_033` in `SPRINT.md`
- [x] Create `plan_v1_039_ui_polish_motion_principles.md`

## Phase 1: Parallel Track A — Chat Page & Composer Refinements
- [x] Increase collapsed (`!expanded`) `PromptInput` bar height slightly in `services/wikime-web/components/ui/ai-chat-input.tsx` while preserving expanded height and layout
- [x] Add multi-file drag-and-drop with stacked preview visual (`multi-selection stacking`) in `PromptInput`
- [x] Add subtle GPU-composited planetary gradient drift/breathing animation in `services/wikime-web/components/chat/PlanetaryHorizonBg.tsx` and pause it in `services/wikime-web/app/(dashboard)/chat/page.tsx` once the user sends their first prompt (respecting `prefers-reduced-motion: reduce`)
- [x] Add/update unit tests covering collapsed height, drag-stacking, and planetary background pause-after-first-prompt

## Phase 2: Parallel Track B — Homepage Refinements
- [x] Implement buttery smooth 60fps eased anchor scrolling for header (`HomeNav.tsx`) and footer (`LandingPage.tsx`) section buttons (respecting `prefers-reduced-motion: reduce`)
- [x] Slightly slow down `AnimatedPrice` digit change animation (`AnimatedPrice.tsx` + `.wm-home-digit-*` durations)
- [x] Remove top `Get started` and `See how it works` buttons from `OrbitHero.tsx`
- [x] Remove all `Pause motion` / `Resume motion` buttons from `OrbitHero.tsx` and `OrbitalGalleryHero.tsx` (retaining automatic `useMotionControl` viewport/tab/reduced-motion pausing)
- [x] Remove bottom `Get started with WikiMe` button from `PricingSection.tsx`
- [x] Update `HomeNav.tsx` header right CTA to remove login button & logged-in account badge/pill and show only `Try WikiMe`
- [x] Update Vitest tests (`home-capabilities.test.tsx`, `pricing-section.test.tsx`)

## Phase 3: Parallel Track C — 60fps Page Transitions & Applied Motion Principles
- [x] Implement 60fps GPU-composited route transitions (`app/template.tsx` + `@view-transition` / `.wm-page-enter` in `app/globals.css`)
- [x] Upgrade existing progress indicator in `IngestReviewCard.tsx` with continuous step-to-step connector line progress (`ThoughtChain` untouched)
- [x] Upgrade `SignupFlow.tsx` with live password requirement feedback as the user types (preserving submit-time validation & accessibility)
- [x] Implement subtle `useElasticOverscroll` boundary spring on scrollable list containers (`ChatMessageList.tsx`, `HistoryDrawer.tsx`, `LibraryDrawer.tsx`)
- [x] Implement lightweight `CompletionBurst` CSS/SVG particle feedback on task completion (`IngestReviewCard` `INDEXED`, `CodeBlock` copy, `ConflictResolutionDrawer` resolved)
- [x] Apply smooth `.wm-empty-enter` transition on empty states (`HistoryDrawer.tsx`, `LibraryDrawer.tsx`, `SearchModal.tsx`, `TriageDashboard.tsx`, `ConflictResolutionDrawer.tsx`)

## Phase 4: Documentation, Verification, Feature Commits & CI Monitoring
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` documenting `V1_039` updates and all **11 Motion & Interaction Principles** as mandatory guidance for future frontend engineers
- [x] Update E2E specs (`e2e/home-redesign.spec.ts`, `e2e/auth.spec.ts`, `e2e/motion.spec.ts`) to align with homepage/chat refinements and verify new motion behaviors
- [x] Run `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, and `pnpm test:e2e` in `services/wikime-web` (plus root parity check `diff -u AGENTS.md GEMINI.md`)
- [x] Create clean feature-grouped commits (`GENAI=YES <type>(<scope>): [V1_039] ...`) using `git-commit` workflow, archive `GIT.md` & `plan_v1_039_*.md` to `docs/history/`, and push to `origin main`
- [ ] Monitor GitHub Actions workflows until all jobs pass
