# Implementation Plan: V1_037 — Homepage Redesign (Phase 1)

- **Task ID:** `V1_037`
- **Assignee:** `@siddhantdeshwal1`
- **Scope:** Phase 1 — Homepage redesign (`OrbitHero`, `OrbitalGalleryHero`, `PricingSection`, `AnimatedPrice`, compact footer, capsule navigation, local optimized assets, scoped `Newsreader` + `Inter` fonts). Phase 2 (Authentication redesign) is explicitly deferred to a later task.

---

## Phase 0 — Governance, Baseline & Asset Acquisition

- [x] Register `V1_037` in `docs/PROGRESS.md` and add alongside active `V1_033` in `SPRINT.md`.
- [x] Inspect existing `LandingPage.tsx`, `app/page.tsx`, `app/layout.tsx`, `globals.css`, `vitest.setup.ts`, `__tests__/home-capabilities.test.tsx`, `e2e/auth.spec.ts`, and `docs/FRONTEND_DESIGN.md`.
- [x] Acquire/generate local optimized raster/SVG assets in `services/wikime-web/public/images/home/` (hero head illustration, 3 subtle backdrop/tile textures, and 5 local WikiMe illustrative workspace previews) so zero `data:` base64 payloads or external CDN runtime fetches are embedded in components.

## Phase 1 — Typed Configuration, Fonts & Marketing Styles

- [x] Create `services/wikime-web/components/home/homeConfig.ts` holding:
  - Typed navigation links (`#features`, `#how-it-works`, `#sources`, `#pricing`), hero copy, orbit panels (`Documents`, `Notes`, `Transcripts`, `Summaries`, `Sources`, `Recall` + illustrative tiles), floating cards, corner captions, gallery previews (5 unique 16:9 previews repeated cleanly across 10 orbit slots), Workflow 3-step strip (`Capture`, `Review`, `Recall`), and footer config.
  - Illustrative pricing config stored in **integer cents** (`2000`, `10000`, `100000`), provisional `ANNUAL_DISCOUNT_PERCENT = 20`, single `Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })` formatter, and derived monthly/yearly equivalents (`$20`/`$16`/`$192`, `$100`/`$80`/`$960`, `$1,000`/`$800`/`$9,600`) plus shared `"WikiMe capabilities"` list.
- [x] Add `Newsreader` (roman `400`/`500` + italic `400`) and `Inter` (`400`/`500`/`600`) via `next/font/google` scoped strictly to marketing components (never modifying dashboard/auth root typography), and mock them in `services/wikime-web/vitest.setup.ts`.
- [x] Add scoped marketing CSS classes and keyframes (`.wm-home*`, hero entrance/float/pulse/twinkle, orbital gallery rotation & counter-rotation, billing pill/digit transitions, and `@media (prefers-reduced-motion: reduce)` / `[data-paused="true"]` overrides) in `services/wikime-web/app/globals.css`.

## Phase 2 — Parallel Component Implementation

- [x] Create `services/wikime-web/components/home/OrbitHero.tsx`:
  - Top bar + capsule navigation (`Features`, `How it works`, `Sources`, `Pricing`) with active section white inset pill tracking visible sections (`IntersectionObserver`) + mobile brand/account row above horizontally scrollable capsule with >=44px touch targets and visible focus rings; right CTA (`Sign in` -> `/login` for visitors, `Open WikiMe` -> `/chat` for authenticated users).
  - Desktop `1440x981` scaled stage (with tablet scaling and clean stacked mobile document flow — never miniaturizing controls onto mobile), large serif `Newsreader` two-line heading (`Your second brain,` / italic `ready when you are.`), subtitle, paired pill CTAs (`Get started` -> `/signup` or `/chat`, `See how it works` -> `#how-it-works`), central head illustration, `339px` cylinder-mapped curved glass cards rendered purely from typed React data (zero `innerHTML` string interpolation), rAF ring rotation outside React re-renders, IntersectionObserver + `document.visibilityState` auto-pause and discreet pause/resume control, two floating side cards, connector lines, circular text badge (`YOUR KNOWLEDGE • CONNECTED —`), overlapping doc-format badge stack (no testimonial avatars or fake customer counts), and corner captions.
