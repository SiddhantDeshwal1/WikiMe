# Implementation Plan — V1_035: Chat Composer, Attachment Previews, Planetary Horizon BG & Thinking-Phase UI

- **Task ID:** `V1_035`
- **Assignee:** `@siddhantdeshwal1`
- **Started:** `2026-12-11 22:07:30`
- **Finished:** `2026-12-11 22:28:39`

## Phase 0 — Register and Baseline

- [x] Register `V1_035` in `docs/PROGRESS.md` and add alongside active `V1_033` in `SPRINT.md`
- [x] Create `plan_v1_035_chat_composer_thought_chain.md` in repo root
- [x] Capture baseline desktop (`1440x900`) and mobile (`375x812`) screenshots and verify upload entry points / attachment behavior

## Phase 1 — Composer Layout & Chat Background

- [x] Set `640px` / `960px` width targets in `PromptInput` and embedded `GlyphMoundVoiceInput` with mobile and sidebar clamping
- [x] Remove `ModeSwitcher` rows from both chat layouts (`app/(dashboard)/chat/page.tsx`) and remove `Explore` button from `Hero.tsx` (removing dead `ModeSwitcher.tsx`)
- [x] Guard `ChatComposer.tsx` so persisted `upload` / `capture` mode cannot hijack chat prompts while preserving `/upload` slash command
- [x] Replace flat `.gx-glow` / `--gx-canvas` with obsidian `#030308` base void + `PlanetaryHorizonBg` (`#2E1F82` -> `#857DFF` crest -> `#0A081C` core, seamless across empty & active chat)

## Phase 2 — Attachments

- [x] Increase thumbnails to `96 x 96px` (`size-24`) with `12px` radius, `8px` spacing, and separate sibling preview/remove buttons (`24px` desktop / `32px` coarse touch)
- [x] Move attachments into the independent `z-0` tray (`bottom: -8px`, `left/right: 20px`, `120px` height) sliding behind the `z-10` input card with `35ms` stagger and `400ms` spring
- [x] Implement retained exit animation on final attachment removal and delayed `URL.revokeObjectURL` after transition completion
- [x] Implement full `opening -> open -> closing -> unmounted` FLIP `AttachmentGalleryModal` lifecycle (natural aspect ratio, live thumbnail re-measure on close, Prev/Next active tracking, viewport resize recalc, Escape/backdrop/focus trap/restoration, stale-thumbnail fade fallback, reduced motion)
- [x] Align `DocumentAttachmentTile` and `IngestReviewCard.tsx` source tiles, and preserve attachments/draft if `onSubmit` returns `false`

## Phase 3 — Thinking Indicator (`ThoughtChain`)

- [x] Build reusable `Collapsible`, `Badge`, `ShimmerText`, and `ThoughtChain` (`ThoughtChainStep`, `ThoughtChainTrigger`, `ThoughtChainContent`, `ThoughtChainItem`) primitives with CSS animations & `prefers-reduced-motion` support
- [x] Emit optional machine-readable `stage` (`retrieving`, `generating`) on `wikime-ai` SSE `status` events (`app/rag/pipeline.py`) keeping `message` backward-compatible
- [x] Track monotonic `thinkingStage` in `useChatStream.ts` (`preparing` on submit -> `retrieving` -> `generating` -> clean reset on first token / `no_answer` / `error` / abort / loadConversation)
- [x] Render `ThoughtChain` inside `StreamingMessage.tsx` via `ChatMessageList.tsx` with user-controlled disclosure, `180ms` smooth collapse on first token without delaying streaming text, and unknown-status fallback

## Phase 4 — Verification & Documentation

- [x] Update `services/wikime-web/docs/FRONTEND_DESIGN.md`, unit tests (`chat-composer.test.tsx`, `chat-rag.test.tsx`, `thought-chain.test.tsx`), `test_rag_pipeline.py`, and Playwright (`motion.spec.ts`, `knowledge.spec.ts`)
- [x] Run `format:check`, `lint`, `typecheck`, `vitest`, `pytest`, `next build`, and `playwright test`
- [x] Capture and visually inspect post-change desktop (`1440x900`) & mobile (`375x812`) screenshots and intermediate motion checks
- [x] Complete `git-commit` workflow, push to `origin main`, and watch GitHub Actions until all workflows pass
