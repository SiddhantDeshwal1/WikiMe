# Frontend Technical Design & Architecture Specification: `wikime-web`

## Approved text knowledge accuracy UX — pending implementation

The [approved target design](../../../docs/architecture/text-knowledge-design.md) adds assertion/source inspection and explicit factual corrections while retaining review-before-index for every note. Conflicting notes remain visible with dates and attribution until explicitly resolved. Chat supports concise clarification and status stages for understanding, retrieving, checking evidence, generating, and verifying. After full-answer verification, text is delivered progressively through existing SSE events; draft answer text is never shown. Citation cards link verified claims to original source spans. Keep temporary-chat behavior and distinguish provider errors from missing knowledge. **The UI specification below describes the current baseline; these additions are planned, not delivered by this documentation update.**

> **Document Type:** Technical Design Document (TDD) & Architectural Specification  
> **Target Audience:** Principal Engineers, Frontend Engineers, DevOps Engineers  
> **Status:** Approved / Active Specification  
> **Master Phase:** `PHASE_07: Client Web App & Presentation Edge` (`STEP_07_01` through `STEP_07_07`)

---

## 1. System Mission & Core Requirements

`wikime-web` is the presentation edge and primary human interaction client for **WikiMe (E-Brain)** — an autonomous, proactive second-brain knowledge management and conversational recall platform.

The web client operates strictly as an ergonomic, responsive user layer. It delegates all compute-intensive operations (scraping, transcriptions, LLM inference, embedding generation, vector indexing) to backend services through the central WikiMe API Gateway.

### Core Functional Capabilities:
1. **Bounded Upload & Review-Before-Index (`/upload`, `QuickCaptureBar`, `IngestReviewCard`)**: Multi-file upload (`.txt`, `.md`, `.pdf`, `.docx`; up to 5 files, 10 MiB/file, 25 MiB total) and pasted text returning `202 Accepted` (`"Upload received—processing."`), tracking `QUEUED -> EXTRACTING -> ANALYZING -> AWAITING_REVIEW -> INDEXING -> INDEXED` (`"Saved and searchable"`), and retaining draft input on upload failure.
2. **Grounded Conversational Recall (`ChatStreamView` & `useChatStream`)**: Server-Sent Events (SSE) streaming (`status`, `token`, `citation`, `no_answer`, `error`, `done`) with `requestAnimationFrame` token batching, Stop generation (`AbortController`), no duplicate auto-retries, expandable verified citations, and strict negative grounding (`"Nothing found in your saved knowledge."`).
3. **Rich Typography & Mathematical Formula Rendering**: High-fidelity CommonMark/GFM markdown rendering, LaTeX mathematical expressions (inline and display matrices via KaTeX), and syntax-highlighted code fences with dual-theme support and 1-click copy.
4. **Overlap Warnings & Conflict Reconciliation (`IngestReviewCard`, `ConflictResolutionDrawer`, `/conflicts`)**: Surfaces non-blocking similarity warnings (`0.80..0.90`) and mandatory conflict comparisons (`>=0.90` or exact normalized hash duplicate) with 4 resolution actions (`KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE`, `DISCARD_NEW`). *(v1 limitation: semantic contradictions below `0.90` embedding similarity may be missed.)*
5. **Live Library, Search, History & Failed Extraction Triage (`/triage`)**: All drawers and pages read exclusively from authenticated APIs (`/api/v1/memories`, `/api/v1/search`, `/api/v1/conversations`, `/api/v1/conflicts`, `/api/v1/dead-reports`) with zero production mock fixtures and honest empty states.
6. **Client Authentication & Multi-Tenant Session Management (`BrowserAuthStore`)**: In-memory JWT storage, HttpOnly refresh cookies, workspace routing (`X-Workspace-Id`, `X-Org-Id`), and complete TanStack Query/chat cache clearing on logout or workspace change.

---

## 2. Technology Stack & Architectural Decision Records (ADRs)

### 2.1 Technology Decision Matrix

| Layer | Selected Technology | Version | Rationale & Why Alternatives Were Rejected |
| :--- | :--- | :--- | :--- |
| **Framework** | **Next.js (App Router)** | 15.x / React 19 | Industry-standard React ecosystem, superior Server-Side Rendering (SSR) for static/typography shells, built-in standalone Docker output, excellent route group isolation. *Rejected SvelteKit/Remix due to narrower community ecosystem and third-party library availability.* |
| **Styling Engine** | **Tailwind CSS + `tw-animate-css`** | v4.x | CSS-first configuration using `@theme inline`, native color tokens, `tw-animate-css` entry utilities (`.animate-in`), zero build-step overhead, and no `tailwind.config.js`. |
| **UI Primitives** | **Radix UI** | Latest | Unstyled, fully accessible (WAI-ARIA compliant) headless primitives for dialogs, sheets, tooltips, and dropdowns. |
| **Component System**| **Shadcn/UI Tokens & Custom UI Primitives** | Latest | Owned interactive UI primitives in `components/ui/` (`PromptInput`, `GlyphMoundVoiceInput`, `ThoughtChain`, `Collapsible`, `Badge`, `ShimmerText`) backed by `#0b0b0b`/`#f4f4f4` shadcn CSS variables in `app/globals.css`. |
| **Theming** | **next-themes** | Latest | Zero-flash (no FOUC) dark/light mode switching via class attribute toggling on `<html>`. Dark-first default. |
| **Icons** | **Lucide React** | Latest | Lightweight, tree-shakeable SVG icons. |
| **Server State** | **TanStack Query** | v5.x | Automatic caching, background refetching, query deduplication, and optimistic updates for REST endpoints. |
| **Client/Stream State**| **Zustand** | v5.x | Minimal footprint, React 19 concurrent-safe (`useSyncExternalStore`), ideal for high-frequency SSE token chunk appending. *Rejected legacy Redux for excessive boilerplate.* |
| **SSE Streaming** | **`@microsoft/fetch-event-source`** | Latest | Native browser `EventSource` cannot send custom `Authorization: Bearer <token>` or workspace context headers. This library wraps `fetch` to enable full header control, POST SSE requests, and robust retry handling. |
| **Markdown** | **`react-markdown` + `remark-gfm`** | Latest | Standard CommonMark + GitHub Flavored Markdown (tables, task checklists, strikethrough). |
| **LaTeX Mathematics**| **KaTeX (`rehype-katex`)** | Latest | 70% smaller bundle size than MathJax, synchronous parsing, zero layout shift, fully SSR-compatible. Covers 95% of math/physics notations. |
| **Syntax Highlighting**| **Shiki (`rehype-shiki`)** | Latest | High-fidelity TextMate grammar highlighting with dual light/dark themes rendered at compile/stream time. |
| **Toast Notifications**| **Sonner** | Latest | High-performance toast manager executing in `< 2ms`, ensuring sub-200ms optimistic capture response. |
| **Package Manager** | **pnpm** | 12.x / Latest | Fast, disk-efficient content-addressable storage, strict dependency tree preventing phantom imports. |
| **Deployment** | **Rootless Podman (Standalone)** | Node 22 Alpine | Next.js `output: 'standalone'` bundle deployed on `alpha-home-01` behind Caddy TLS reverse proxy |

---

## 3. Communication Architecture & Protocol Boundaries

### 3.1 Network Topology & Protocol Matrix

```mermaid
graph TD
    subgraph Browser ["Client Presentation Layer (wikime-web)"]
        BrowserUI["Next.js 15 Client Layer"]
        AuthStore["BrowserAuthStore (Zustand: In-Memory JWT)"]
        Omnibar["QuickCaptureBar (< 200ms)"]
        ChatSSE["ChatStreamView (SSE Consumer)"]
        Conflicts["ConflictResolutionDrawer"]
        Triage["TriageDashboard"]
    end

    subgraph VPS ["alpha-home-01 Container Host"]
        ReverseProxy["Caddy TLS Reverse Proxy"]
        WebDocker["wikime-web Container (127.0.0.1:3001 -> :3000)<br/>Node 22 Standalone"]
        GatewayDocker["wikime-backend Container (127.0.0.1:8100 -> :8000)<br/>/api/v1/*"]
    end

    subgraph InternalMesh ["Internal Backend & AI Services (wikime-net)"]
        AIService["wikime-ai (:8080, Internal HTTP)<br/>Nemotron 3.5 Direct Adapter"]
        KnowledgeWorker["wikime-knowledge-worker<br/>PG SKIP LOCKED + Subprocess Extractors"]
        DataStores[("wikime-postgres & wikime-qdrant (2,048-dim)")]
    end

    BrowserUI -->|"HTTPS (Port 443)"| ReverseProxy
    ReverseProxy -->|"Proxy /"| WebDocker
    ReverseProxy -->|"Proxy /api/v1/*"| GatewayDocker

    Omnibar -->|"POST /api/v1/ingest (202 Accepted)"| GatewayDocker
    ChatSSE -->|"POST /api/v1/chat (SSE Stream)"| GatewayDocker
    Conflicts -->|"GET & POST /api/v1/conflicts (REST)"| GatewayDocker
    Triage -->|"GET /api/v1/dead-reports (REST)"| GatewayDocker
    AuthStore -->|"POST /api/v1/auth/login & refresh (REST)"| GatewayDocker

    GatewayDocker -.->|"Internal HTTP / SSE (X-Internal-Service-Token)"| AIService
    GatewayDocker -.->|"knowledge_jobs + wikime_uploads_data"| KnowledgeWorker
    AIService -.->|"Hybrid Recall (Qdrant + PG FTS)"| DataStores
    KnowledgeWorker -.->|"Extract & Publish"| DataStores
```

### 3.2 Protocol Boundary Rules:
* **Browser ⇄ API Gateway (`/api/v1/*`)**: Exclusively **HTTP/1.1 or HTTP/2 REST** (JSON / `multipart/form-data` uploads) and **Server-Sent Events (SSE)**.
* **Internal Services (`wikime-backend` / `wikime-knowledge-worker` ⇄ `wikime-ai`)**: Internal HTTP/SSE authenticated via `X-Internal-Service-Token` (`AI_INTERNAL_TOKEN`) inside `wikime-net`. **Never exposed to the client browser.**
* **Reverse Proxy SSE & Upload Config**: Caddy streams `/api/v1/chat` SSE responses without buffering and accepts multipart uploads up to the `25 MiB` total payload limit.

---

## 4. Application Structure & File Layout

