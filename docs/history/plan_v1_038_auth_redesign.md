# Implementation Plan — `V1_038` Authentication Redesign (Phase 2)

- **Task ID:** `V1_038`
- **Author/Assignee:** @siddhantdeshwal1
- **Scope:** Shared black `#000000` dot-matrix authentication shell, `#121212` compact `400px` card, scoped `Inter` typography, Canvas 2D dot field + vignette + CSS fallback, and restyled `/login`, `/signup`, OTP verification, `SocialAuthButtons`, and `/auth/callback` flows with zero backend/contract changes.

---

## Phase 0 — Register and Establish Baseline
- [x] Register `V1_038` in `docs/PROGRESS.md`
- [x] Add `V1_038` alongside active `V1_033` in `SPRINT.md`
- [x] Create phased checklist `plan_v1_038_auth_redesign.md`

## Phase 1 — Shared Visual Shell, Typography & Dot-Matrix Canvas
- [x] Add `services/wikime-web/components/auth/fonts.ts` loading local `Inter` (`--font-auth-sans`) via `next/font/local`
- [x] Add `.wm-auth` scoping, `.wm-auth-dot-fallback`, card/content/step entrance keyframes (`320ms` card, `180ms` content, `220ms` step/height transition), and `prefers-reduced-motion: reduce` overrides in `services/wikime-web/app/globals.css`
- [x] Build `services/wikime-web/components/auth/AuthDotBackground.tsx` (Canvas 2D grid matching reference dot spacing/size/opacity/outward intro/slow twinkle, DPR<=2, 30fps cap, zero React state updates in loop, hidden-tab pause, cleanup, static reduced-motion draw, CSS dot fallback, `aria-hidden` + `pointer-events-none`)
- [x] Build `services/wikime-web/components/auth/AuthCard.tsx` (`max-w-[400px]`, `#121212`, `#222222` border, `12px` radius, `32px`/`24px` padding, `44px` `WikiMeMark` logo circle, `AuthStepHeight` 220ms height transition wrapper, shared `#000`/`#333`/`6px`/`min-h-[44px]` input & `#ededed`/bordered button styles, and `Back to WikiMe` footer link)
- [x] Update `services/wikime-web/app/(auth)/layout.tsx` to keep `AuthDotBackground` mounted across `/login` and `/signup`, apply scoped `Inter` + `#000000` canvas, and preserve `min-h-[100svh]` scrollability on short screens/mobile keyboards

## Phase 2 — Login, Signup, Verification, Social Providers & Callback
- [x] Restyle `services/wikime-web/components/auth/SocialAuthButtons.tsx` (`min-h-[44px]`, transparent surface, `#333333` border, `6px` radius, conditional divider above buttons only when providers are enabled, Google capability gating preserved, no fake Apple/GitHub controls)
- [x] Restyle `services/wikime-web/components/auth/LoginForm.tsx` (`Welcome back to WikiMe` / `Sign in to your personal knowledge workspace.`, exact vertical order with provider actions below form, first-invalid-field focus management, preserved password visibility toggle & error/lockout/rate-limit handling)
- [x] Restyle `services/wikime-web/components/auth/SignupFlow.tsx` (`Create your WikiMe account` / `Start saving knowledge you can return to.`, `Sending verification code` pending label, first-invalid-field focus management, disabled-signup status, duplicate-email recovery, and `220ms` step transition into OTP verification)
- [x] Restyle `services/wikime-web/components/auth/OtpVerificationForm.tsx` (`Check your email` / `Enter the verification code sent to your email address.`, `>=44px` 6-slot OTP grid & buttons, preserved resend cooldown, error states, and `Back to WikiMe` footer)
- [x] Restyle `services/wikime-web/app/(auth)/auth/callback/page.tsx` with `AuthCard`, `AuthCardLogo`, `#ededed`/`#333` actions, and `AuthCardFooter`, preserving OAuth code exchange and `email_collision` recovery links

## Phase 3 — Documentation, Tests, Visual Inspection & CI Verification
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` with Section `12. Authentication Shell Redesign (V1_038)` and document the full-page authentication exception to `ModalCard`
- [x] Add `services/wikime-web/__tests__/auth-shell.test.tsx` and update `login.test.tsx`, `signup-otp.test.tsx`, and `e2e/auth.spec.ts` (including layout geometry, `>=44px` controls, persistent background navigation, `375x560` short viewport, reduced motion, canvas fallback, keyboard & focus-on-invalid checks)
- [x] Visually inspect desktop and mobile screenshots of `/login`, `/signup`, and OTP verification in a real browser
- [x] Run `format:check`, `lint`, `typecheck`, `vitest`, `build`, `playwright`, and root governance checks (`diff -u AGENTS.md GEMINI.md`)
- [x] Complete `git-commit` workflow (timestamps, `GIT.md` summary, archiving `plan_*.md` & `GIT.md` to `docs/history/`), push to `origin main`, and watch GitHub Actions until all jobs pass