- [x] Create `services/wikime-web/components/home/OrbitalGalleryHero.tsx`:
  - Desktop `~1000px` orbital gallery with `~500px` orbit radius, 10 upright counter-rotating `213x120` 16:9 cards across 5 illustrative WikiMe previews (`Document upload`, `Summary review`, `Knowledge library`, `Answer with citations`, `Overlap and conflict review`), central ivory mask (`max-w-[700px]`), copy (`Your personal knowledge workspace`, `Everything you save. Ready to answer.`), actions (`Start your knowledge library` -> `/signup` or `/chat`, `Explore the workflow` -> `#how-it-works`), `"Illustrative workspace previews"` disclosure, discreet pause/resume sync, tablet reduced geometry, static horizontal scroll-snap mobile gallery of all 5 unique previews, and 3-column Workflow strip (`Capture`, `Review`, `Recall`).
- [x] Create `services/wikime-web/components/home/AnimatedPrice.tsx` & `services/wikime-web/components/home/PricingSection.tsx`:
  - `AnimatedPrice`: splits formatted currency string (`$1,000` -> `$800`, `$100` -> `$80`, `$20` -> `$16`) into stable tabular character slots, animates only changed characters vertically + crossfade over `320ms cubic-bezier(0.22, 1, 0.36, 1)` (instant under reduced motion, canceling/updating smoothly on rapid toggles without queue buildup), hides decorative animated layers (`aria-hidden="true"`), and exposes one clean `sr-only` live/complete label (`"$16 per month"`, etc.).
  - `PricingSection`: `Monthly` / `Yearly` (`Save 20%`) segmented pill toggle (`280ms` sliding indicator), `"Illustrative pricing. Plans, limits, and billing are not yet available."` disclosure, equal-height 3-column desktop / 1-column mobile cards (`max-w-[1180px]`, `24px` gap, `28px` radius, `32px`/`24px` padding), aligned price rows (`52–60px` desktop), annual total fade (`180ms`, e.g. `$192 billed yearly`), Pro Plus emphasized border & subtle raised shadow without unsupported `"Most popular"` badge, shared `"WikiMe capabilities"` list, disabled `"Subscriptions coming soon"` button on each card, and active `"Get started with WikiMe"` link to `/signup` (or `/chat` when authenticated).
- [x] Rewire `services/wikime-web/components/home/LandingPage.tsx` with the warm ivory `#fbfaf7` canvas, compact footer (WikiMe branding, section links, account links), `#features`, `#how-it-works`, `#sources`, `#pricing` section landmarks, and readable SSR HTML without JavaScript.

## Phase 3 — Documentation & Test Coverage

- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` with the redesigned marketing components, scoped typography & warm ivory palette, motion timings, local asset paths, illustrative-pricing status (`PROVISIONAL`), and future commercial/legal publication prerequisites.
- [x] Update `services/wikime-web/__tests__/home-capabilities.test.tsx` (preserving its `Auth capabilities gating` suite while updating `LandingPage` assertions) and add dedicated unit tests covering all 6 monthly/yearly prices, 3 annual totals, rapid toggle stability, changed-digit slot behavior, screen-reader labels, zero fake claims, visitor vs authenticated CTAs, and pause/reduced-motion attributes.
- [x] Update homepage assertions in `services/wikime-web/e2e/auth.spec.ts` and add comprehensive Playwright E2E homepage tests (`services/wikime-web/e2e/home-redesign.spec.ts`) covering `375px`, `768px`, `1024px`, `1440px`, short viewport (`1280x620`), 200% zoom/scale readability, zero horizontal overflow, active section navigation, pause/resume toggle, reduced motion, JS-disabled initial HTML, pricing rapid toggles, and visual screenshots for inspection.

## Phase 4 — Verification, Visual Review & Release

- [x] Run `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, and `pnpm test:e2e`.
- [x] Inspect desktop and mobile screenshots of hero, orbital gallery, and pricing cards across Monthly/Yearly states.
- [x] Verify root governance (`diff -u AGENTS.md GEMINI.md`), run `git-commit` skill (timestamps in `SPRINT.md`, checkboxes in `docs/PROGRESS.md`, `GIT.md` -> `docs/history/`, archive `plan_v1_037_homepage_redesign.md`), commit, push to `origin main`, and monitor GitHub Actions until all jobs pass.