```
wikime-web/
├── Dockerfile                         # Multi-stage standalone production build
├── docker-compose.yml                 # Container orchestration for web service
├── .dockerignore                      # Build context exclusions
├── package.json                       # pnpm scripts and dependencies
├── pnpm-lock.yaml                     # Deterministic dependency lockfile
├── next.config.ts                     # standalone output & dev proxy rewrites
├── tsconfig.json                      # Strict TypeScript & path aliases (@/*)
├── .env.local                         # Local environment variables
├── .env.production                    # Production environment template
│
├── app/                               # Next.js 15 App Router
│   ├── layout.tsx                     # Root layout (ThemeProvider, QueryProvider, AuthGuard)
│   ├── template.tsx                   # Top-level 60fps PageTransition wrapper (.wm-page-enter)
│   ├── page.tsx                       # Public home page (/) visible to guests & signed-in users
│   ├── not-found.tsx                  # Root public 404 wrapper around NotFound (outside AuthGuard)
│   ├── globals.css                    # Tailwind v4 @theme inline, tw-animate-css, Archival Graphite, --gx-*, & shadcn tokens
│   ├── api/healthz/route.ts           # Runtime healthcheck endpoint
│   ├── (auth)/
│   │   ├── layout.tsx                 # Centered card layout for authentication
│   │   ├── template.tsx               # Auth-segment PageTransition preserving persistent AuthDotBackground
│   │   ├── login/page.tsx             # Login view (email, password, gated Google/GitHub OAuth)
│   │   └── signup/page.tsx            # Two-step email signup & 6-slot OTP verification view
│   └── (dashboard)/
│       ├── layout.tsx                 # Authenticated layout with AppShell & Sidebar
│       ├── template.tsx               # Dashboard-segment PageTransition preserving persistent Sidebar/AppShell
│       ├── chat/page.tsx              # Authenticated workspace entry (PlanetaryHorizonBg, Hero, ChatMessageList, ChatComposer)
│       ├── profile/page.tsx           # Profile overview & green daily AI token usage heatmap (ProfileView)
│       ├── settings/page.tsx          # Dedicated full-page settings & workspace preferences (SettingsView)
│       ├── triage/page.tsx            # TriageDashboard view for dead-letter scrapes
│       └── conflicts/page.tsx         # Dedicated full-page conflict reconciliation
│
├── components/
│   ├── ui/                            # Owned interactive UI primitives (shadcn token surface)
│   │   ├── activity-heatmap.tsx       # Contribution-style green AI token heatmap (RollingNumber, RiseText, spring tooltip, keyboard nav)
│   │   ├── activity-heatmap-utils/    # CSS Module (.data-level 0..4 greens) & motion-tokens.ts
│   │   ├── ai-chat-input.tsx          # PromptInput: 640px->960px spring composer (58px compact height), sibling z-0 120px tray, drag-drop multi-file stacking, FLIP modal
│   │   ├── alert-stack.tsx            # Canonical AlertStack & AlertCard (matching variant border/icon colors, enter/exit motion, empty state)
│   │   ├── badge.tsx                  # Status badge primitive (outline/secondary/destructive variants)
│   │   ├── collapsible.tsx            # Controlled/uncontrolled disclosure backed by .wm-collapse + inert
│   │   ├── ghost-404-page.tsx         # NotFound using local public/images/ghost-404.png, scoped Signika/DM_Sans, CSS-only layered motion, / shelter CTA, native <details> disclosure
│   │   ├── glyph-mound-voice-input.tsx # GlyphMoundVoiceInput: canvas glyph/dots mound, particle streams, Web Speech + AnalyserNode
│   │   ├── modal-card.tsx             # ModalCard, ModalCardFeature, ModalCardPrimaryButton, ModalCardSecondaryButton (composed over MotionDialog)
│   │   ├── text-shimmer.tsx           # ShimmerText: CSS gradient shimmer with prefers-reduced-motion fallback
│   │   └── thought-chain.tsx          # ThoughtChain step timeline (pending/active/done/error, connector lines, disclosure)
│   ├── layout/
│   │   ├── AppShell.tsx               # Primary layout container
│   │   ├── Sidebar.tsx                # Collapsible navigation rail / drawer
│   │   ├── TopActions.tsx             # Header quick-capture & incognito toggles
│   │   ├── UserAvatar.tsx             # Profile & workspace menu trigger
│   │   └── index.ts
│   ├── motion/
│   │   ├── Collapse.tsx               # Bounded grid-row collapse with inert closed state
│   │   ├── CompletionBurst.tsx        # Lightweight CSS/SVG particle feedback burst on task completion
│   │   ├── MotionDialog.tsx           # Portal presence, scroll locking, focus containment, exit animations, & optional descriptionId?: string
│   │   └── PageTransition.tsx         # Shared GPU-composited route transition (.wm-page-enter)
│   ├── panels/
│   │   ├── HistoryDrawer.tsx          # Conversation history slide-over
│   │   ├── LibraryDrawer.tsx          # Saved memories slide-over
│   │   ├── SearchModal.tsx            # Knowledge search modal
│   │   └── index.ts
│   ├── auth/
│   │   ├── AuthCard.tsx               # Compact auth shell card, header emblem, inputs, buttons, & AuthStepHeight
│   │   ├── AuthDotBackground.tsx      # Persistent Canvas 2D square-dot matrix backdrop & CSS grid fallback
│   │   ├── LoginForm.tsx              # Form validation and login mutation
│   │   ├── SignupFlow.tsx             # Email OTP signup initiation & verification flow
│   │   ├── OtpVerificationForm.tsx    # 6-slot OTP entry, paste, and 60s resend countdown
│   │   ├── SocialAuthButtons.tsx      # Capabilities-gated Google & GitHub OAuth actions
│   │   ├── ConnectedAccountsModal.tsx # ConnectedAccountsSection (shared inline + Radix dialog OAuth linking/unlinking)
│   │   ├── PrivacyConsentModal.tsx    # Post-signup ModalCard ("We value your privacy" + testing data opt-in checkbox)
│   │   └── fonts.ts                   # Scoped local Inter font (--font-auth-sans) for auth routes
│   ├── brand/
│   │   └── WikiMeMark.tsx             # Brand emblem SVG
│   ├── home/
│   │   ├── LandingPage.tsx            # Warm ivory (#fbfaf7) marketing entrypoint orchestrating active section observer
│   │   ├── HomeNav.tsx                # Non-sticky top capsule header (Features/How it works/Sources/Pricing + Try WikiMe) scrolling hidden above when scrolling down
│   │   ├── HomeFooter.tsx             # Minimalist Dark Editorial (#000000) footer with 2-col navigation & 3D centerpiece
│   │   ├── HomeFooterWordmark.tsx     # Cropped satin-blue (#5B9BFF/#2563EB/#0B226B) Layered Precision Extruded SVG 'wikime' wordmark
│   │   ├── OrbitHero.tsx              # Scaled 3D cylinder glass-orbit hero (339px radius, typed React slices, rAF outside state, mobile flow)
│   │   ├── OrbitalGalleryHero.tsx     # 1,000px orbital workspace preview gallery (500px radius, 10 counter-rotating 16:9 tiles) + 3-step workflow strip
│   │   ├── PricingSection.tsx         # Provisional USD plans (Pro/Pro Plus/Business), Monthly/Yearly Save 20% pill, disabled checkout CTA
│   │   ├── AnimatedPrice.tsx          # Tabular right-aligned digit slot animator (only changed characters animate, sr-only complete announcement)
│   │   ├── homeConfig.ts              # Typed homepage copy, footer links/accent config, orbit definitions, integer-cents pricing, single USD formatter
│   │   ├── fonts.ts                   # Scoped local Newsreader, Inter, and Outfit (--font-footer-sans) isolated to landing tree
│   │   └── useMotionControl.ts        # Coordinates IntersectionObserver, document.visibilityState, prefers-reduced-motion, and pause toggle
│   ├── profile/
│   │   └── ProfileView.tsx            # User profile metrics + green ActivityHeatmap backed by /api/v1/usage/tokens
│   ├── settings/
│   │   └── SettingsView.tsx           # Dedicated /settings workspace page (account, ConnectedAccountsSection, privacy opt-in, chat/upload prefs, AlertStack preview)
│   ├── capture/
│   │   └── QuickCaptureBar.tsx        # Global MotionDialog omnibar (Cmd/Ctrl + Shift + K) for URL/note ingestion
│   ├── ingest/
│   │   └── IngestReviewCard.tsx       # Bounded upload status poll & AWAITING_REVIEW editor
│   ├── chat/
│   │   ├── ChatComposer.tsx           # Composes PromptInput + embedded GlyphMoundVoiceInput, /upload command & upload-mode guard
│   │   ├── ChatMessageList.tsx        # Scrollable SSE message list container (forwards streamingStatus & thinkingStage)
│   │   ├── ChatMessage.tsx            # Formatted user and assistant message bubbles
│   │   ├── CitationCardsTray.tsx      # Collapsible source provenance footer cards
│   │   ├── Hero.tsx                   # Minimal empty-state hero heading (no Explore button)
│   │   ├── PlanetaryHorizonBg.tsx     # Obsidian #030308 + Gaussian planetary dome SVG background for empty & active /chat
│   │   ├── StreamingMessage.tsx       # Thinking-phase ThoughtChain + live token assembler with 180ms exit collapse
│   │   └── ThinkMenu.tsx              # Fast / Think mode selector
│   ├── conflict/
│   │   └── ConflictResolutionDrawer.tsx # Side-by-side reconciliation comparison pane
│   ├── triage/
│   │   ├── TriageDashboard.tsx        # Dead reports queue table
│   │   ├── TriageItemRow.tsx          # Individual failed scrape record row
│   │   └── ManualPasteModal.tsx       # Expandable textarea for manual transcript pasting
│   └── typography/
│       ├── RichContent.tsx            # Markdown + KaTeX + Shiki rendering pipeline
│       └── CodeBlock.tsx              # Syntax-highlighted code fence with copy button
│
├── hooks/
│   ├── useChatStream.ts               # SSE stream consumer hook (@microsoft/fetch-event-source)
│   ├── useElasticOverscroll.ts        # Boundary wheel/touch rubber-band overscroll resistance & spring-back
│   ├── useIngest.ts                   # Bounded upload & review polling lifecycle hook
│   ├── useQuickCapture.ts             # Fire-and-forget ingestion mutation with sub-200ms toast
│   └── useCanvasMotion.ts             # Desktop sidebar-resize canvas translation hook
│
├── stores/
│   ├── authStore.ts                   # Zustand: in-memory JWT, session_id, workspace_id, org_id
│   ├── chatStore.ts                   # Zustand: in-flight stream buffer, citations tray, message turns
│   ├── ingestStore.ts                 # Zustand: active upload drafts & review state
│   └── uiStore.ts                     # Zustand: composerMode, quick-capture open/close, sidebar state
│
├── lib/
│   ├── apiClient.ts                   # Typed fetch client with auth injection and refresh interceptor
│   ├── commands.ts                    # Leading slash-command parser (/upload, help fallback)
│   ├── constants.ts                   # API routes, event names, conflict action enums
│   ├── dtos.ts                        # TypeScript DTO schemas (IngestDraftDTO, ChatRequestDTO, etc.)
│   └── utils.ts                       # Input classifier (URL vs. text), cn() class merger
│
├── providers/
│   ├── QueryProvider.tsx              # TanStack QueryClientProvider + Devtools
│   ├── ThemeProvider.tsx              # next-themes Dark/Light mode wrapper
│   ├── AuthGuard.tsx                  # Client route guard protecting authenticated routes
│   └── index.ts
│
└── public/
    └── images/
        ├── ghost-404.png              # Local raster ghost emblem rendered at 120x120 on /not-found
        └── home/                      # Local optimized WebP hero illustration, 3 orbit tile textures, and 5 workspace previews (zero base64)
```

---

## 5. Component Deep-Dives & Behavioral Sequences

### 5.1 Bounded Upload, Draft Retention & Review (`/upload`, `QuickCaptureBar`, `IngestReviewCard`)

#### Interaction & Execution Sequence:
1. User enters `/upload` (with strict leading-command boundary check; unknown `/cmd` shows help) or opens `QuickCaptureBar` (`Cmd/Ctrl + Shift + K`) and attaches up to 5 files (`.txt`, `.md`, `.pdf`, `.docx`; `<= 10 MiB`/file, `<= 25 MiB` total).
2. Submits `POST /api/v1/ingest` (`multipart/form-data` or `{ text }`).
3. **`202 Accepted`**: Shows `"Upload received—processing."`, clears composer draft, and renders persistent `IngestReviewCard` polling `GET /api/v1/ingest/{ingest_id}` every 2s (visibility-aware) through `QUEUED -> EXTRACTING -> ANALYZING -> AWAITING_REVIEW`.
4. **`4xx` / `5xx` Error**: Draft text and attached files are **retained** so the user can fix or retry without losing input.
5. In `AWAITING_REVIEW`, user can edit `title`/`summary` (`PATCH /api/v1/ingest/{ingest_id}`), inspect non-blocking similarity warnings (`0.80..0.90`), resolve any mandatory conflicts (`>=0.90` or exact normalized hash duplicate), and confirm (`POST /confirm` -> `INDEXING -> INDEXED`, `"Saved and searchable"`).

```mermaid
flowchart TD
    A["User triggers /upload or QuickCaptureBar"] --> B["Attach .txt/.md/.pdf/.docx (<=5 files, <=10 MiB/file, <=25 MiB total) and/or text"]
    B --> C["POST /api/v1/ingest"]
    C --> D{"Gateway Response"}
    D -->|"202 Accepted (QUEUED)"| E["Toast: 'Upload received—processing.' + IngestReviewCard (2s poll)"]
    D -->|"4xx / 5xx Error"| F["Retain draft text & files + show error"]
    E --> G{"Draft Status"}
    G -->|"AWAITING_REVIEW"| H["Edit title/summary, review warnings (0.80..0.90) & conflicts (>=0.90), Confirm"]
    H --> I["INDEXING -> INDEXED ('Saved and searchable')"]
    G -->|"FAILED"| J["Show failure stage + Retry / Discard"]
```

---

### 5.2 Real-Time Conversational Chat View (`ChatStreamView`, `useChatStream`, & `ThoughtChain`)

#### Event Stream Channels (`POST /api/v1/chat`):
* `event: status`: Emits pipeline progress with an optional machine-readable `stage` (`"understanding"`, `"retrieving"`, `"checking_evidence"`, `"generating"`, `"verifying"`, plus `"unknown"` fallback) alongside human `message` text without fabricating live reasoning prose.
* `event: token`: Emits approved answer tokens, batched via `requestAnimationFrame` (`rAF`) into `chatStore.streamBuffer`, accompanied by a `"Verified response"` indicator.
* `event: citation`: Emits verified source provenance (`item_id`, `version_id`, `evidence_id`/`chunk_id`, `source_revision_id`, `title`, `filename`, `chunk_index`, `snippet`, `source_spans`, `claim_ids`, `source_unavailable`). Supports explicit backend inspection via `GET /api/v1/memories/{item_id}/evidence/{evidence_id}`.
* `event: no_answer`: Emits strict negative-grounding message (`"Nothing found in your saved knowledge."`) when unsupported.
* `event: error`: Emits real provider/backend error (`KNOWLEDGE_CHANGED`, `VERIFICATION_FAILED`, `PROVIDER_UNAVAILABLE`, etc.) without silent duplicate auto-retries.
* `event: done`: Closes the stream and persists finalized turn (`conversation_id`, `message_id`, `retrieval_metadata` including `missing_information`, `conflicts`, `snapshot_disclaimer`, `outcome`). Supports immediate **Stop generation** via `AbortController`.

