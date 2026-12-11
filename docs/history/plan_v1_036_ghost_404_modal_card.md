# Implementation Checklist — V1_036 Ghost 404 Page & Reusable ModalCard Standard

## Phase 0 — Register and Establish Baseline
- [x] Register `V1_036` in `docs/PROGRESS.md`
- [x] Add `V1_036` alongside `V1_033` in `SPRINT.md`
- [x] Create `plan_v1_036_ghost_404_modal_card.md`
- [x] Verify baseline git status and baseline motion tests (`vitest run __tests__/motion.test.tsx`)

## Phase 1 — Ghost 404 Page
- [x] Download local ghost illustration PNG to `services/wikime-web/public/images/ghost-404.png`
- [x] Add layered `.wm-404-*` CSS keyframes and `@media (prefers-reduced-motion: reduce)` / `@media (hover: hover)` rules in `services/wikime-web/app/globals.css`
- [x] Implement `NotFound` in `services/wikime-web/components/ui/ghost-404-page.tsx` with scoped `Signika` & `DM_Sans` fonts, exact composition, `/` Find shelter CTA, and accessible `<details>/<summary>` 404 disclosure
- [x] Replace `services/wikime-web/app/not-found.tsx` wrapper with clean default function export

## Phase 2 — Reusable ModalCard Standard
- [x] Add optional backward-compatible `descriptionId?: string` to `services/wikime-web/components/motion/MotionDialog.tsx`
- [x] Create `services/wikime-web/components/ui/modal-card.tsx` (`ModalCard`, `ModalCardFeature`, `ModalCardPrimaryButton`, `ModalCardSecondaryButton`) matching neutral-900, 40px radius, blue feature icons, balanced header close button, and internal viewport scrolling

## Phase 3 — Documentation, Tests & Verification
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` with Ghost 404 design, `ModalCard` API + controlled usage example, `MotionDialog` relationship, and legacy dialog / specialized exception list
- [x] Add `next/font/google` and `next/image` mocks cleanly where needed and create `__tests__/ghost-404.test.tsx`, `__tests__/modal-card.test.tsx`, plus extend `__tests__/motion.test.tsx`
- [x] Add Playwright E2E tests `services/wikime-web/e2e/not-found-modal.spec.ts` verifying HTTP `404`, unauthenticated access, local asset, navigation to `/`, disclosure, responsive layout (375/768/1440/short/200% zoom), reduced motion, JS disabled, and capture visual verification screenshots
- [x] Run full verification gates (`format:check`, `lint`, `typecheck`, `test`, `build`, `test:e2e`, `diff -u AGENTS.md GEMINI.md`)
- [x] Inspect visual screenshots for exact visual parity
- [x] Execute `git-commit` workflow, push to `origin main`, and watch GitHub Actions until all jobs pass
