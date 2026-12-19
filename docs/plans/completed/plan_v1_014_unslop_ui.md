# Plan: V1_014 — Unslop & Redesign WikiMe Web UI

## Direction
- **Product:** WikiMe is a personal knowledge memory that captures links, transcripts, and notes and lets you search, reconcile, and recall them with source provenance.
- **Character:** Quiet, archival, exact.
- **World:** Index cards, reading margins, and archival ink — Graphite dark surfaces (`#0F0F10` rail, `#141415` page, `#19191B` cards, `#232325` controls, 8% hairlines) with warm archival amber (`#E09F3E`) as the single restrained accent and `IBM Plex Sans` + `IBM Plex Mono`.
- **Moments:** Expandable source provenance cards in chat responses (`CitationCardsTray`) and side-by-side memory reconciliation diff in `/conflicts`.
- **Signature:** Unified stacked-index `WikiMeMark` across auth and shell, plus `tabular-nums` mono record IDs and `2px` vertical amber accent rules on active/matched records.

---

## Phase 1: Shared Foundation & Design Tokens
- [x] Update `services/wikime-web/app/globals.css` with Graphite dark ramp, archival amber accent (`#E09F3E`), semantic green/red (`#4CC38A`, `#E5484D`), hairlines (`rgba(237, 237, 237, 0.08)`), 4px spacing tokens, and `cubic-bezier(0.22, 1, 0.36, 1)` motion tokens.
- [x] Update `services/wikime-web/app/layout.tsx` to load `IBM Plex Sans` and `IBM Plex Mono` via `next/font/google` and apply base background/text roles (`#141415`, `#EDEDED`).
- [x] Create `services/wikime-web/components/brand/WikiMeMark.tsx` (flat geometric stacked-index mark, single solid stroke/fill) and align `services/wikime-web/providers/AuthGuard.tsx` and `services/wikime-web/app/not-found.tsx`.

## Phase 2: Parallel 9-Pass Redesign (6 Subagents)
- [x] Subagent 1 (Auth & Navigation Shell): Redesign `app/(auth)/layout.tsx`, `components/auth/LoginForm.tsx`, `components/layout/AppShell.tsx`, `components/layout/Sidebar.tsx`, `components/layout/TopActions.tsx`, and `components/layout/UserAvatar.tsx` (keep all auth test selectors and validation copy intact).
- [x] Subagent 2 (Chat Workspace & Composer): Redesign `app/(dashboard)/chat/page.tsx`, `components/chat/Greeting.tsx`, `components/chat/ChatComposer.tsx`, and `components/chat/ChatMessageList.tsx`.
- [x] Subagent 3 (Chat Messages, Citations & Typography): Redesign `components/chat/ChatMessage.tsx`, `components/chat/StreamingMessage.tsx`, `components/chat/CitationCardsTray.tsx`, `components/typography/RichContent.tsx`, and `components/typography/CodeBlock.tsx`.
- [x] Subagent 4 (Global Overlays & Quick Capture): Redesign `components/capture/QuickCaptureBar.tsx`, `components/panels/SearchModal.tsx`, `components/panels/HistoryDrawer.tsx`, and `components/panels/LibraryDrawer.tsx`.
- [x] Subagent 5 (Dead-Letter Triage): Redesign `components/triage/TriageDashboard.tsx`, `components/triage/TriageItemRow.tsx`, and `components/triage/ManualPasteModal.tsx`.
- [x] Subagent 6 (Conflict Reconciliation): Redesign `components/conflict/ConflictResolutionDrawer.tsx`.

## Phase 3: Verification & Visual Audit
- [x] Run `pnpm --dir services/wikime-web lint`, `typecheck`, `test`, and `build` and verify all pass.
- [x] Capture and visually inspect desktop (`1440x900`) and mobile (`390x844`) Playwright screenshots of `/login`, `/chat`, `/triage`, `/conflicts` against the `/unslop` checklist; fix any remaining discrepancies.
- [x] Mark all checkboxes complete in `plan_v1_014_unslop_ui.md` and `SPRINT.md` and report changes per pass.