#### Thinking-Phase Progression & `ThoughtChain` UI (`components/ui/thought-chain.tsx`, `StreamingMessage.tsx`):
* **Monotonic Stage Tracking (`useChatStream`)**: `sendMessage` initializes `thinkingStage` to `'preparing'` (`"Preparing your request"`), advances monotonically (`preparing` $\rightarrow$ `understanding` $\rightarrow$ `retrieving` $\rightarrow$ `checking_evidence` $\rightarrow$ `generating` $\rightarrow$ `verifying`) via `resolveStatusStage` (preferring `stage`, falling back to `message` prefix matching), maps unrecognized statuses to `'unknown'`, and resets cleanly on `no_answer`, `error`, `done`, `stopGeneration`, or `loadConversation`.
* **`ThoughtChain` Primitives**: Composes `ThoughtChain`, `ThoughtChainStep` (omitting the vertical `w-px` connector on the final step via `!isLast` and `group-last/step:hidden`), `ThoughtChainTrigger` (`pending` hollow circle, `active` `.wm-spin-750` spinner + `ShimmerText` + `"In progress"` `Badge`, `done` check icon, `error` alert icon), `ThoughtChainContent` (`.wm-collapse` `CollapsibleContent` with `inert` and `aria-hidden` when collapsed), and `ThoughtChainItem`.
* **Disclosure & First-Token Exit**: Before tokens arrive, `StreamingMessage` renders `ThoughtChain` with the active step auto-expanded while honoring user disclosure toggle overrides (`userExpandedSteps`). On the first token, `ThoughtChain` collapses smoothly over `180ms` (`.wm-thought-exit`, instant under `prefers-reduced-motion`) without delaying streaming answer tokens.

---

### 5.3 Rich Typography & Mathematical Formula Rendering

#### Processing Pipeline:
Raw streaming chunks $\rightarrow$ `react-markdown` $\rightarrow$ `remark-gfm` (tables, task checklists) $\rightarrow$ `remark-math` (identifies `$...$` and `$$...$$`) $\rightarrow$ `rehype-katex` (synchronous LaTeX HTML output) $\rightarrow$ `rehype-shiki` (syntax highlighting) $\rightarrow$ Sanitized React DOM.

#### Code Block Specifications:
* Header bar displaying detected language tag (e.g., `python`, `typescript`, `sql`, `bash`).
* Dual theme support matching active light/dark state.
* 1-click clipboard copy button with visual state transition (Checkmark icon + Sonner confirmation).

---

### 5.4 Conflict Resolution Drawer (`ConflictResolutionDrawer` & `/conflicts`)

#### Architectural Objective:
Resolve mandatory knowledge overlaps (`similarity_score >= 0.90` or deterministic identical normalized hash duplicate) staged during `AWAITING_REVIEW` or pre-publish recheck. *(v1 limitation: semantic contradictions below `0.90` embedding similarity may be missed.)*

#### Comparison Interface:
* **Left Pane (Existing Memory)**: Title, summary, indexed timestamp, and conflicting/overlapping claims.
* **Right Pane (Incoming Draft)**: Incoming title, summary, similarity score, match kind (`EXACT_HASH_DUPLICATE` or `>= 0.90` similarity), and claim comparison.
* **Resolution Actions Bar**:
  1. `KEEP_BOTH`: Publishes incoming memory alongside the existing memory.
  2. `REPLACE_EXISTING`: Supersedes/replaces the existing memory with the incoming version.
  3. `MERGE`: Invokes `wikime-ai` to synthesize a merged draft and returns it to `AWAITING_REVIEW` before indexing.
  4. `DISCARD_NEW`: Discards the incoming draft and preserves the existing memory.
* Dispatches to `POST /api/v1/conflicts/:id/resolve` (or inline via `POST /api/v1/ingest/:id/confirm`).

---

### 5.5 Failed Extractions Triage (`/triage`)

Queries `GET /api/v1/dead-reports` (which returns failed ingest extractions if any exist, or an honest empty state `[]`), displaying failure stage/code and allowing users to retry (`POST /api/v1/ingest/:id/retry`) or discard (`POST /api/v1/ingest/:id/discard`).

---

### 5.6 Interactive Prompt Composer & Voice Input (`ChatComposer`, `PromptInput`, `GlyphMoundVoiceInput`)

#### 1. `PromptInput` (`components/ui/ai-chat-input.tsx`):
* **Spring Expansion & Surface**: Expands smoothly with `SPRING_EASE = cubic-bezier(0.175, 0.885, 0.32, 1.275)` from a compact pill (`maxWidth: 640px`, `minHeight: 48px`) to an active desktop composer card (`maxWidth: 960px`, `minHeight: 116px`, `borderRadius: 24px`, clamped cleanly on mobile and narrowed sidebar viewports) whenever focused, non-empty, holding attachments, opening the model menu, streaming, or recording (`data-state="compact|expanded"`). Styled with the `#0b0b0b` / `#f4f4f4` shadcn surface (`bg-[var(--color-card,#0b0b0b)] text-[#f4f4f4]`, subtle `#f4f4f4/12`–`/20` borders) on a `z-10` layer above the sibling attachment tray.
* **Model Selector & Effort Cycler**:
  * **Model Selector**: Controlled/uncontrolled `model`/`defaultModel` (`'GPT 5.5'`, `'Opus 4.8'`, `'Gemini 3.5 Flash'`, `'Composer 2.5'`, `'GLM 5.2'`), opening a `role="listbox"` popover with a sliding hover highlight (`hoverStyle`), SVG model icons (`RemoteModelImg` with `Sparkles` fallback), and `MorphingText` width/scale transition on change.
  * **Effort Cycler**: Controlled/uncontrolled `effort`/`defaultEffort` (`'Low'`, `'Medium'`, `'Max Effort'`), cycling on click with an animated 3-bar `DynamicBarsIcon` and `MorphingText` label.
* **Sibling `z-0` Sliding Attachment Tray, Document Tiles & FLIP `AttachmentGalleryModal`**:
  * **Tray Geometry & Retained Exit**: Accepts attachments (images and documents) via hidden `<input type="file">` or clipboard paste (`handleTextareaPaste`) up to `maxAttachments` (`6`). Attachments render inside an independent `z-0` sibling tray (`120px` height, tucked `8px` behind the `z-10` composer card via `bottom: -8px`, `left/right: 20px`) with `35ms` per-item stagger and `400ms` spring slide. Thumbnails measure `96 x 96px` (`size-24`, `12px` radius, `8px` gap) with separate sibling preview and remove buttons (`24px` desktop / `32px` coarse touch). Removing the final attachment retains the tray DOM for its closing transition and defers `URL.revokeObjectURL` cleanup until transition completion.
  * **Document Tiles & Unaccepted Attachment Preservation**: Non-image files render as `DocumentAttachmentTile` cards aligned with `IngestReviewCard` extracted source tiles (`FileText` + extension badge, truncated filename, size/metadata). If `onSubmit` returns `false` (for example, chat requests that cannot consume attachments yet), `PromptInput` preserves both attachments and draft text in the composer.
  * **FLIP `AttachmentGalleryModal` Lifecycle**: Clicking an image thumbnail opens `AttachmentGalleryModal` (portaled to `document.body`) across a full `opening -> open -> closing -> unmounted` FLIP lifecycle preserving natural image aspect ratio, re-measuring the live thumbnail rect on close (with fade fallback if the thumbnail was removed/scrolled away), supporting `ArrowLeft`/`ArrowRight` navigation with active index tracking, viewport resize recalculation, `Escape`/backdrop close, focus trap/restoration, and `prefers-reduced-motion` instant transitions.
* **Scroll Fades & Morphing Action Button**: Auto-resizing `<textarea>` (`46px` compact; `68px..160px` expanded) toggles top/bottom gradient scroll fades (`topFadeRef`, `bottomFadeRef`) on scroll/layout. The bottom-right circular action button morphs with rotate/scale/opacity springs across `send` (`ArrowUpIcon`), `stop-streaming` (`StopIcon`), `stop-recording` (`StopIcon`), and `voice` (`MicIcon`). When `isVoiceActive && voiceOverlay` is true, it renders `voiceOverlay` inside an `.animate-in` container; otherwise, clicking `voice` without `onVoiceToggle` falls back to single-shot `SpeechRecognition`.

#### 2. `GlyphMoundVoiceInput` (`components/ui/glyph-mound-voice-input.tsx`):
* **Canvas Glyph / Dot Mound**: Renders a DPR-capped (`<= 2`), `ResizeObserver`-driven `<canvas>` multi-shoulder mound (`shape()` combining a central dune and left/right shoulders). Supports `variant="glyph"` (4 ASCII density tiers: `TIER_FAINT`, `TIER_LOW`, `TIER_MID`, `TIER_HIGH`) and `variant="dots"` (radial circles), plus an additive `'lighter'` `blur(6px)` glow pass when `prefers-reduced-motion` is off.
* **Particle Streams & Word Resolution**: As words appear, `spawnParticlesForWord` launches `7` quadratic-bezier particles from the active mound crest toward each word's measured DOM coordinates (`wordRefs`), leaving `3` lingering specks (`T.lingeringSpeck`) while words animate in via `gm-word-resolve`.
* **Real Web Speech API + `AnalyserNode` with Fallback Simulation**: In `liveMode` (defaulting to `embedded`), runs `SpeechRecognition` / `webkitSpeechRecognition` (`continuous = true`, `interimResults = true`) paired with `navigator.mediaDevices.getUserMedia({ audio: true })` into a Web Audio `AudioContext` + `AnalyserNode` (`fftSize = 64`, `smoothingTimeConstant = 0.72`) to drive live microphone energy (`liveLevelRef`) and per-word `speechImpulseRef` bursts. If Speech Recognition is unavailable, `start()` throws, or fatal errors (`not-allowed`, `service-not-allowed`, `audio-capture`, `not-found`) occur before any transcript arrives, it falls back seamlessly to deterministic timeline simulation (`makeTimeline` / `phaseAt`).
* **Inline `embedded` Card Mode**: When `embedded` is `true`, renders the standalone card (`#0b0b0b` background, `maxWidth: 960px`, `minHeight: 136px`, `borderRadius: 24px`, `1px solid var(--color-border, #262626)`) directly rather than a `100svh` centered wrapper, exposing `autoStart`, `onLiveTranscript`, `onTranscript`, `onCancel`, a live `m:ss` / `thinking` (`350ms` `LIVE_THINK_DURATION_MS`) status pill, and a morphing mic/stop/thinking button.

#### 3. `ChatComposer`, Slash `/upload` Guard, & `QuickCaptureBar` Composition:
* **`ChatComposer` (`components/chat/ChatComposer.tsx`)**: Composes `PromptInput` with an inline `GlyphMoundVoiceInput` passed through `voiceOverlay` (`embedded`, `autoStart`, `liveMode`, `variant="glyph"`, `className="border-0"`). Toggling voice morphs the prompt surface into the live glyph mound; finalizing a transcript appends it to the composer draft (`query`) and exits voice mode, while cancel restores the text surface.
* **Removed `ModeSwitcher` & `Hero` `Explore` + Persisted Upload Mode Guard**: `ModeSwitcher` rows and the `Hero` `Explore` button are removed so `/chat` stays uncluttered. `ChatComposer` intentionally ignores any persisted `uiStore.composerMode` (`'upload'` or legacy `'capture'`) so stale client state cannot hijack normal chat prompts, while preserving the leading `/upload` slash command (`parseComposerCommand`): bare `/upload` opens `QuickCaptureBar`, `/upload <text>` ingests via `useIngest({ autoHydrate: false }).submitIngest({ text })` (retaining draft on failure), and any submission with unaccepted attachments returns `false` with an informative toast so attachments remain in the composer.
* **`QuickCaptureBar` (`components/capture/QuickCaptureBar.tsx`)**: Global `MotionDialog` omnibar (`Cmd/Ctrl + Shift + K`) for quick URL, file, or note ingestion, classifying links vs. notes (`isValidUrl`) and submitting through `useQuickCapture` -> `useIngest` with draft retention on failure.

---

### 5.7 Public Home (`/`), Authentication & Multi-Tenant Session Management (`BrowserAuthStore` & `AuthGuard`)

#### Route & AuthGuard Behavior:
* **Public `/` Home (`app/page.tsx` & `LandingPage.tsx`)**: Visible to both guests and signed-in users without blocking first paint. Displays an honest preview/live capability walkthrough (**Capture → Organize → Recall**), clearly distinguishing simulated preview mockups from live backend features. When authenticated, the primary CTA switches to **`Open WikiMe`** (routing to `/chat`).
* **Authenticated Workspace Entry (`/chat`)**: Protected by `AuthGuard` alongside `/triage` and `/conflicts`; unauthenticated visitors on protected routes are redirected to `/login`.
* **Auth Routes (`/login`, `/signup`, `/auth/callback`)**: `/login` and `/signup` (two-step email + 6-slot OTP) gate provider buttons and email signup via `GET /api/v1/auth/capabilities` and redirect already-authenticated users to `/chat`. `/auth/callback` exchanges one-use OAuth codes via `POST /api/v1/auth/oauth/exchange`.

