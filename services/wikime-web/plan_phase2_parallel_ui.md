# Implementation Plan: Full Functional UI Implementation (Parallel Subagents)

- **Task**: `V1_002 - Project Scaffold & Full Functional UI Implementation`
- **Assignee**: `@siddhantdeshwal1`
- **Started**: `2026-11-22 23:05:00`

---

## Subagent Work Breakdown (Non-Overlapping Domains)

### Agent 1: Stores, DTOs & Constants
- [x] `lib/dtos.ts`: Complete TypeScript interfaces for all DTOs (SharePayload, ManualNote, ChatQuery, Citation, Conflict, DeadReport)
- [x] `lib/constants.ts`: API endpoints, mock sessions, initial state constants
- [x] `stores/uiStore.ts`: Drawers state, modals, incognito mode, think toggle
- [x] `stores/authStore.ts`: In-memory JWT, session_id, user profile ("Man37" / "SD")
- [x] `stores/chatStore.ts`: Active turns, streaming buffer, citation tray, reset action

### Agent 2: Providers & Layout Shell
- [x] `providers/QueryProvider.tsx`: TanStack QueryClient wrapper with devtools
- [x] `providers/ThemeProvider.tsx`: next-themes dark mode provider
- [x] `providers/AuthGuard.tsx`: Route protection & redirection to /login
- [x] `components/layout/AppShell.tsx`: Root responsive grid (80px rail + workspace)
- [x] `components/layout/TopActions.tsx`: Sparkles Upgrade action (#63A8F8) + Incognito toggle (#A6A6A6)
- [x] `components/layout/UserAvatar.tsx`: 36px circular avatar (#7F8C8D) with white "SD" and popover

### Agent 3: Navigation Rail & Sidebar
- [x] `components/layout/Sidebar.tsx`: Fixed 80px rail, 1px #1A1A1A border, 28px logo, 52px #1B1B1B New Chat button, nav icons (Search, History, Library), bottom avatar

### Agent 4: Auth & Onboarding UI
- [x] `app/(auth)/layout.tsx`: Centered monochromatic card layout
- [x] `app/(auth)/login/page.tsx`: Route entry
- [x] `components/auth/LoginForm.tsx`: Email/password inputs, validation, "Continue as Guest" dev bypass
- [x] `app/(auth)/register/page.tsx`: Registration route
- [x] `components/auth/RegisterForm.tsx`: Registration form with validation

### Agent 5: Core Chat Landing & Composer
- [x] `components/chat/Greeting.tsx`: Monospaced "Hey, Man37. Ready to dive in?", centered at x=1000px, y≈405px
- [x] `components/chat/ChatComposer.tsx`: 1140px pill container, Plus icon, transparent input, Think toggle, Mic button, 54px green (#48A04C) voice button
- [x] `app/page.tsx` & `app/(dashboard)/chat/page.tsx`: Empty greeting vs active chat transition

### Agent 6: Chat Streaming & Rich Typography
- [x] `lib/mockAiStream.ts`: Realistic SSE token generator with formatting and citations
- [x] `components/chat/ChatMessageList.tsx`: Auto-scrolling chat history list
- [x] `components/chat/ChatMessage.tsx`: User and assistant message bubbles
- [x] `components/chat/StreamingMessage.tsx`: In-flight token streaming with blinking cursor
- [x] `components/chat/CitationCardsTray.tsx`: Collapsible citation pills
- [x] `components/typography/RichContent.tsx`: react-markdown + KaTeX + Shiki pipeline
- [x] `components/typography/CodeBlock.tsx`: Syntax highlighted code fence with 1-click copy

### Agent 7: Interactive Drawers & Modals
- [x] `components/panels/HistoryDrawer.tsx`: Slide-out conversation history list
- [x] `components/panels/SearchModal.tsx`: Cmd+K search dialog
- [x] `components/panels/LibraryDrawer.tsx`: Saved knowledge entities panel

### Agent 8: Secondary Views & Quick Capture
- [x] `components/triage/TriageDashboard.tsx`, `TriageItemRow.tsx`, `ManualPasteModal.tsx`, `app/(dashboard)/triage/page.tsx`
- [x] `components/conflict/ConflictResolutionDrawer.tsx`, `app/(dashboard)/conflicts/page.tsx`
- [x] `components/capture/QuickCaptureBar.tsx`: Sub-200ms capture omnibar with URL classifier & Sonner toast

---

## Final Verification
- [x] `pnpm tsc --noEmit` exits with 0 errors
- [x] `pnpm build` generates all static and dynamic routes cleanly
- [x] Standalone Docker execution verification (all routes serving HTTP 200)
