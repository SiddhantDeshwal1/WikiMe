# Plan: V1_018 — Unslop & Clean Redesign of WikiMe Web UI

## Direction
- **Product.** WikiMe saves links, notes, and transcripts into one personal index so you can resolve conflicts and recall answers with source citations.
- **Character.** Quiet, archival, exact.
- **World.** Index cards, reading margins, and archival ink — Graphite neutral dark surfaces (`#0f0f10` rail, `#141415` page, `#19191b` card, `#232325` raised, `#2b2b2e` hover, `rgba(237, 237, 237, 0.08)` hairlines), off-white primary buttons (`#ededed` fill / `#141415` ink), and one restrained archival cobalt accent (`#6e9ef8` ink / `#4b83f2` rule) reserved for selection, active vertical rules, citation ranks, and focus rings.
- **Moments.** On `/`, a calm editorial hero with a coded workspace preview showing a real recalled answer and source provenance card (`MEM-0142`); inside `/chat` and `/conflicts`, expandable source provenance cards and side-by-side memory reconciliation.
- **Signature.** `WikiMeMark` stacked-index glyph, `tabular-nums` mono record IDs, and a `2px` vertical accent rule on active navigation, selected search results, and matched/incoming records.

---

## Phase 1: Registration & Shared Design Tokens
- [x] Register `V1_018` in `docs/PROGRESS.md`, initialize `SPRINT.md`, and author `plan_v1_018_unslop_ui.md`
- [x] Update `services/wikime-web/app/globals.css` with Archival Graphite tokens, off-white primary CTA tokens (`--btn-primary-bg`, `--btn-primary-ink`), semantic negative text token (`--semantic-negative-text`), `--ease-out` / duration tokens, and `min-height: 100%` body scroll fix
- [x] Update `services/wikime-web/app/layout.tsx`, `services/wikime-web/app/not-found.tsx`, `services/wikime-web/providers/AuthGuard.tsx`, and `services/wikime-web/lib/constants.ts` (`PALETTE`) to consume the unified tokens

## Phase 2: Parallel 9-Pass Redesign (7 Subagents)
- [x] Subagent 1 (Public Home `/` — `app/page.tsx`, `components/home/LandingPage.tsx`): Quiet header (text link `Sign in`, single primary CTA), remove hero pill & stacked bullets, remove uppercase tracking & weight `600`, replace truncated telemetry preview with crisp coded WikiMe recall+citation window, replace double 3-card icon-box grids with unified hairline workflow strip and asymmetric capabilities list
- [x] Subagent 2 (Auth Flows — `app/(auth)/layout.tsx`, `components/auth/{LoginForm,SignupFlow,OtpVerificationForm,SocialAuthButtons}.tsx`, `app/(auth)/auth/callback/page.tsx`): Remove pill badges, duplicate card marks, trailing button arrows, loading `...` ellipses, hardcoded `#FCA5A5`, and mixed `1.75` icon strokes; adopt off-white primary actions and strict 4px/nested-radius scale
- [x] Subagent 3 (App Shell & Account Modal — `components/layout/{AppShell,Sidebar,TopActions,UserAvatar}.tsx`, `components/auth/ConnectedAccountsModal.tsx`): `240px` sidebar with `36px` rows and quiet mono counts, continuous desktop canvas header, `12px` floor, remove modal drop shadow and hardcoded `#FCA5A5`
- [x] Subagent 4 (Chat Workspace & Citations — `app/(dashboard)/chat/page.tsx`, `components/chat/{Greeting,ChatComposer,ChatMessageList,ChatMessage,StreamingMessage,CitationCardsTray}.tsx`, `lib/mockAiStream.ts`): Fix `ChatComposer` nested radius (`16 - 8 = 8`), remove non-functional toast-only composer buttons, replace `E = mc^2` mock math with plausible cosine similarity RAG data, align `12px` floor and `2px` accent signature
- [x] Subagent 5 (Rich Markdown & Code — `components/typography/{RichContent,CodeBlock}.tsx`): Remove all leftover `#E09F3E` amber and legacy hexes, remove `italic` from code comments, unify CSS token styling
- [x] Subagent 6 (Global Overlays — `components/capture/QuickCaptureBar.tsx`, `components/panels/{SearchModal,HistoryDrawer,LibraryDrawer}.tsx`): Unify modal/drawer surfaces, remove duplicate `New chat` slab in `HistoryDrawer`, replace pill-bordered category/tag chips with quiet mono metadata, enforce `12px` floor and `4px` spacing
- [x] Subagent 7 (Operational Triage & Conflicts — `components/triage/{TriageDashboard,TriageItemRow,ManualPasteModal}.tsx`, `components/conflict/ConflictResolutionDrawer.tsx`): Remove blue stat card coloring and pill badges in Triage, remove decorative `Wrench` icon, consolidate blue competition in Conflicts to the `2px` left rule signature and off-white primary CTA

## Phase 3: Documentation, Tests & Verification
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md`, `services/wikime-web/__tests__/home-capabilities.test.tsx`, and `services/wikime-web/e2e/auth.spec.ts` to match the updated design tokens and clean copy
- [x] Run `pnpm --dir services/wikime-web format`, `format:check`, `lint`, `typecheck`, `test`, `build`, and `test:e2e`
- [x] Capture and inspect desktop (`1440x900`) and mobile (`390x844`) Playwright screenshots of `/`, `/login`, `/signup`, `/chat`, `/triage`, and `/conflicts` against the `/unslop` checklist

## Phase 4: Multi-Commit, Archiving & Push
- [x] Mark all checkpoints complete in `plan_v1_018_unslop_ui.md`, `docs/PROGRESS.md`, and `SPRINT.md` (with `Finished:` timestamp)
- [x] Create multiple scoped `GENAI=YES ...: [V1_018]` commits following `git-commit` skill, archive plan & `GIT_V1_018.md` into `docs/history/`, and push to `origin main`
