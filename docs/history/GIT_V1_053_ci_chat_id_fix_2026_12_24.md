# [V1_053] Fix `useChatStream` Preserving 32-hex `chatId` on Events Without `chat_id`

## Changes Summary
- Updated all 3 `setConversationId` call sites in `services/wikime-web/hooks/useChatStream.ts` (`handleTrailingDoneMetadata`, `conversation`, and `done`) so `explicitChatId` is passed only when `chat_id` is a valid 32-hex string; otherwise `undefined` is passed so `chatStore.setConversationId` preserves the existing `chatId` instead of overwriting it with `toChatRouteId(conversation_id)`.
- On the `conversation` event, resolved the target `/chat/<chatId>` route using `explicitChatId ?? useChatStore.getState().chatId ?? toChatRouteId(nextConversationId)`.
- Resolves the sole failing test in CI run `51621569729` (`e2e/chat-message-lifecycle.spec.ts:162`, pre-EOF Turn 2).

## Files Touched / Created
- `services/wikime-web/hooks/useChatStream.ts`
- `docs/history/GIT_V1_053_ci_chat_id_fix_2026_12_24.md`

## Verification
- `CI=true pnpm exec playwright test e2e/chat-message-lifecycle.spec.ts --reporter=list`: `10 passed (23.7s)` (rebuilt `.next/standalone/server.js` prior to run).
- `npx vitest run __tests__/chat-message-lifecycle.test.tsx __tests__/chat-rag.test.tsx`: `2 passed (2)`, `30 passed (30)`.
- `pnpm format:check`, `pnpm lint` (`0` errors, `1` pre-existing warning), `pnpm typecheck`: passed.