#### Security & Storage Model:
* **Access JWT**: Stored strictly in **memory** within the Zustand `authStore`. Never persisted in `localStorage` or `sessionStorage` to mitigate cross-site scripting (XSS) extraction risks.
* **Refresh Token**: Managed via secure `HttpOnly`, `SameSite=Lax`, `Path=/api/v1/auth` cookie `wikime_refresh` set by the FastAPI Gateway. Inaccessible to JavaScript.
* **Conversational `session_id`**: Persisted in `sessionStorage` so multi-turn conversations survive page refreshes, but clear automatically when the browser tab is closed.
* **Multi-Tenancy**: Active `workspace_id` and `org_id` are stored in `authStore`. The HTTP client interceptor automatically injects `X-Workspace-Id` and `X-Org-Id` into all outgoing requests.
* **Silent Token Refresh**: If an API request returns `401 Unauthorized`, the client interceptor halts pending requests under a single-flight mutex, calls `POST /api/v1/auth/refresh`, updates the in-memory access token, and retries the original request transparently.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Login as /login View
    participant AuthStore as BrowserAuthStore (Zustand)
    participant API as FastAPI Gateway (:8000)
    participant Chat as /chat View

    User->>Login: Submits credentials
    Login->>API: POST /api/v1/auth/login {email, password}
    alt Authentication Succeeded
        API-->>Login: 200 OK + Set-Cookie: refresh_token (HttpOnly) + {access_token, user, workspace}
        Login->>AuthStore: setAuth(access_token, user, workspace)
        Note over AuthStore: access_token retained strictly in memory<br/>session_id saved to sessionStorage
        Login->>Chat: router.push('/chat')
    else Authentication Failed
        API-->>Login: 401 Unauthorized
        Login-->>User: Displays error notification
    end

    opt Transparent 401 Token Refresh
        Chat->>API: GET /api/v1/conflicts (Expired Bearer Token)
        API-->>Chat: 401 Unauthorized
        Chat->>API: POST /api/v1/auth/refresh (Transmits HttpOnly Cookie)
        API-->>Chat: 200 OK {access_token: "new_jwt..."}
        Chat->>AuthStore: updateAccessToken("new_jwt...")
        Chat->>API: Retries GET /api/v1/conflicts (Success)
    end
```

---

### 5.8 Root Ghost 404 Page (`V1_036`)

* **Export & Route Wiring**: `components/ui/ghost-404-page.tsx` exports the named `NotFound` component. Root `app/not-found.tsx` wraps `<NotFound />` outside `AuthGuard`, so unmatched routes remain accessible to both signed-in and signed-out visitors while Next.js App Router returns a real HTTP `404` status.
* **Local Asset, Accessibility & Scoped Fonts**:
  * Renders local static asset `/images/ghost-404.png` (`public/images/ghost-404.png`, zero external asset fetches) via `next/image` with explicit `width={120}`, `height={120}`, `priority`, `draggable={false}`, and `alt=""`.
  * The decorative `4 [ghost] 4` composition is wrapped in `aria-hidden="true"`, paired with `<span className="sr-only">404 — Page not found</span>` for assistive technologies.
  * Loads `Signika` (`700`, `--font-signika`) for the `4` numerals and `DM_Sans` (`400`–`700`, `--font-dm-sans`) for UI copy via `next/font/local` (`app/fonts/`), scoped exclusively to the 404 container without build-time or runtime Google Fonts requests and without altering the workspace `IBM Plex Sans`/`Mono` typography.
* **Navigation & Native Disclosure**:
  * Primary CTA is `Find shelter` (`<Link href="/">`) returning visitors to the public `/` home page.
  * Progressive disclosure uses native HTML `<details>` and `<summary>` (`"What means 404?"`) so explanation toggling works with zero client JavaScript.
* **Multi-Wrapper CSS Motion & Reduced Motion**:
  * Entrance, ambient float, pointer hover scale/lift, and wobble animations use `.wm-404-*` classes in `app/globals.css` (`.wm-404-container`, `.wm-404-item`, `.wm-404-num-left`, `.wm-404-num-right`, `.wm-404-ghost-enter`, `.wm-404-ghost-float`, `.wm-404-ghost-hover`, `.wm-404-ghost-wobble`, `.wm-404-cta`) with `--wm-404-ease: cubic-bezier(0.43, 0.13, 0.23, 0.96)`.
  * Layering each transform on a separate wrapper element prevents keyframe `transform` collisions and requires zero JS runtime.
  * Hover lift/wobble (`.wm-404-ghost-hover:hover`) and CTA scale (`.wm-404-cta:hover`) are gated behind `@media (hover: hover) and (pointer: fine)` to avoid sticky hover states on touch screens.
  * `@media (prefers-reduced-motion: reduce)` cancels all `.wm-404-*` animations and hover transitions, settling the container/items/ghost at `opacity: 1` (`0.72` for the `4` numerals) and `transform: none`.

---

### 5.9 Reusable Modal Card Standard (`ModalCard`, `V1_036`)

#### Exports & TypeScript Contracts (`components/ui/modal-card.tsx`):
Named exports: `ModalCard`, `ModalCardFeature`, `ModalCardPrimaryButton`, `ModalCardSecondaryButton`, `ModalCardProps`, and `ModalCardFeatureProps`.

```ts
import type { ButtonHTMLAttributes, ReactNode } from 'react';

export interface ModalCardProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  descriptionId?: string;
  closeLabel?: string;
  closeDisabled?: boolean;
  notice?: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
  className?: string;
}

export interface ModalCardFeatureProps {
  icon: ReactNode;
  title: string;
  description: ReactNode;
  className?: string;
}

export type ModalCardButtonProps = ButtonHTMLAttributes<HTMLButtonElement>;
```

#### Visual & Layout Contract:
* **Card Shell**: Centered container constrained to `448px` max width and `calc(100vw - 32px)` horizontal viewport fit (`w-[min(448px,calc(100vw-2rem))]`), `bg-neutral-900` surface, `rounded-[40px]` (`40px` corner radius), and `border border-neutral-800`.
* **Viewport Height & Scrollable Body**: Capped at `max-h-[calc(100dvh-2rem)]` (`flex flex-col overflow-hidden`) so the balanced header and stacked footer stay pinned while the body region (`overflow-y-auto`) scrolls cleanly on compact viewports.
* **Balanced Header & Close Button**: Header pairs a `36px` balancing spacer opposite the `36px` close `<button>` so the visual `<h2>` title centers cleanly without colliding with the dismiss button.
* **Feature Rows, Dividers & Footer**: `ModalCardFeature` pairs a `56px x 56px` (`h-14 w-14 shrink-0`) `bg-blue-600` rounded icon tile with title/description copy, separated by `1px` `neutral-800` dividers. Optional `notice` content sits above a `gap-3` (`12px`) vertically stacked footer for `ModalCardPrimaryButton` and `ModalCardSecondaryButton`.

#### Relationship to `MotionDialog`, State Ownership & Non-Auto-Dismissal:
* **Direct `MotionDialog` Composition**: `ModalCard` composes directly over `MotionDialog` (`components/motion/MotionDialog.tsx`), inheriting Radix UI `<Dialog.Root>` + `<Dialog.Portal>`, backdrop overlay, focus trap, trigger focus restoration on close, scroll locking, and shared `240ms` enter / `160ms` exit CSS animations.
* **Accessible Naming & Optional `descriptionId`**: `MotionDialog` accepts an optional backward-compatible `descriptionId?: string` prop forwarded to `<Dialog.Content aria-describedby={descriptionId}>` (defaulting to `undefined` for existing callers). `ModalCard` passes `title` to `MotionDialog` for `<Dialog.Title className="sr-only">` while rendering the visual card heading as `<h2>`.
* **Caller-Owned Pending States & Non-Auto-Dismissal Rule**: `ModalCard` is strictly controlled (`open` + `onOpenChange`) and **never auto-dismisses** when `ModalCardPrimaryButton` or `ModalCardSecondaryButton` is clicked. Callers own async `pending` state, pass `disabled={pending}` (and `closeDisabled={pending}` when mid-flight dismissal must be blocked) to prevent double submits, surface errors via `notice`, and invoke `onOpenChange(false)` explicitly upon completion.

#### Controlled Usage Example:

```tsx
'use client';

import { useState } from 'react';
import { ShieldCheck, Sparkles } from 'lucide-react';
import {
  ModalCard,
  ModalCardFeature,
  ModalCardPrimaryButton,
  ModalCardSecondaryButton,
} from '@/components/ui/modal-card';

export function IndexingConsentDialog({
  open,
  onOpenChange,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => Promise<void>;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleConfirm() {
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      await onConfirm();
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to save workspace setting.');
    } finally {
      setPending(false);
    }
  }

  return (
    <ModalCard
      open={open}
      onOpenChange={onOpenChange}
      title="Enable workspace indexing"
      descriptionId="indexing-consent-desc"
      closeDisabled={pending}
      notice={error ? <p className="text-sm text-[var(--semantic-negative-text)]">{error}</p> : null}
      footer={
        <>
          <ModalCardPrimaryButton type="button" disabled={pending} onClick={handleConfirm}>
            {pending ? 'Enabling...' : 'Enable indexing'}
          </ModalCardPrimaryButton>
          <ModalCardSecondaryButton
            type="button"
            disabled={pending}
            onClick={() => onOpenChange(false)}
          >
            Not now
          </ModalCardSecondaryButton>
        </>
      }
    >
      <p id="indexing-consent-desc" className="sr-only">
        Review workspace indexing permissions before enabling background extraction.
      </p>
      <ModalCardFeature
        icon={<Sparkles className="h-6 w-6" />}
        title="Semantic vector recall"
        description="Extracts chunks and embeddings for verified citations in chat."
      />
      <ModalCardFeature
        icon={<ShieldCheck className="h-6 w-6" />}
        title="Workspace-isolated storage"
        description="Memories remain scoped to your active workspace and org."
      />
    </ModalCard>
  );
}
```

#### Mandatory Adoption Policy & Exceptions:
* **Rule**: All **future general-purpose card-style dialogs MUST use `ModalCard`**. Do not introduce new raw Radix `<Dialog.Root>` shells or bespoke card modals.

| Dialog / Drawer | File Path | Status (`V1_036`) | Rationale / Handling |
| :--- | :--- | :--- | :--- |
| `ConnectedAccountsModal` | `components/auth/ConnectedAccountsModal.tsx` | **Legacy (retained unchanged)** | Uses raw Radix `Dialog`; kept untouched in `V1_036` |
| `ManualPasteModal` | `components/triage/ManualPasteModal.tsx` | **Legacy (retained unchanged)** | Uses `MotionDialog`; kept untouched in `V1_036` |
| `SearchModal` | `components/panels/SearchModal.tsx` | **Specialized exception** | Command-palette search overlay; do not replace with `ModalCard` |
| `QuickCaptureBar` | `components/capture/QuickCaptureBar.tsx` | **Specialized exception** | Global `Cmd/Ctrl + Shift + K` omnibar; do not replace with `ModalCard` |
| `LibraryDrawer` | `components/panels/LibraryDrawer.tsx` | **Specialized exception** | Slide-over saved memories drawer; do not replace with `ModalCard` |
| `HistoryDrawer` | `components/panels/HistoryDrawer.tsx` | **Specialized exception** | Slide-over conversation history drawer; do not replace with `ModalCard` |
| Mobile Nav Drawer | `components/layout/Sidebar.tsx` | **Specialized exception** | Responsive `< md` navigation drawer; do not replace with `ModalCard` |
| `ConflictResolutionDrawer` | `components/conflict/ConflictResolutionDrawer.tsx` | **Specialized exception** | Side-by-side reconciliation pane; do not replace with `ModalCard` |
| `AttachmentGalleryModal` | `components/ui/ai-chat-input.tsx` | **Specialized exception** | FLIP attachment preview lightbox; do not replace with `ModalCard` |
| Full-page auth routes (`/login`, `/signup`, `/auth/callback` via `AuthCard`) | `components/auth/AuthCard.tsx` | **Approved exception (`V1_038`)** | Dedicated full-page authentication surface; do not replace with `ModalCard` |
| `PrivacyConsentModal` | `components/auth/PrivacyConsentModal.tsx` | **Active consumer (`V1_040`)** | Post-signup `"We value your privacy"` consent dialog built strictly on `ModalCard` |

---

## 6. State Management Boundaries

```
┌────────────────────────────────────────────────────────────────────────┐
│                        State Ownership Matrix                          │
├──────────────────────────────────┬─────────────────────────────────────┤
│   TanStack Query (Server State)  │       Zustand (Client State)        │
├──────────────────────────────────┼─────────────────────────────────────┤
│ • Conflicts list & mutations     │ • In-memory Access JWT              │
│ • Dead-letter reports list       │ • Active session_id                 │
│ • Workspace member list          │ • Workspace & Org IDs               │
│ • Automatic cache invalidation   │ • Real-time SSE token buffer        │
│ • Background stale-while-reval   │ • Citation card temporary tray      │
│ • Request deduplication          │ • Omnibar open/closed toggle (Cmd+K)│
│ • Mutation retry backoff         │ • Sidebar collapsed/expanded state  │
└──────────────────────────────────┴─────────────────────────────────────┘
```

> [!IMPORTANT]
> **Strict Rule**: Server-originated data that can be re-fetched or invalidated (e.g., conflicts, dead reports) must never be mirrored into Zustand. TanStack Query is the single source of truth for all asynchronous server cache.

---

## 7. Data Transfer Objects (DTO) Specifications

Canonical client DTOs (`IngestQueuedResponseDTO`, `IngestDraftDTO`, `ConflictRecordDTO`, `MemorySummaryDTO`, `MemoryDetailDTO`, `SearchResultDTO`, `ChatRequestDTO`, `CitationItemDTO`, and auth DTOs) are defined in [`API_CONTRACTS.md`](API_CONTRACTS.md#L21-L215).

---

## 8. Design Tokens & Visual Language (Archival Graphite Desktop & Public Home Specification)

The interface follows a unified **Archival Graphite** visual system across the public `/` home page, `/login`, `/signup`, `/auth/callback`, and the authenticated `/chat`, `/triage`, and `/conflicts` workspace — using Graphite neutral dark surfaces, crisp off-white primary actions, a single restrained archival cobalt accent for selection rules, focus rings, and citations, semantic green verification/positive indicators, and semantic red error states.

### 8.1 Color Palette & Theme Tokens

| Element | Hex / Value | Role / Purpose |
| :--- | :--- | :--- |
| **Deepest Rail Surface** | `#0F0F10` | Navigation rail, drawer headers, and table headers (`--bg-rail`) |
| **Page Canvas** | `#141415` | Primary viewport background (`--bg-page`) |
| **Card / Panel Surface** | `#19191B` | Cards, composer frame, auth panels, modals, and preview window (`--bg-card`) |
| **Raised Control Surface** | `#232325` | Active rows, inputs, secondary controls (`--bg-raised`, hover `#2B2B2E`) |
| **Hairline Border** | `rgba(237, 237, 237, 0.08)` | Subtle 1px structural dividers (`--border-hairline`; strong `rgba(237, 237, 237, 0.14)`) |
| **Primary Text** | `#EDEDED` | Headings, user messages, and primary labels (`--text-primary`) |
| **Secondary Text** | `#A1A1A6` | Helper copy, subtitles, and secondary descriptions (`--text-secondary`) |
| **Muted Text / Icons** | `#85858B` | Unfocused icons, timestamps, and preview labels (`--text-muted`) |
| **Primary CTA** | `#EDEDED` / `#141415` | Crisp off-white primary buttons (`--btn-primary-bg`, hover `#FFFFFF`, ink `--btn-primary-ink`) |
| **Restrained Accent (Archival Cobalt)** | `#4B83F2` / `#7CA6F8` | `2px` active vertical rule signature, selection border, focus ring (`--accent-ring`), links, and citation match ranks |
| **Verification / Success (Green)** | `#4CC38A` | OTP verification confirmation, healthy service status, and high-confidence states (`--semantic-positive`) |
| **Error (Red)** | `#E5484D` / `#F2A2A5` | Inline validation errors, failed delivery alerts, and destructive actions (`--semantic-negative` / `--semantic-negative-text`) |

