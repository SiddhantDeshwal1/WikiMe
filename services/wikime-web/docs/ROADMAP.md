# Implementation Roadmap: `wikime-web`

## Approved text accuracy roadmap (implementation pending)

The [canonical design](../../../docs/architecture/text-knowledge-design.md) and [prompt catalog](../../../docs/architecture/text-knowledge-prompts.md) supersede older target assumptions. Implement sequentially: baseline evaluation and correctness repairs; source provenance/verified assertions/correction and merge semantics; contextual hybrid retrieval and query planning; evidence sufficiency and pre-display verification; separate-generation backfill and gated rollout. No new runtime task is completed by this documentation update.

Historical service milestones below must be read against the [master task registry](../../../docs/PROGRESS.md). V1_026–V1_032 are recorded complete there; older unchecked service checklists are historical detail, not evidence that the approved accuracy redesign has shipped. Future runtime work must be registered before execution.

This roadmap tracks the client web application deliverables for `wikime-web`, aligned with `V1_026`–`V1_032`.

---

## 1. Completed UI Foundation (`V1_002`–`V1_024`)

- [x] Next.js 15 App Router + React 19 + Tailwind CSS v4 + Shadcn/UI primitives.
- [x] Archival Graphite & `--gx-*` dashboard shell, public `/` landing page, `/login`, `/signup` (6-slot OTP), `/auth/callback`, and Connected Accounts modal.
- [x] Shared dependency-free interaction motion (`MotionDialog`, `Collapse`, `useCanvasMotion`, reduced motion support).

---

## 2. Phase 7 (`V1_031`): Fresh Workspace, Unified Upload/Review, Streaming & Fixture Removal

- [ ] **Remove All Production Fixture Imports**:
  - Remove `mockAiStream`, `mockHistory`, `MOCK_*`, and `INITIAL_MOCK_*` from production bundles.
  - Wire `LibraryDrawer`, `SearchModal`, `HistoryDrawer`, `Sidebar`, `/conflicts`, and `/triage` to live authenticated endpoints (`/api/v1/memories`, `/api/v1/search`, `/api/v1/conversations`, `/api/v1/conflicts`, `/api/v1/dead-reports`) with honest empty states.
  - Clear TanStack Query and chat/draft caches on logout or workspace switch.
- [ ] **Unified `/upload` Command, Upload Mode & `QuickCaptureBar`**:
  - Enforce strict `/upload` leading command boundary check and display helpful guidance for unknown `/cmd` inputs.
  - Support multi-file selection (`.txt`, `.md`, `.pdf`, `.docx`; `<= 5` files, `<= 10 MiB`/file, `<= 25 MiB` total) and pasted text via `POST /api/v1/ingest` (`202 Accepted`, `"Upload received—processing."`).
  - Retain draft text and selected files on upload failure (`4xx`/`5xx`).
- [ ] **Persistent `IngestReviewCard` & Conflict Reconciliation**:
  - Visibility-aware 2-second polling (`GET /api/v1/ingest/{ingest_id}`) across `QUEUED -> EXTRACTING -> ANALYZING -> AWAITING_REVIEW -> INDEXING -> INDEXED` (`"Saved and searchable"`).
  - Editable `title` & `summary` (`PATCH /api/v1/ingest/{ingest_id}` with `review_revision` concurrency handling).
  - Surface non-blocking similarity warnings (`0.80..0.90`) and mandatory conflict resolution actions (`>=0.90` / exact hash duplicate: `KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE` returning to `AWAITING_REVIEW`, `DISCARD_NEW`).
  - Support `Retry` (`POST /retry`) and `Discard` (`POST /discard`) on failed or unwanted drafts.
- [ ] **Grounded `useChatStream` SSE Client**:
  - Consume `POST /api/v1/chat` (`status`, `token`, `citation`, `no_answer`, `error`, `done`).
  - Support **Stop generation** (`AbortController`), suppress duplicate auto-retries, batch tokens via `requestAnimationFrame`, and render `"Nothing found in your saved knowledge."` when unsupported.
- [ ] **Quality & Test Gates**:
  - Pass `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, and `pnpm test:e2e`.
