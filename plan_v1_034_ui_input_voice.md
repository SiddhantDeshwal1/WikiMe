# Plan: `V1_034` — Spring-Animated `PromptInput` & Inline `GlyphMoundVoiceInput` UI

## Phase 0: Governance & Sprint Setup
- [x] Register `V1_034` in `docs/PROGRESS.md`
- [x] Add `V1_034` alongside `V1_033` in root `SPRINT.md`
- [x] Create `plan_v1_034_ui_input_voice.md`

## Phase 1: Parallel Subagent Implementation (Core UI & Styling)
- [x] Subagent 1: Install `tw-animate-css` in `services/wikime-web`, update `app/globals.css` (`@import "tw-animate-css"`, `@theme inline`, `#0b0b0b`/`#f4f4f4` shadcn tokens), and update `vitest.setup.ts` with observer/canvas/matchMedia polyfills
- [x] Subagent 2: Create `services/wikime-web/components/ui/ai-chat-input.tsx` (`PromptInput`, `320px -> 480px`, model dropdown, effort bars, image attachments + FLIP gallery modal, URL cleanup fix, streaming stop + inline voice morph hook)
- [x] Subagent 3: Create `services/wikime-web/components/ui/glyph-mound-voice-input.tsx` (`GlyphMoundVoiceInput` canvas glyph/dot mound, real Web Speech API + `AnalyserNode` audio levels with graceful fallback, inline `embedded` card mode)

## Phase 2: Integration, Tests & Documentation
- [x] Integrate `PromptInput` + inline `GlyphMoundVoiceInput` morph in `services/wikime-web/components/chat/ChatComposer.tsx` and align `app/(dashboard)/chat/page.tsx`
- [x] Update `services/wikime-web/__tests__/chat-composer.test.tsx` and `services/wikime-web/e2e/knowledge.spec.ts` (and verify `motion.spec.ts`)
- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md` with new `components/ui/` specs

## Phase 3: Verification Gates
- [x] `pnpm --dir services/wikime-web format:check`
- [x] `pnpm --dir services/wikime-web lint`
- [x] `pnpm --dir services/wikime-web typecheck`
- [x] `pnpm --dir services/wikime-web test`
- [x] `pnpm --dir services/wikime-web build`
- [x] `CI=true pnpm --dir services/wikime-web test:e2e`
- [x] Root governance & infra checks (`diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`)

## Phase 4: Git Commit, Push & CI Watch
- [x] Update `docs/PROGRESS.md` and `SPRINT.md` (`Finished` timestamp), run `git-commit` workflow (`GIT.md`, `GENAI=YES`, archive to `docs/history/`), push to `origin main`, and watch CI workflows until all tests pass