> [!IMPORTANT]
> **Strict Visual Restraint & Honest Framing**: No decorative gradients, neon glows, pill badge spam, drop shadows on dark surfaces, or legacy amber (`#E09F3E`) accents. Public `/` walkthroughs and workspace previews clearly distinguish interactive preview samples from live authenticated capabilities.

### 8.2 Motion & Reduced-Motion Accessibility

* **Standard Transitions:** Micro-interactions use short `150ms–240ms` `cubic-bezier(0.22, 1, 0.36, 1)` curves transitioning only `color`, `background-color`, `border-color`, `opacity`, and `transform`.
* **Reduced Motion (`prefers-reduced-motion: reduce`):** Global CSS rules in `app/globals.css` disable non-essential transitions, transforms, and keyframe animations when the user agent requests reduced motion.

### 8.3 Geometric Specifications (Workspace & Grid Scale)

* **Sidebar Dimensions**: `width: 240px` (`w-60`, collapsible drawer on mobile `< md`), surface `#0F0F10`, `36px` (`h-9`) nav rows with `4px` (`gap-1`) gaps and `16px` (`strokeWidth={1.5}`) icons.
* **Composer Geometry**:
  * **Primary Chat Composer (`ChatComposer` -> `PromptInput`)**: Compact `640px` pill (`min-height: 48px`, `border-radius: 24px`) spring-expanding to `960px` (`min-height: 116px`) on `#0b0b0b` / `#f4f4f4` shadcn surfaces (`var(--color-card)`), clamped on mobile and narrowed sidebar widths, paired with a sibling `z-0` `120px` attachment tray overlapping `8px` behind the `z-10` composer card (`96 x 96px` thumbnails).
  * **Global Capture & Graphite Modals (`QuickCaptureBar`, Auth, Review)**: Up to `620px`–`720px` (`rounded-2xl`), surface `#19191B` (`--bg-card`), border `1px solid rgba(237, 237, 237, 0.08)` (`--border-hairline`), strong `rgba(237, 237, 237, 0.14)` (`--border-strong`).
* **Typography Stack & Scale**:
  - Sans: `IBM Plex Sans`, system sans (`400` and `500` weights); Mono: `IBM Plex Mono`, `"SFMono-Regular", Consolas, Menlo, monospace` (`tabular-nums`). Minimum UI text size is `12px` (`text-xs`).

### 8.4 CSS Design Tokens (`app/globals.css`)

`app/globals.css` imports `tw-animate-css` alongside Tailwind CSS v4 (`@import 'tailwindcss'; @import 'tw-animate-css';`) and binds shadcn UI surface tokens (`#0b0b0b` / `#f4f4f4`) through `@theme inline`. Notably, `--color-accent` maps to `var(--ui-accent)` (`#171717`) rather than `var(--accent)`, preserving WikiMe's Archival Cobalt `--accent: #4b83f2` token without collision.

```css
@import 'tailwindcss';
@import 'tw-animate-css';

@theme inline {
  --font-sans: var(--font-ibm-plex-sans), ui-sans-serif, system-ui, -apple-system, sans-serif;
  --font-mono: var(--font-ibm-plex-mono), ui-monospace, SFMono-Regular, Menlo, monospace;

  --color-background: var(--background);
  --color-foreground: var(--foreground);
  --color-card: var(--card);
  --color-card-foreground: var(--card-foreground);
  --color-popover: var(--popover);
  --color-popover-foreground: var(--popover-foreground);
  --color-primary: var(--primary);
  --color-primary-foreground: var(--primary-foreground);
  --color-secondary: var(--secondary);
  --color-secondary-foreground: var(--secondary-foreground);
  --color-muted: var(--muted);
  --color-muted-foreground: var(--muted-foreground);
  --color-accent: var(--ui-accent);
  --color-accent-foreground: var(--accent-foreground);
  --color-destructive: var(--destructive);
  --color-destructive-foreground: var(--destructive-foreground);
  --color-border: var(--border);
  --color-input: var(--input);
  --color-ring: var(--ring);
}

:root {
  color-scheme: dark;

  --bg-rail: #0f0f10;
  --bg-page: #141415;
  --bg-card: #19191b;
  --bg-raised: #232325;
  --bg-hover: #2b2b2e;

  --border-hairline: rgba(237, 237, 237, 0.08);
  --border-strong: rgba(237, 237, 237, 0.14);

  --text-primary: #ededed;
  --text-secondary: #a1a1a6;
  --text-muted: #85858b;

  --btn-primary-bg: #ededed;
  --btn-primary-hover: #ffffff;
  --btn-primary-ink: #141415;

  --accent: #4b83f2;
  --accent-hover: #3b73e2;
  --accent-ring: #7ca6f8;
  --accent-ink: #ffffff;
  --accent-soft: rgba(75, 131, 242, 0.12);
  --accent-border: rgba(75, 131, 242, 0.28);

  --semantic-positive: #4cc38a;
  --semantic-positive-soft: rgba(76, 195, 138, 0.12);
  --semantic-positive-border: rgba(76, 195, 138, 0.28);
  --semantic-negative: #e5484d;
  --semantic-negative-text: #f2a2a5;
  --semantic-negative-soft: rgba(229, 72, 77, 0.12);
  --semantic-negative-border: rgba(229, 72, 77, 0.28);

  /* Shadcn UI Tokens (#0b0b0b / #f4f4f4; --ui-accent preserves --accent: #4b83f2) */
  --background: #0b0b0b;
  --foreground: #f4f4f4;
  --card: #0b0b0b;
  --card-foreground: #f4f4f4;
  --popover: #0b0b0b;
  --popover-foreground: #f4f4f4;
  --primary: #f4f4f4;
  --primary-foreground: #0b0b0b;
  --secondary: #171717;
  --secondary-foreground: #f4f4f4;
  --muted: #171717;
  --muted-foreground: #8a8a8a;
  --ui-accent: #171717;
  --accent-foreground: #f4f4f4;
  --destructive: #e5484d;
  --destructive-foreground: hsl(0 0% 100%);
  --border: #262626;
  --input: #262626;
  --ring: #525252;

  --sidebar-width: 240px;
  --ease-out: cubic-bezier(0.22, 1, 0.36, 1);
  --duration-fast: 150ms;
  --duration-menu: 180ms;
  --duration-panel: 300ms;
}

@media (prefers-reduced-motion: reduce) {
  *,
  *::before,
  *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}

html,
body {
  min-height: 100%;
  margin: 0;
  padding: 0;
  overflow-x: clip;
  background-color: var(--bg-page);
  color: var(--text-primary);
  font-family: var(--font-sans);
  -webkit-font-smoothing: antialiased;
}
```

---

### 8.5 Dashboard Shell Tokens, Planetary Backdrop & Thinking States (`--gx-*`, V1_022–V1_035)

The signed-in dashboard shell (sidebar, `/chat`, composer, floating controls) uses a scoped `--gx-*` token set so login, landing, triage and conflict surfaces keep the Graphite tokens above. Depth comes from layered matte surfaces, never drop shadows.

| Token | Value | Use |
| :--- | :--- | :--- |
| `--gx-canvas` | `#0B0C0E` | Main canvas fallback and collapsed rail |
| `--gx-sidebar` | `#17181A` | Expanded sidebar |
| `--gx-composer` | `#1E1F22` | Composer and menu surfaces (1px `--gx-border` `#2E3036`) |
| `--gx-pill` / `--gx-pill-border` | `#26282D` / `#42454E` | New chat badge and hover pill fills |
| `--gx-active-row` | `#121315` | Recessed active nav row |
| `--gx-submit` / `--gx-submit-hover` | `#3258D6` / `#3B62F6` | Circular submit button |
| `--gx-rail-w` / `--gx-sidebar-w` | `64px` / `272px` | Collapsed / expanded sidebar widths |

- **Planetary Horizon Backdrop (`PlanetaryHorizonBg`):** Replaces the flat `.gx-glow` / `--gx-canvas` surface behind `/chat` across both empty and active conversations with an obsidian `#030308` base void and a bottom-center symmetrical dome (`cx="720" cy="1525"` in a `1440x900` SVG) peaking just above viewport midpoint: `#2E1F82` $\rightarrow$ `#857DFF` Gaussian atmospheric rim (`wm-planetary-halo` `stdDeviation="44"`, `wm-planetary-crest` `stdDeviation="20"`) $\rightarrow$ `#0A081C` shadow core (`wm-planetary-core`). Before the user sends their first prompt, `.wm-planetary-drift` (`22s`) and `.wm-planetary-crest` (`17s`) apply subtle GPU-composited planetary drift/luminescence; once the first prompt is submitted (`hasSentFirstPrompt || messages.length > 0 || isStreaming`), `paused={true}` (`wm-planetary-paused`) freezes the animation cleanly in place (`prefers-reduced-motion: reduce` disables animation unconditionally).
- **Sidebar:** `Sidebar` is one `<aside data-state="expanded|collapsed">` whose width animates and pushes the canvas. `uiStore.isSidebarExpanded` is persisted (`wikime-ui` in localStorage, rehydrated in `AppShell` after mount). Collapsed shows the icon rail; expanded adds the Workspace group, the live filterable conversation list from `GET /api/v1/conversations` (zero production mock fixtures), and the footer identity row. Below `md` it is a drawer.
- **Composer & Attachment Tray:** `ChatComposer` renders `PromptInput` (`640px` compact pill at `58px` collapsed height $\rightarrow$ `960px` spring-expanded `#0b0b0b`/`#f4f4f4` card with `24px` radius, `z-10` layer above a sibling `z-0` `120px` sliding attachment tray overlapping `8px` behind the card, `96 x 96px` thumbnails + document tiles, drag-and-drop multi-file stacking overlay with tray stack counter pill, retained close animation & delayed URL revocation, `opening -> open -> closing -> unmounted` FLIP gallery modal, unaccepted attachment preservation, scroll fades, and morphing send/stop/voice button) composed with an inline `GlyphMoundVoiceInput` (`voiceOverlay`, `embedded` card mode at `960px`).
- **Thinking-Phase `ThoughtChain`:** `StreamingMessage` displays `ThoughtChain` (`preparing` $\rightarrow$ `retrieving` $\rightarrow$ `generating`, `Badge` `"In progress"`, `ShimmerText`, `.wm-collapse` disclosure with `inert` / `aria-hidden` when collapsed) driven by `useChatStream.thinkingStage`, collapsing over `180ms` on the first answer token.
- **Modes, Hero & Quick Ingestion:** `ModeSwitcher` and the `Hero` `Explore` button are removed; `ChatComposer` guards against persisted `upload` / `capture` mode hijacking chat prompts while preserving `/upload` (`parseComposerCommand`), `ThinkMenu` (Fast / Think) bound to `isThinkModeActive`, and `QuickCaptureBar` (`Cmd/Ctrl+Shift+K`) for global URL/file/note ingestion.
- **Top-right control:** a single dashed circle toggles `isIncognitoMode` (temporary chat). Quick capture / upload remains available via `/upload` and `Cmd/Ctrl+Shift+K`.

---

## 9. Production Docker & VPS Infrastructure

### 9.1 Multi-Stage `Dockerfile` (Next.js Standalone Mode)

```dockerfile
# Stage 1: Dependency Installation
FROM node:22-alpine AS deps
RUN apk add --no-cache libc6-compat
WORKDIR /app
RUN corepack enable && corepack prepare pnpm@latest --activate
COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

# Stage 2: Application Build
FROM node:22-alpine AS builder
WORKDIR /app
RUN corepack enable && corepack prepare pnpm@latest --activate
COPY --from=deps /app/node_modules ./node_modules
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
ENV NODE_ENV=production
RUN pnpm build

# Stage 3: Production Runner Image
FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
RUN addgroup --system --gid 1001 nodejs && adduser --system --uid 1001 nextjs

COPY --from=builder /app/public ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

USER nextjs
EXPOSE 3000
ENV PORT=3000
ENV HOSTNAME="0.0.0.0"

CMD ["node", "server.js"]
```

### 9.2 `docker-compose.yml`

```yaml
version: "3.8"

services:
  wikime-web:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: wikime-web
    restart: unless-stopped
    ports:
      - "3000:3000"
    environment:
      - NODE_ENV=production
      - NEXT_PUBLIC_API_GATEWAY_URL=http://api-gateway:8000
      - NEXT_PUBLIC_APP_ENV=production
    networks:
      - wikime-net

networks:
  wikime-net:
    external: true
```

### 9.3 Caddy Reverse Proxy Configuration

Production uses host-level **Caddy** (`infra/ansible/playbooks/templates/Caddyfile.j2`) on `alpha-home-01` terminating TLS for `wikime.dev` and proxying `/api/v1/*` and `/healthz` to `127.0.0.1:8100` (`wikime-backend`) and `/` to `127.0.0.1:3001` (`wikime-web`) with unbuffered SSE streaming and multipart upload limits supporting `25 MiB` total payloads.

---

## 10. Verification Criteria Checklist:
1. **Compilation & Packaging**: `pnpm format:check`, `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm build`, and `pnpm test:e2e` pass with exit code `0`.
2. **Container Launch**: Rootless Podman container boots under `node server.js` on port `3000` responding with `HTTP 200`.
3. **Bounded Upload & Review**: `POST /api/v1/ingest` returns `202 Accepted` (`"Upload received—processing."`), `IngestReviewCard` polls visibility-aware until `AWAITING_REVIEW` / `INDEXED` (`"Saved and searchable"`), and drafts are retained on `4xx`/`5xx`.
4. **SSE Consumption & Grounding**: `useChatStream` parses `status`, `token`, `citation`, `no_answer`, `error`, and `done` without duplicate auto-retries, supports Stop generation, and clears caches on logout or workspace change.
5. **Session Isolation**: Access JWT is never stored in `localStorage`; zero production mock fixture imports (`mockAiStream`, `mockHistory`, `MOCK_*`, `INITIAL_MOCK_*`).

## Shared interaction motion (V1_024)

Motion uses CSS (`tw-animate-css` entry utilities and `@keyframes` rules in `app/globals.css`) and the browser Web Animations API with the existing Radix primitives. Shared durations are 120ms feedback, 160ms exit, 240ms dialog/expansion, and 300ms drawer entrance. Reduced motion removes spatial movement.

`MotionDialog` supplies portal presence, scroll locking, focus containment/restoration, and exit animations for search, capture, library, history, manual paste, and mobile navigation. Closed drawers unmount instead of retaining focusable offscreen controls. `Collapse` uses bounded grid-row interpolation with inert closed content for citations, filters, and validation feedback. Existing Radix profile/Think/attachment menus and connected accounts use the same state-driven styles.

Desktop navigation commits its new width once. `useCanvasMotion` translates the main canvas from its previous location without scaling text or recalculating chat layout each frame. It cancels on resize, preference changes, and unmount. The composer retains its bounded min-height transition; streaming tokens do not trigger entrance animations.

Use explicit transition properties, avoid permanent `will-change`, and keep background effects static. Browser motion checks cover opening/closing, repeated use, focus restoration, mobile navigation, and reduced motion. Recorded rAF intervals are diagnostic evidence from the host browser, not a guarantee of frame rate on every device. Measure production builds without concurrent build work and keep screenshot capture outside timing samples.

---

## 11. Marketing Homepage Redesign (`V1_037`)

### 11.1 Scoped Design System & Assets

- **Warm Ivory Palette & Scoped Typography**: Marketing surfaces render inside `.wm-home` on `/` with warm ivory canvas (`#fbfaf7`), near-black headings (`#121212`), muted warm gray body copy (`#5c5b57`), hairline borders (`rgba(18, 18, 18, 0.1)`), soft shadows, and pill CTAs. `Newsreader` (roman `400`–`500` + italic `400`–`500`) and `Inter` (`400`–`600`) are loaded locally via `components/home/fonts.ts` (`next/font/local` from `app/fonts/`) and scoped strictly to `.wm-home`, leaving dark dashboard (`#030308` / `#141415`) and auth styling untouched.
- **Local Optimized Assets (`public/images/home/`)**: All artwork and illustrative previews are served as separate static WebP files without inline base64 data URIs or external runtime CDN requests: `orbit-figure.webp`, `tile-document.webp`, `tile-summary.webp`, `tile-citation.webp`, and the five 16:9 workspace previews (`preview-upload.webp`, `preview-summary.webp`, `preview-library.webp`, `preview-citations.webp`, `preview-conflicts.webp`).

### 11.2 Components & Motion Budgets

- **`HomeNav`**: Non-sticky capsule header (`relative z-40`, `max-w-[1272px]`) anchored at the top of `/` so it scrolls naturally off-screen above when the user scrolls down (`getSectionScrollOffset` returns `0` for non-sticky headers). Features `WikiMeMark`, section links (`Features`, `How it works`, `Sources`, `Pricing`) with white inset pills and 60fps `scrollToHomeSection`, a single right pill (`Try WikiMe` $\rightarrow$ `/login` for visitors; `/chat` for authenticated users), and mobile horizontal touch capsule (`min-h-[44px]`).
- **`HomeFooter` & `HomeFooterWordmark` (`V1_040`)**: Minimalist `#000000` dark editorial footer separated by a `1px solid rgba(255, 255, 255, 0.08)` top divider using local geometric sans-serif `Outfit` (`--font-footer-sans` via `next/font/local`). Pairs left-aligned lowercase `wikime` (`22px`/`26px`) and tagline (`clamp(40px,3.8vw,54px)` desktop / `clamp(32px,8.8vw,38px)` mobile) with a desktop right offset block (`pt-10`) and persistent 2-column mobile grid (`NAVIGATION`: 5 links; `WORKSPACE`: 3 links; zero copyright strips, newsletter inputs, social icons, or cookie rows), anchored above a monumental bottom-cropped (`translateY(34%)`, mobile bleed) 3D satin-blue `wikime` Layered Precision Extruded SVG (`#5B9BFF` $\rightarrow$ `#2563EB` $\rightarrow$ `#0B226B`).
- **`OrbitHero`**: Single-DOM Newsreader heading (`Your second brain,` / italic `ready when you are.`) and subtitle above an independently scaled `1440px` desktop/tablet 3D stage (`339px` cylinder glass cards built from typed React slices with `requestAnimationFrame` rotation outside React state, `46s` ring loop, `6s`/`6.8s` floating cards, `22s` circular badge, `5.5s` connector pulses) and clean normal-flow mobile cards (with top `Get started` / `See how it works` CTAs and manual `Pause motion` button removed). Continuous motion still pauses automatically off-viewport, on hidden tabs, and under `prefers-reduced-motion: reduce`.
- **`OrbitalGalleryHero` & Workflow Strip (`#sources`, `#how-it-works`)**: `~1,000px` desktop stage with `~500px` ring (`35s` synchronized clockwise ring + upright counter-rotating `213x120` 16:9 preview cards across 10 slots), ivory legibility mask (`max-w-[700px]`), mobile horizontal scroll-snap strip of the 5 unique workspace previews (`Illustrative workspace previews.`, without manual `Pause motion` toggle), and the 3-column `Capture` / `Review` / `Recall` strip.

### 11.3 Illustrative Pricing (`PRICING_STATUS = 'ILLUSTRATIVE'`)

- **Provisional Configuration (`components/home/homeConfig.ts`)**: Stores monetary amounts in integer cents (`Pro`: `2000` / `$20`, `Pro Plus`: `10000` / `$100`, `Business`: `100000` / `$1,000`), `ANNUAL_DISCOUNT_PERCENT = 20` (`$16`/`$192`, `$80`/`$960`, `$800`/`$9,600`), and formats values through a single `Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })` helper.
- **Digit & Toggle Motion (`AnimatedPrice`, `PricingSection`)**: `280ms` sliding Monthly/Yearly (`Save 20%`) pill toggle (`cubic-bezier(0.22, 1, 0.36, 1)`), `460ms` right-aligned tabular animation (`480ms` cleanup, `420ms` width transition) restricted to changed characters (`$1,000` $\leftrightarrow$ `$800` without width jumps), `260ms` billing subline fade, single `sr-only` price string for assistive tech, disabled `"Subscriptions coming soon"` card buttons, and explicit `"Illustrative pricing. Plans, limits, and billing are not yet available."` disclosure (bottom CTA removed).
- **Commercial Publication Requirements**: These USD figures remain strictly illustrative and provisional. Before enabling real checkout or publishing commercial terms, finalize storage/usage allowances, tax/currency handling, Terms of Service, Privacy/Billing disclosures, and stripe/payment webhook entitlements outside this UI module.

---

## 12. Authentication Shell Redesign (`V1_038`)

### 12.1 Shared Visual Shell & Fonts

- **Persistent Auth Layout (`app/(auth)/layout.tsx`)**: Renders on a pure `#000000` canvas with `min-h-[100svh]` vertical scrollability (accommodating short viewports and open mobile keyboards), scopes local `Inter` (`components/auth/fonts.ts`, CSS variable `--font-auth-sans`) strictly to the auth route group, and keeps `AuthDotBackground` persistently mounted across `/login`, `/signup`, and `/auth/callback` route navigations without tearing down or restarting the backdrop.
- **Compact `AuthCard` Surface (`components/auth/AuthCard.tsx`)**: Uses a centered `max-w-[400px]` card (`#121212` background, `1px solid #222222` border, `12px` corner radius, `32px`/`24px` padding) topped by a `44px` circular `WikiMeMark` logo container. Form inputs pair `#000` fill, `#333` border, `6px` radius, and `min-h-[44px]` touch targets; primary actions use solid `#ededed` buttons, Google provider actions use transparent `#333`-bordered buttons (`SocialAuthButtons.tsx`), and the card footer renders only the `Back to WikiMe` link without unapproved placeholder legal links.
- **`ModalCard` Policy Exception**: Full-page authentication routes (`/login`, `/signup`, and `/auth/callback` composed with `AuthCard`) are an approved exception to the `ModalCard` standard in Section 5.9.

### 12.2 Canvas 2D Dot-Matrix Animation (`AuthDotBackground.tsx`)

- **Deterministic Square-Dot Grid**: Renders a deterministic Canvas 2D square-dot matrix (`10px` grid spacing, `3px` square dots, varied `[0.3, 0.5, 0.8, 1.0]` opacity palette) with an outward center intro sweep, a `5s` slow twinkle cycle, and a radial center vignette to preserve card contrast—implemented purely with Canvas 2D without Three.js or external scripts.
- **Performance, Visibility & Accessibility Budgets**: Caps device pixel ratio at `2`, throttles frames to `30fps`, executes zero React state updates during animation frames, pauses automatically when the tab is hidden, renders a static frame under `prefers-reduced-motion: reduce`, and falls back to the `.wm-auth-dot-fallback` CSS square-dot grid when a Canvas 2D context is unavailable.

### 12.3 Form Flow, Focus & Transitions

- **Form Structure & Provider Gating**: Combines email/password authentication (`LoginForm.tsx`) and 6-slot Email OTP verification (`SignupFlow.tsx`, `OtpVerificationForm.tsx`) with capabilities-gated Google OAuth positioned below the email form. The separating divider renders conditionally only when at least one OAuth provider is enabled.
- **Validation Focus & Motion Choreography**: Moves focus directly to the first invalid field upon validation failure. Motion uses `320ms` card entrance, `180ms` content fade/rise, `220ms` signup-to-OTP height and fade transition via `AuthStepHeight`, `Collapse` error reveals, and `150ms` interactive control feedback, with spatial movement neutralized under reduced-motion preferences.

---

## 13. UI Polish, 60fps Transitions & Mandatory Motion Principles (`V1_039`)

> **Mandatory Engineering Standard:** Every future frontend engineer modifying or adding UI in `wikime-web` must follow these 60fps transition rules and the **11 Motion & Interaction Principles** below. All animations must use GPU-composited properties (`transform`, `opacity`), respect `prefers-reduced-motion: reduce`, and avoid layout-thrashing loops.

### 13.1 60fps Page & Section Transitions

- **Route Transitions (`PageTransition`, `app/template.tsx`, `app/(dashboard)/template.tsx`, `app/(auth)/template.tsx`)**: Wraps route views in `.wm-page-enter` (`200ms cubic-bezier(0.22, 1, 0.36, 1)` `opacity` + `translate3d(0, 6px, 0)`) alongside `@view-transition { navigation: auto; }` in `app/globals.css`. Persistent shells (`AppShell`/`Sidebar` in `(dashboard)/layout.tsx` and `AuthDotBackground` in `(auth)/layout.tsx`) stay mounted while inner route views glide smoothly at 60fps.
- **Smooth Anchor Scrolling (`scrollToHomeSection`)**: Marketing section links (`Features`, `How it works`, `Sources`, `Pricing`) run an eased `requestAnimationFrame` scroll honoring `scroll-margin-top` and sticky header height, cancelling immediately on manual `wheel`/`touchstart` and jumping directly under `prefers-reduced-motion: reduce`.

### 13.2 The 11 Motion & Interaction Principles

| # | Principle | Standard / Behavior | Current Status in `wikime-web` |
| :---: | :--- | :--- | :--- |
| 1 | **Theme switching** | Reveal the new theme radially from the exact pointer coordinates where the user clicks (`clip-path` circle origin from click `(x, y)`), falling back to instant swap under `prefers-reduced-motion`. | **Not yet used** (themes are route-scoped dark/ivory). Apply this rule whenever a user-facing theme toggle is added. |
| 2 | **Progress indicators** | Connect each completed step continuously to the next so progress feels fluid rather than jumping between isolated pills. | **Active** in `IngestReviewCard` (`data-testid="ingestion-progress-track"` animated connector track linking the 6 ingestion stages). *(Note: `ThoughtChain` remains intentionally untouched per product constraint.)* |
| 3 | **Skeleton load** | When skeleton placeholders are used, fade placeholders smoothly into real content instead of snapping/flashing away in one frame. | **Not yet used** (current views use inline `Loader2` states). Apply crossfade (`opacity`) whenever skeleton loaders are introduced. |
| 4 | **Input feedback** | Show validation/password requirements being met live as the user types, not only after form submission. | **Active** in `SignupFlow` (`data-testid="password-requirement-length"` updates live on every keystroke while preserving submit-time validation). |
| 5 | **Elastic overscroll** | At list scroll boundaries, apply subtle rubber-band resistance and let the container spring back smoothly on release. | **Active** via `hooks/useElasticOverscroll.ts` (`±18px` damped `translate3d` + `280ms` spring-back) attached to `ChatMessageList`, `HistoryDrawer`, and `LibraryDrawer`. |
| 6 | **Swipe actions** | Reveal row/card actions progressively proportional to swipe displacement instead of popping them in all at once. | **Not yet used**. Apply progressive displacement reveal whenever swipeable list rows are introduced. |
| 7 | **Hold to confirm** | For hold-to-confirm destructive actions, render a continuous fill bar during press and cancel cleanly if released too early. | **Not yet used** (current deletes use explicit 2-step click or modal confirmation). Apply fill + early-release cancel if hold-to-confirm is introduced. |
| 8 | **Floating toolbars** | Bring contextual controls close to the user's text selection range rather than anchoring them far away. | **Not yet used** (standard `select-text` + static `CodeBlock` copy button). Apply anchored floating positioning if text-selection actions are introduced. |
| 9 | **Particle feedback** | Give completed tasks a brief, restrained moment of celebration without cluttering the interface. | **Active** via `components/motion/CompletionBurst.tsx` (8 GPU-composited `.wm-particle-dot` particles, `520ms`, hidden under reduced motion) on `IngestReviewCard` (`INDEXED`), `CodeBlock` copy, and `ConflictResolutionDrawer` resolution. |
| 10 | **Multi-selection stacking** | When dragging or staging multiple files, gather them visually into a cohesive stack rather than scattered cards. | **Active** in `PromptInput` (`components/ui/ai-chat-input.tsx`): drag-over renders a fanned multi-card stack (`data-drag-stacking="true"`, `data-drag-count`) and multi-file attachment trays show a `{count} files` stack pill (`data-attachment-stack-count`). |
| 11 | **Empty states** | When the last item disappears or is filtered out, let the empty state enter smoothly and naturally in its place. | **Active** via `.wm-empty-enter` (`240ms` `opacity` + subtle scale/rise) on empty states in `HistoryDrawer`, `LibraryDrawer`, `SearchModal`, `TriageDashboard`, `ConflictResolutionDrawer`, and `AlertStack`. |

---

## 14. Canonical Alert Stack Standard, `/profile` Token Heatmap, `/settings` & Privacy Onboarding (`V1_040`)

> [!IMPORTANT]
> **Mandatory Alert Stack Design Rule:** Whenever any developer or agent implements an alert stack, notification stack, or toast queue in `wikime-web`, **you MUST use `AlertStack` / `AlertCard` (`components/ui/alert-stack.tsx`) and `ALERT_VARIANT_CONFIG`**. Never invent ad-hoc stacked notification cards with mismatched border styles.

### 14.1 Canonical Alert Stack (`components/ui/alert-stack.tsx` & `AppShell.tsx`)
- **Semantic Tokens (`app/globals.css`)**: `--success` (`#4cc38a`) and `--warning` (`#f5a524`) bind cleanly to `--color-success` and `--color-warning` alongside `--color-destructive` (`#e5484d`) and `--color-foreground` (`#f4f4f4`).
- **Matching Border Rule (`ALERT_VARIANT_CONFIG`)**: Every alert card border strictly matches its status/warning icon accent color:
  - `success`: `CircleCheck`, `text-success`, **`border-success`** (`role="status"`)
  - `info`: `Info`, `text-foreground`, **`border-foreground`** (`role="status"`)
  - `warning`: `TriangleAlert`, `text-warning`, **`border-warning`** (`role="alert"`)
  - `error`: `CircleAlert`, `text-destructive`, **`border-destructive`** (`role="alert"`)
- **Layout, Motion & Empty State (`V1_043` Mandatory Rule)**: Every alert card (`AlertCard`) and empty state in `AlertStack` MUST use curvy `rounded-2xl` (`16px`) borders, pure OLED `#000000` surface contrast (`bg-background` mapped to `--background: #000000` in `AlertCard` and explicit `bg-black` on Sonner `<Toaster>`), and smooth `200ms` transitions (`transition-all duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]` alongside `.wm-alert-enter` `200ms`), with `motion-reduce:transition-none` and optional `X` dismiss (`150ms` smooth exit fade before removal; instant under `prefers-reduced-motion: reduce`), plus `"You're all caught up."` empty state with `.wm-empty-enter`. Future alert implementations must preserve these `rounded-2xl`, `bg-black` / `#000000`, and `200ms` transition rules.
- **App-Wide Toaster Alignment**: `AppShell.tsx` configures Sonner `<Toaster unstyled ... />` using `rounded-2xl`, `bg-black`, `duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]`, `ALERT_VARIANT_CONFIG` class names (`!border-success`, `!border-foreground`, `!border-warning`, `!border-destructive`), and custom Lucide icons so every `toast.*` call across drawers, chat, settings, and triage matches `AlertStack`.

```tsx
import { AlertStack, type AlertStackItem } from '@/components/ui/alert-stack';

const items: AlertStackItem[] = [
  { id: 1, variant: 'success', title: 'Changes saved', body: 'Your settings were updated.' },
  { id: 2, variant: 'warning', title: 'Usage nearing limit', body: '85% of quota reached.' },
];

<AlertStack items={items} onDismiss={(id) => dismissItem(id)} />;
```

### 14.2 `/profile` Daily AI Token Usage Heatmap (`components/ui/activity-heatmap.tsx` & `ProfileView.tsx`)
- **Backend & Database Ledger**: Migration `0005_user_preferences_and_token_usage.sql` creates `daily_ai_token_usage` (`(user_id, usage_date)` PK). `wikime-ai` captures upstream `usage` chunks via `stream_options: {"include_usage": true}` (with graceful HTTP 400/422 fallback and `OfflineTiktokenOrFallback` counting), and `wikime-backend` records prompt, completion, total tokens, and requests atomically in `POST /api/v1/chat` `finally:` (for both standard and `temporary=True` chats). `GET /api/v1/usage/tokens?days=365` returns continuously zero-filled daily entries for `ProfileView`.
- **Green `ActivityHeatmap` UI**: Implements contribution-style grid with green intensity palette (`data-level="0..4"`: `#161b22`, `#0e4429`, `#006d32`, `#26a641`, `#39d353` in `activity-heatmap.module.css`), `RollingNumber` & `RiseText` summaries, spring-gliding tooltip (`motion/react`), legend level pinning, keyboard arrow/Home/End/Enter/Escape navigation, `90d`/`6m`/`1y` period selection, and selected-day prompt/completion breakdown.

### 14.3 Dedicated `/settings` Page (`SettingsView.tsx`) & Post-Signup `PrivacyConsentModal`
- **Dedicated `/settings` Route (`app/(dashboard)/settings/page.tsx`)**: Links from `UserAvatar` (`Account Settings`) and `ProfileView` (`Open settings`). (Superseded in V1_042 by scoped `/settings` overview + dedicated `/settings/*` sub-routes.)
- **Post-Signup Privacy Consent (`PrivacyConsentModal.tsx`)**: Rendered in `AppShell.tsx` whenever `isAuthenticated && !privacyNoticeAcknowledged` (set to `false` on new Email+OTP and first-time OAuth signups; backfilled for legacy users). Built strictly on `ModalCard` (`"We value your privacy"`, opt-in `"Share data for testing purposes"` checkbox), persisting to PostgreSQL `users.share_testing_data` and `users.privacy_notice_acknowledged_at` before closing.

---

## 15. V1_042 Dashboard Performance, Personalized Typewriter Hero, DropdownMenu01, Settings AnimatedSidebar Subroutes, Redis Caching & `.page_404`

### 15.1 Zero-Idle-GPU `PlanetaryHorizonBg` & Chat Composer (`V1_042`)
- **Static CSS Backdrop**: Replaces full-viewport animated SVG `<feGaussianBlur>` filters and infinite drift keyframes (`wm-planetary-drift` / `wm-planetary-crest`) in [`components/chat/PlanetaryHorizonBg.tsx`](../components/chat/PlanetaryHorizonBg.tsx) with pre-smoothed layered CSS `radial-gradient` declarations over obsidian `#030308`. Exposes `data-planetary-static="true"` and `data-planetary-paused` with zero idle compositing or GPU wakeups (`0` SVG filters).
- **Audio Visualizer Optimization**: `GlyphMoundVoiceInput` avoids full-frame CSS/canvas blur passes while idle.

### 15.2 Personalized Typewriter Hero (`Hero.tsx`, `heroTemplates.ts`)
- **100 Personalized Prompts**: `resolveHeroFirstName` derives a clean first name from `displayName` or non-generic email prefixes (fallback `"there"`). `getPersonalizedHeroLines` builds 100 concise prompts led by `"Hi {Name}, what's on your mind?"`.
- **Live Typewriter & Caret**: Types (`42ms`/char), holds (`2000ms`), backspaces (`24ms`/char), pauses (`280ms`), and cycles templates with a blinking `.wm-caret-blink` beam (`data-paused` honored on `visibilitychange === 'hidden'` and `isMotionPaused`).
- **Accessibility & Typography**: Keeps an accessible `<span className="sr-only">` inside the `<h1>` alongside `<span aria-hidden="true">` for animated text. `prefers-reduced-motion: reduce` disables animation and caret blinking. Uses AlertStack's `IBM Plex Sans` (`font-sans font-semibold`) instead of light weights.

### 15.3 Unified `AlertStack` Font (`IBM Plex Sans`), `strokeWidth={2}` Icons & `DropdownMenu01`
- **Unified Typography & Stroke Weight**: Dashboard surfaces (`/chat`, `/settings`, `/settings/*`, `/profile`, sidebars, modals, drawers) inherit `AlertStack`'s `IBM Plex Sans` (`--font-sans`, weights `400`/`500`/`600`) for UI labels, badges, counts, and timestamps, removing non-code `font-mono` treatments. Interactive and status icons standardize on `strokeWidth={2}`.
- **Chat Sidebar Cleanup**: `Sidebar.tsx` removes the `Settings` link/button from both collapsed and expanded rails, stabilizes `<UserAvatar>` across rail states without key remounts, prefetches navigation links, and expands the collapsed rail (`data-state="collapsed"`) when clicking anywhere on `<aside>` (`role` / click-to-expand while preserving inner button interactions).
- **Account Submenu (`DropdownMenu01`)**: `UserAvatar.tsx` wraps Radix/shadcn `DropdownMenu` (`components/ui/dropdown-menu.tsx`) and `Avatar` (`components/ui/avatar.tsx`) with bottom-slide fade transitions (`w-64 rounded-2xl`), active green presence indicator, and five entries: `My Profile` (`/profile`), `My Subscription` (`/settings/subscription`), `My Invoice` (`/settings/subscription#invoices`), `Account Settings` (`/settings`), and destructive `Signout`.

### 15.4 BeUI `AnimatedSidebar`, Dedicated `/settings/*` Subroutes & Profile Cleanup
- **Dedicated Settings Sidebar (`SettingsSidebarShell.tsx` + `animated-sidebar.tsx`)**: Inside `AppShell.tsx`, `/profile` and `/settings*` render `SettingsSidebarShell` instead of the Chat `Sidebar`. Exposes strictly 5 Settings items (`Profile` $\rightarrow$ `/settings/profile`, `Accounts` $\rightarrow$ `/settings/account`, `Privacy` $\rightarrow$ `/settings/privacy`, `Manage subscriptions` $\rightarrow$ `/settings/subscription`, `Export / import data` $\rightarrow$ `/settings/data`), a `"Back to chat"` link (`/chat`), and `<UserAvatar circle />` in the footer, using `motion/react` shared layout highlights (`shared-layout-bg.tsx`) and mobile drawer portals.
- **Scoped `/settings` Overview**: `SettingsView.tsx` displays only **Connected accounts** and **Privacy testing data** controls.
- **Dedicated Sub-Route Views**: `/settings/profile` (identity card + link to `/profile` token heatmap), `/settings/account` (editable `display_name` + Verified badge + `ConnectedAccountsSection`), `/settings/privacy` (Testing data toggle + Temporary chat mode toggle), `/settings/subscription` (Workspace `Personal Preview` status, illustrative plans from `homeConfig`, and `#invoices` empty state), and `/settings/data` (real workspace JSON export via `listMemories` + `listConversations` and document import into ingest drafts).
- **Cleaned `/profile` View**: `ProfileView.tsx` removes the `Personal · owner` workspace pill and `"Select a day on the calendar to inspect total, prompt, completion tokens, and request counts."` helper text while keeping summary cards, the `ActivityHeatmap` (memoized cells + `font-sans`), and on-click day breakdown.

### 15.5 Browser + Server Redis Caching Architecture
- **Client Cache (`QueryProvider.tsx` & `ConnectedAccountsModal.tsx`)**: Extends TanStack Query `staleTime` to `2m` (`gcTime: 10m`), persists whitelisted user/workspace-scoped queries (`token-usage`, `auth-identities`, `conversations`, `conflicts`, `dead-reports`) under `wikime_qcache:v1:{userId}:{workspaceId}` in `sessionStorage` (`5m` max age, cleared immediately on workspace/user switch or `clearAuth()` logout via `registerSessionCacheClearer`), runs idle background prefetching (`400ms`), and uses Next.js `<Link prefetch>` + `router.prefetch?.()`.
- **Server-Only Redis (`wikime-backend/app/cache.py` & `wikime-redis`)**: `wikime-backend` collapses `get_auth_context` to a single `LEFT JOIN LATERAL` SQL query and adds async Redis read-through caching (with optional `zlib` compression, fail-open local fallback, weak `ETag` `304`, and `Cache-Control: private, max-age=30, stale-while-revalidate=60` on `/identities`, `/usage/tokens`, and `/conversations`). Production host `alpha-home-01` runs a dedicated local `wikime-redis` container (`redis:7.4-alpine --save "" --maxmemory 128mb --maxmemory-policy allkeys-lru`).

### 15.6 `.page_404` Public Not-Found Page (`components/ui/page-404.tsx`)
- Replaces the ghost illustration on `app/not-found.tsx` with the `.page_404` layout: pure white background (`bg-white`), `Arvo` serif font (`next/font/local` `arvo-400-latin.woff2` & `arvo-700-latin.woff2`), large `404` heading (`80px`), locally bundled caveman artwork (`public/images/404-caveman.gif`, zero external CDN dependency), `"Look like you're lost"`, `"the page you are looking for not available!"`, and green `#39ac31` `Go to Home` link pointing to `/`.

---

## 16. V1_043 OLED Black Theme, 5h & Weekly Rate-Limit Meters & Gauges, Non-Collapsible Settings Search Sidebar, Smooth Chat Sidebar Motion & Curvy AlertStack

### 16.1 Pure OLED `#000000` Palette Tokens
- **Global & Shell Surface Tokens (`app/globals.css`)**: Migrates authenticated dashboard surfaces (`/chat`, `/profile`, `/settings`, `/settings/*`), sidebars, and `DropdownMenu01` popovers to pure OLED black (`#000000`) with stepped obsidian card surfaces:
  - `--bg-rail: #000000`, `--bg-page: #000000`, `--bg-card: #050505`, `--bg-raised: #0d0d0f`, `--bg-hover: #141418`.
  - `--gx-canvas: #000000`, `--gx-sidebar: #000000`, `--gx-composer: #0a0a0d`, `--gx-pill: #141418`, `--gx-active-row: #111114`, `--gx-border: #1e1e24`, `--gx-pill-border: #2c2c34`.
  - `--background: #000000`, `--card: #000000`, `--popover: #000000`, `--secondary: #0f0f12`, `--muted: #0f0f12`, `--ui-accent: #141418`, `--border: #1f1f24`, `--input: #1f1f24`.
- **Component Alignment**: `AppShell.tsx` (`bg-black` root and `<main>`), `Sidebar.tsx` (`bg-black` desktop `<aside>` and mobile drawer), `AnimatedSidebar` (`bg-[#000000]`), `SettingsSidebarShell.tsx` (`bg-[#000000]` inset, header, and search input), and `DropdownMenuContent` (`bg-black rounded-2xl border-[var(--border-strong)]`) enforce uniform pure black contrast.

### 16.2 `RateLimitMeter` & Rolling 5-Hour / Weekly Telemetry
- **Backend & Database Windows**: Migration `0006_token_usage_windows.sql` adds `ai_token_usage_events` (indexed by `(user_id, created_at DESC)`) to compute rolling **5-hour (`50,000` tokens)** and **7-day weekly (`500,000` tokens)** usage quotas alongside daily totals. `GET /api/v1/usage/tokens*` exposes `five_hour_limit` and `weekly_limit` (`TokenLimitWindowDTO`) backed by Redis read-through caching.
- **`RateLimitMeter` (`components/ui/rate-limit-meter.tsx`)**: Renders OLED surface cards (`bg-[#050505]`, `border-[var(--border-hairline)]`, `rounded-2xl`) using `rate-limit-meter-utils/{fmt,motion,styles}.ts`, displaying animated `Fmt` remaining/limit counters, a `role="progressbar"` fill bar, relative reset countdown, and optional burn-rate exhaustion projection.
- **`ProfileView.tsx` Usage Limits**: Removes the `"Open settings"` button from `/profile` and displays both `"5-hour limit"` and `"Weekly limit"` `RateLimitMeter` cards inside `<section aria-label="Usage limits">` directly above the `ActivityHeatmap`.

### 16.3 Slider-Free `Gauge` & Usage Limit Surfaces (`components/ui/gauge.tsx`)
- **Pure SVG `Gauge` & Threshold Ramp**: Implements a slider-free circular SVG arc `Gauge` with `getUsageLimitColor(percentRemaining)` remaining-% thresholds:
  - `> 75%` remaining $\rightarrow$ Green (`#22c55e`)
  - `> 50%` remaining $\rightarrow$ Blue (`#3b82f6`)
  - `> 25%` remaining $\rightarrow$ Yellow / Amber (`#f59e0b`)
  - `<= 25%` remaining $\rightarrow$ Red (`#dc2626`)
  - `resolveTokenLimitWindows` parses `five_hour_limit` / `weekly_limit` DTOs and falls back cleanly to `today_tokens` / trailing 7 entries of `days` when absent.
- **`UserAvatar` `DropdownMenu01` (`WeeklyLimitCard`)**: Replaces the removed `"My Invoice"` menu item with a non-navigating, display-only `WeeklyLimitCard` (`data-slot="weekly-limit-card"`, `bg-black rounded-xl`) combining a `"Weekly limit"` + `% left` label and thin `h-1.5` pill `role="progressbar"` on the left with a `Gauge` (`size={34}`) on the right.
- **Chat `Sidebar` Footer Usage Menu**: Places a clickable Usage limits `Gauge` (`aria-label="Usage limits"`, `size={32}`) directly above `<UserAvatar>` in the `Sidebar` footer (kept in a stable React tree position across collapsed/expanded rail states so open menus never unmount). Clicking opens an OLED `DropdownMenuContent` (`w-72 rounded-2xl bg-black`) displaying `"5-hour limit"` and `"Weekly limit"` progress bars + token counts (`tokens left`) alongside a `Gauge` and a `"View full usage & heatmap"` link to `/profile`.

### 16.4 Non-Collapsible `SettingsSidebarShell` & Live Settings Search
- **`collapsible="none"` Desktop Shell**: `SettingsSidebarShell.tsx` sets `collapsible="none"` on desktop `AnimatedSidebar` (omitting `AnimatedSidebarRail` and desktop collapse/expand buttons while preserving the `< md` mobile drawer trigger/close).
- **Cleaned Header & Live Search**: Removes the `"WikiMe"` brand header, `"Settings"` sidebar heading, and `"Back to chat"` link. Replaces them with a borderless (`border-0 bg-transparent`) `"Back to app"` link (`Undo2` icon, `href="/chat"`) and a live `"Search settings"` `<input type="search">` (`bg-[#000000] rounded-xl`, clear `X` button) that filters the 5 settings routes by label and keyword and shows `"No matching sections"` when empty.

### 16.5 Smooth Chat `Sidebar` Motion, Iconography & `MicIcon`
- **Bolder Curvier Icons**: Upgrades Chat `Sidebar` header and nav icons to `w-[22px] h-[22px]`, `strokeWidth={2.4}`, `strokeLinecap="round"`, `strokeLinejoin="round"` (`Filter` at `w-5 h-5`, `strokeWidth={2.4}`).
- **Rail Expansion & Collapse**: Removes the `PanelLeftOpen` `"Expand sidebar"` rail button while preserving click-anywhere-on-collapsed-`<aside>` expansion (ignoring clicks inside `[data-slot="dropdown-menu-trigger"]` and `[data-slot="dropdown-menu-content"]`) and the `"Collapse sidebar"` (`PanelLeftClose`) button when expanded.
- **60fps `motion.aside` Width Transition**: Animates desktop `<aside>` width natively (`272px` $\leftrightarrow$ `64px` over `0.28s ease-[0.22, 1, 0.36, 1]`, `0.01s` under `prefers-reduced-motion: reduce`) paired with an `0.18s` opacity crossfade on inner rail/nav content. `flex-1` main canvas tracks width natively without FLIP transform jitter, retiring `useCanvasMotion` (`hooks/useCanvasMotion.ts`) to a lightweight `useRef<HTMLElement>(null)` hook.
- **Thinner `MicIcon` (`components/ui/ai-chat-input.tsx`)**: Refines `MicIcon` stroke weight to `strokeWidth="1.4"` for lighter visual balance inside `PromptInput`.

### 16.6 Curvy OLED `AlertStack` & `Toaster`
- Standardizes `AlertCard` (`components/ui/alert-stack.tsx`) and Sonner `<Toaster>` (`AppShell.tsx`) on `rounded-2xl` (`16px` curvy corners), `#000000` OLED contrast (`bg-background` / `bg-black`), and `200ms` cubic-bezier transitions (`duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]`, `motion-reduce:transition-none`) as documented in Section 14.1.

---

## 17. V1_049 Intent-Aware Chat, Unified Upload Workspace, Functional Model Routing & Wide Privacy Modal

- **Intent-Gated Progress (`StreamingMessage.tsx`, `useChatStream.ts`)**: Before `intent` SSE arrives, `StreamingMessage` renders a compact neutral `chat-pending-intent` dot rather than flashing `ThoughtChain`. Greetings, casual conversation, save proposals, and simple clarifications (`show_progress=false`) omit `ThoughtChain`; general questions and grounded memory questions reveal only relevant user-facing `font-sans` steps (`Understanding your question`, `Checking your saved knowledge`, `Preparing your answer`).
- **Canonical `/chat/[chatId]` (`app/(dashboard)/chat/layout.tsx`, `ChatWorkspace.tsx`)**: Persistent workspace controller shared across `/chat` and `/chat/[chatId]` (`32` lowercase hex chars). Updating the URL via `window.history.replaceState` on the `conversation` SSE event never remounts the workspace or aborts the stream; reload/deep links hydrate both `messages` and conversation-scoped `ingests`.
- **Unified `/upload` & Public Stage Projection (`ChatWorkspace.tsx`, `IngestReviewCard.tsx`, `lib/ingestDisplay.ts`)**: Explicit `'idle' | 'upload_entry' | 'submitting' | 'active'` lifecycle unmounts `<Hero />` on `/upload` while keeping one `<ChatComposer />` mounted. Review uses inline `ThoughtChain` (`Parsing` -> `Review` -> `Done` / `Could not finish`), collapsing into a compact `"Saving…"` card on confirmation while background indexing runs. Supports 47 document/code/text extensions plus `Dockerfile` and `Makefile`.
- **NVIDIA Profiles & Effort Persistence (`ai-chat-input.tsx`, `ChatComposer.tsx`)**: Uses capability-backed `Nemotron 3.5 Lightning 30B` (default `Low`) and `Nemotron 3.5 Super VL 120B` (default `High`), retaining per-profile effort choices via `PATCH /api/v1/auth/preferences` and synchronizing `ThinkMenu`. The menu shows a locally cached [Simple Icons NVIDIA brand mark](https://simpleicons.org/?q=nvidia) and selects by stable profile ID.

## V1_054 Chat UI polish

- Accepted chat prompts clear from the composer when streaming starts; rejected commands and failed ingest submissions retain their drafts.
- The sidebar nav keeps native scrolling and shows a thin, arrowless scrollbar thumb only while scrolling.
- The sidebar usage circle shows weekly percent used, with the same value in the button's accessible name.
- **Wide Compact `PrivacyConsentModal` (`modal-card.tsx`, `PrivacyConsentModal.tsx`)**: Scoped `size="wide"` (`max-w-[720px]`, `w-[calc(100vw-32px)]`) `compact` `ModalCard` variant used exclusively by `PrivacyConsentModal`, rendering a 2-column feature grid and horizontal action row at `sm:` (`>=640px`) and 1-column layout below `640px`.
