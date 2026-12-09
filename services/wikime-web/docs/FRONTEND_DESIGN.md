# Frontend Technical Design & Architecture Specification: `wikime-web`

> **Document Type:** Technical Design Document (TDD) & Architectural Specification  
> **Target Audience:** Principal Engineers, Frontend Engineers, DevOps Engineers  
> **Status:** Approved / Active Specification  
> **Master Phase:** `PHASE_07: Client Web App & Presentation Edge` (`STEP_07_01` through `STEP_07_07`)

---

## 1. System Mission & Core Requirements

`wikime-web` is the presentation edge and primary human interaction client for **WikiMe (E-Brain)** — an autonomous, proactive second-brain knowledge management and conversational recall platform.

The web client operates strictly as an ergonomic, responsive user layer. It delegates all compute-intensive operations (scraping, transcriptions, LLM inference, embedding generation, vector indexing) to backend services through the central WikiMe API Gateway.

### Core Functional Capabilities:
1. **Sub-Second Knowledge Capture (`QuickCaptureBar`)**: Global omnibar (`Cmd/Ctrl + K`) providing `< 200ms` optimistic feedback (toast notifications) while asynchronously submitting content.
2. **Conversational Recall with Real-Time Streaming (`ChatStreamView`)**: Token-by-token Server-Sent Events (SSE) streaming with autoscroll, expandable source provenance/citation cards, and human-in-the-loop (HITL) action confirmation modals.
3. **Rich Typography & Mathematical Formula Rendering**: High-fidelity CommonMark/GFM markdown rendering, LaTeX mathematical expressions (inline and display matrices via KaTeX), and syntax-highlighted code fences with dual-theme support and 1-click copy.
4. **Interactive Side-by-Side Conflict Reconciliation (`ConflictResolutionDrawer`)**: Visual diffing of contradictory or overlapping memories with 4 distinct resolution actions (`OVERWRITE_OLD`, `STORE_DUPLICATE`, `SYNTHESIZE_MERGE`, `DISCARD_NEW`).
5. **Dead-Letter Scrape Recovery (`TriageDashboard`)**: Diagnostic dashboard for failed web scrapes (`status: "SCRAPE_FAILED"`) offering manual text/transcript fallback input to bypass paywalls and anti-bot defenses without violating zero-bypass policies.
6. **Client Authentication & Multi-Tenant Session Management (`BrowserAuthStore`)**: In-memory JWT storage, HttpOnly refresh cookies, `session_id` conversational continuity across page reloads, and multi-tenant workspace routing (`X-Workspace-Id`, `X-Org-Id`).

---

## 2. Technology Stack & Architectural Decision Records (ADRs)

### 2.1 Technology Decision Matrix

| Layer | Selected Technology | Version | Rationale & Why Alternatives Were Rejected |
| :--- | :--- | :--- | :--- |
| **Framework** | **Next.js (App Router)** | 15.x / React 19 | Industry-standard React ecosystem, superior Server-Side Rendering (SSR) for static/typography shells, built-in standalone Docker output, excellent route group isolation. *Rejected SvelteKit/Remix due to narrower community ecosystem and third-party library availability.* |
| **Styling Engine** | **Tailwind CSS** | v4.x | CSS-first configuration using `@theme`, native OKLCH color space support, zero build-step overhead, and no bulky `tailwind.config.js`. |
| **UI Primitives** | **Radix UI** | Latest | Unstyled, fully accessible (WAI-ARIA compliant) headless primitives for dialogs, sheets, tooltips, and dropdowns. |
| **Component System**| **Shadcn/UI** | Latest | Code is copied directly into `components/ui`, providing 100% ownership and zero vendor lock-in. |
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
| **Deployment** | **Docker (Standalone)** | Node 22 Alpine | Next.js `output: 'standalone'` bundle deployed on a VPS behind an Nginx reverse proxy. |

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

    subgraph VPS ["VPS Container Host"]
        ReverseProxy["Nginx / Caddy Proxy (proxy_buffering off)"]
        WebDocker["wikime-web Container (Port 3000)<br/>Node 22 Standalone"]
        GatewayDocker["FastAPI Gateway Container (Port 8000)<br/>/api/v1/*"]
    end

    subgraph InternalMesh ["Internal Backend Microservices (Private Mesh)"]
        Synthesizer["AI Synthesizer (LLM / Embeddings)"]
        Workers["Ingestion Workers (Playwright / yt-dlp)"]
        VectorDB[("Qdrant / PostgreSQL")]
    end

    BrowserUI -->|"HTTPS (Port 443)"| ReverseProxy
    ReverseProxy -->|"Proxy /"| WebDocker
    ReverseProxy -->|"Proxy /api/v1/*"| GatewayDocker

    Omnibar -->|"POST /api/v1/ingest (REST)"| GatewayDocker
    ChatSSE -->|"POST /api/v1/chat (SSE Stream)"| GatewayDocker
    ChatSSE -->|"POST /api/v1/actions/:id/confirm (REST)"| GatewayDocker
    Conflicts -->|"GET & POST /api/v1/conflicts (REST)"| GatewayDocker
    Triage -->|"GET & POST /api/v1/dead-reports (REST)"| GatewayDocker
    AuthStore -->|"POST /api/v1/auth/login & refresh (REST)"| GatewayDocker

    GatewayDocker -.->|"Internal gRPC / Streams"| Synthesizer
    GatewayDocker -.->|"Queue Ingest Jobs"| Workers
    Synthesizer -.->|"Vector Search"| VectorDB
    Workers -.->|"Store Structured Entities"| VectorDB
```

### 3.2 Protocol Boundary Rules:
* **Browser ⇄ API Gateway (`/api/v1/*`)**: Exclusively **HTTP/1.1 or HTTP/2 REST** (JSON) and **Server-Sent Events (SSE)**.
* **Internal Services (FastAPI ⇄ Microservices)**: **gRPC** and **Redis Pub/Sub** operate strictly within the internal VPS network. **gRPC is never exposed to the client browser.**
* **Reverse Proxy SSE Buffering**: Nginx must be configured with `proxy_buffering off;` and `proxy_set_header X-Accel-Buffering "no";` to prevent proxy chunk buffering during real-time token streaming.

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
│   ├── page.tsx                       # Public home page (/) visible to guests & signed-in users
│   ├── globals.css                    # Tailwind v4 @theme OLED Black design tokens & reduced-motion rules
│   ├── (auth)/
│   │   ├── layout.tsx                 # Centered card layout for authentication
│   │   ├── login/page.tsx             # Login view (email, password, gated Google/GitHub OAuth)
│   │   ├── signup/page.tsx            # Two-step email signup & 6-slot OTP verification view
│   │   └── auth/callback/page.tsx     # One-use OAuth exchange code handoff (/auth/callback)
│   ├── (dashboard)/
│   │   ├── layout.tsx                 # Authenticated layout with Sidebar & Shell
│   │   ├── chat/page.tsx              # Authenticated workspace entry (ChatStreamView)
│   │   ├── triage/page.tsx            # TriageDashboard view for dead-letter scrapes
│   │   └── conflicts/page.tsx         # Dedicated full-page conflict reconciliation
│
├── components/
│   ├── ui/                            # Shadcn/UI primitives (owned in codebase)
│   │   ├── button.tsx
│   │   ├── input.tsx
│   │   ├── textarea.tsx
│   │   ├── dialog.tsx
│   │   ├── sheet.tsx                  # Radix Drawer / Slide-over primitive
│   │   ├── dropdown-menu.tsx
│   │   ├── badge.tsx
│   │   ├── tooltip.tsx
│   │   ├── separator.tsx
│   │   └── skeleton.tsx
│   ├── layout/
│   │   ├── AppShell.tsx               # Primary layout container
│   │   ├── Sidebar.tsx                # Collapsible navigation drawer
│   │   ├── Header.tsx                 # Workspace switcher, breadcrumbs, theme toggle
│   │   └── ThemeToggle.tsx            # Dark/light mode switcher
│   ├── auth/
│   │   ├── LoginForm.tsx              # Form validation and login mutation
│   │   ├── SignupForm.tsx             # Email OTP signup initiation form
│   │   ├── OtpVerificationForm.tsx    # 6-slot OTP entry, paste, and 60s resend countdown
│   │   ├── SocialAuthButtons.tsx      # Capabilities-gated Google & GitHub OAuth actions
│   │   ├── ConnectedAccountsModal.tsx # Authenticated OAuth linking / unlinking modal
│   │   └── LoginModal.tsx             # In-session re-authentication modal
│   ├── home/
│   │   └── LandingPage.tsx            # Public / landing page with honest preview/live framing & Open WikiMe CTA
│   ├── capture/
│   │   └── QuickCaptureBar.tsx        # Sub-200ms omnibar (Cmd/Ctrl + K)
│   ├── chat/
│   │   ├── ChatStreamView.tsx         # SSE message container with bottom-pinned autoscroll
│   │   ├── ChatMessage.tsx            # Formatted user and assistant message bubbles
│   │   ├── ChatInput.tsx              # Multiline prompt composer with keyboard dispatch
│   │   ├── CitationCard.tsx           # Collapsible source provenance footer card
│   │   ├── StreamingMessage.tsx       # Live token assembler with typing cursor
│   │   └── ActionConfirmModal.tsx     # HITL confirmation modal for destructive tool calls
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
│   ├── useChat.ts                     # SSE stream consumer hook (@microsoft/fetch-event-source)
│   ├── useQuickCapture.ts             # Fire-and-forget ingestion mutation with sub-200ms toast
│   ├── useConflicts.ts                # TanStack Query hook for GET / POST /api/v1/conflicts
│   ├── useDeadReports.ts              # TanStack Query hook for GET / POST /api/v1/dead-reports
│   └── useAuth.ts                     # Login/logout operations and auth state selectors
│
├── stores/
│   ├── authStore.ts                   # Zustand: in-memory JWT, session_id, workspace_id, org_id
│   ├── chatStore.ts                   # Zustand: in-flight stream buffer, citations tray, message turns
│   └── uiStore.ts                     # Zustand: omnibar open/close, sidebar collapse state
│
├── lib/
│   ├── api.ts                         # Typed fetch client with auth injection and refresh interceptor
│   ├── sseClient.ts                   # fetchEventSource wrapper with Bearer token authentication
│   ├── dtos.ts                        # TypeScript DTO schemas (SharePayloadDTO, ChatQueryDTO, etc.)
│   ├── constants.ts                   # API routes, event names, conflict action enums
│   └── utils.ts                       # Input classifier (URL vs. text), cn() class merger
│
└── providers/
    ├── QueryProvider.tsx              # TanStack QueryClientProvider + Devtools
    ├── ThemeProvider.tsx              # next-themes Dark/Light mode wrapper
    └── AuthGuard.tsx                  # Client route guard protecting authenticated routes
```

---

## 5. Component Deep-Dives & Behavioral Sequences

### 5.1 Sub-Second Quick Capture Omnibar (`QuickCaptureBar`)

#### Architectural Objective:
Provide a distraction-free, instantaneous ingestion interface accessible from anywhere via `Cmd/Ctrl + K`.

#### Interaction & Execution Sequence:
1. User enters text or pastes a URL and presses `Enter`.
2. **Synchronous Step 1 (< 2ms)**: Sonner toast triggers immediately: *"Saved! Will be searchable shortly."*
3. **Synchronous Step 2 (< 1ms)**: Input composer resets to empty and closes.
4. **Asynchronous Background Step 3**:
   - String is inspected: If starting with `http://` or `https://`, payload is typed as `SharePayloadDTO` (`content_type: "url"`). Otherwise, typed as `ManualNoteDTO` (`content_type: "manual_note"`).
   - Sent via `POST /api/v1/ingest`.
   - `202 Accepted`: Background job queued; no further user intervention needed.
   - `200 OK (already_indexed)`: Toast updates gracefully: *"Content already indexed in brain."*
   - Network failure: Toast shows retry action without interrupting browsing.

```mermaid
flowchart TD
    A["User triggers Cmd+K or focuses Omnibar"] --> B["User enters link or note"]
    B --> C{"Classifier: URL vs Text?"}
    C -->|"Starts with http:// or https://"| D["Construct SharePayloadDTO"]
    C -->|"Plain text or markdown"| E["Construct ManualNoteDTO"]
    D --> F["1. Trigger Sonner Toast (< 2ms): 'Saved! Will be searchable shortly.'"]
    E --> F
    F --> G["2. Synchronously clear input field & blur (< 1ms)"]
    G --> H["3. Background dispatch: POST /api/v1/ingest"]
    H --> I{"Gateway Response"}
    I -->|"202 Accepted (queued)"| J["Silent Background Ingestion"]
    I -->|"200 OK (already_indexed)"| K["Update Toast: 'Content already indexed in brain'"]
    I -->|"4xx / 5xx Network Error"| L["Render Non-Intrusive Retry Toast"]
```

---

### 5.2 Real-Time Conversational Chat View (`ChatStreamView`)

#### Architectural Objective:
Deliver low-latency conversational recall with streaming tokens, interactive provenance citation cards, and human-in-the-loop action confirmations.

#### Event Stream Channels:
* `event: token`: Emits textual token increments. Appended directly to `chatStore.streamBuffer`.
* `event: citation`: Emits source provenance metadata (`item_id`, `title`, `url`, `similarity`, `snippet`). Mounted to the citation tray at the bottom of the assistant message.
* `event: confirm_action`: Emits sensitive tool call invocations (e.g., `delete_memory`). The UI suspends stream completion and mounts `ActionConfirmModal`. The user confirms or cancels, dispatching `POST /api/v1/actions/:id/confirm`.
* `event: error`: Emits backend execution errors without tearing down existing conversational turns.
* `event: done`: Closes the event stream, flushes `streamBuffer` into the permanent messages array, and clears stream state.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant View as ChatStreamView
    participant Hook as useChat (SSE Hook)
    participant Client as @microsoft/fetch-event-source
    participant GW as FastAPI Gateway (/api/v1/chat)

    User->>View: Enters query ("What architectural patterns did I save?")
    View->>Hook: triggerChat(query)
    Hook->>Hook: Optimistically append user message to chatStore
    Hook->>Client: Open POST /api/v1/chat with ChatQueryDTO
    Note over Client: Injects Authorization: Bearer <JWT><br/>Injects X-Workspace-Id & X-Org-Id

    GW-->>Client: HTTP 200 OK (Transfer-Encoding: chunked, text/event-stream)

    loop Event Processing
        alt event: token
            GW-->>Client: event: token (data: {"token": "Based"})
            Client->>Hook: onmessage -> appendTokenChunk("Based")
            Hook->>View: Update virtual DOM & pin scroll to bottom
        else event: citation
            GW-->>Client: event: citation (data: {title, url, similarity, snippet})
            Client->>Hook: onmessage -> addCitation(data)
            Hook->>View: Mount collapsible citation card
        else event: confirm_action
            GW-->>Client: event: confirm_action (data: {action_id, message, tool_name})
            Client->>Hook: onmessage -> setConfirmModal(data)
            Hook->>View: Present ActionConfirmModal
            User->>View: Clicks "Confirm Deletion"
            View->>GW: POST /api/v1/actions/:id/confirm
        else event: error
            GW-->>Client: event: error (data: {message})
            Client->>Hook: onmessage -> displayInlineError()
        end
    end

    GW-->>Client: event: done (data: {"status": "complete"})
    Client->>Hook: onclose -> commitTurn()
    Hook->>View: Finalize assistant message in chatStore
```

---

### 5.3 Rich Typography & Mathematical Formula Rendering

#### Processing Pipeline:
Raw streaming chunks $\rightarrow$ `react-markdown` $\rightarrow$ `remark-gfm` (tables, task checklists) $\rightarrow$ `remark-math` (identifies `$...$` and `$$...$$`) $\rightarrow$ `rehype-katex` (synchronous LaTeX HTML output) $\rightarrow$ `rehype-shiki` (syntax highlighting) $\rightarrow$ Sanitized React DOM.

#### Code Block Specifications:
* Header bar displaying detected language tag (e.g., `python`, `typescript`, `sql`, `bash`).
* Dual theme support matching active light/dark state.
* 1-click clipboard copy button with visual state transition (Checkmark icon + Sonner confirmation).

---

### 5.4 Conflict Resolution Drawer (`ConflictResolutionDrawer`)

#### Architectural Objective:
Resolve knowledge contradictions or high partial overlaps flagged by the backend (`status: "PENDING_CONFLICT_RESOLUTION"`).

#### Comparison Interface:
* **Left Pane (Existing Memory)**: Title, source URL, indexed timestamp, and stored entity summary/body.
* **Right Pane (Incoming Claim)**: Incoming title, source URL, submission timestamp, semantic similarity score (e.g., `0.89`), and conflict category badge (`EXACT_OVERLAP`, `HIGH_PARTIAL_OVERLAP`, `FACTUAL_CONTRADICTION`).
* **Resolution Actions Bar**:
  1. `OVERWRITE_OLD`: Purges the older record; stores the incoming memory.
  2. `STORE_DUPLICATE`: Retains both records independently in vector storage.
  3. `SYNTHESIZE_MERGE`: Commands backend AI Synthesizer to merge records into a consolidated entity.
  4. `DISCARD_NEW`: Rejects the incoming claim, preserving the existing record.
* Dispatches to `POST /api/v1/conflicts/:id/resolve`, optimistically removing the resolved item from the drawer.

---

### 5.5 Dead Reports Triage Dashboard (`TriageDashboard`)

#### Architectural Objective:
Diagnostic interface for failed web scrapes (`GET /api/v1/dead-reports`, `status: "SCRAPE_FAILED"`). In adherence with WikiMe rules, automated CAPTCHA bypassing is prohibited.

#### Features:
* Lists failed URLs with diagnostic metadata: HTTP status code (`403 Forbidden`, `429 Too Many Requests`), failure timestamp, and scraper retry counts.
* **Manual Paste Drawer**: Expandable panel allowing users to paste raw text or video transcripts directly from their browser.
* **Submission**: Dispatches to `POST /api/v1/dead-reports/:id/resolve`, routing content directly to AI Structuring & Vectorization (Flow A), bypassing the scraping stage entirely.

---

### 5.6 Public Home (`/`), Authentication & Multi-Tenant Session Management (`BrowserAuthStore` & `AuthGuard`)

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

```typescript
// --- INGESTION DTOS ---
export interface SharePayloadDTO {
  user_id: string;
  source_url: string;
  raw_text: null;
  content_type: "url";
  client_timestamp: string; // ISO-8601
}

export interface ManualNoteDTO {
  user_id: string;
  source_url: null;
  raw_text: string;
  content_type: "manual_note";
  client_timestamp: string; // ISO-8601
}

// --- CHAT & SSE DTOS ---
export interface ChatQueryDTO {
  user_id: string;
  session_id: string;
  query: string;
  client_timestamp: string;
}

export interface CitationItemDTO {
  item_id: string;
  title: string;
  url: string | null;
  similarity: number;
  snippet: string;
}

export interface ActionConfirmEventDTO {
  action_id: string;
  tool_name: string;
  message: string;
  target_item_id?: string;
}

// --- CONFLICT RESOLUTION DTOS ---
export type ConflictResolutionAction =
  | "OVERWRITE_OLD"
  | "STORE_DUPLICATE"
  | "SYNTHESIZE_MERGE"
  | "DISCARD_NEW";

export type ConflictType = "EXACT_OVERLAP" | "HIGH_PARTIAL_OVERLAP" | "FACTUAL_CONTRADICTION";

export interface ConflictItemDTO {
  conflict_id: string;
  conflict_type: ConflictType;
  similarity_score: number;
  reason: string;
  detected_at: string;
  existing_record: {
    item_id: string;
    title: string;
    summary: string;
    content: string;
    source_url?: string;
    indexed_at: string;
  };
  incoming_record: {
    item_id: string;
    title: string;
    summary: string;
    content: string;
    source_url?: string;
    submitted_at: string;
  };
}

// --- DEAD REPORTS DTOS ---
export interface DeadReportDTO {
  id: string;
  user_id: string;
  source_url: string;
  error_code: string;
  error_message: string;
  retry_count: number;
  failed_at: string;
  status: "SCRAPE_FAILED";
}

export interface ResolveDeadReportPayloadDTO {
  raw_text: string;
  title?: string;
}
```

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
* **Composer Geometry**: `max-width: 760px`, `rounded-2xl` (`16px`) outer frame with `8px` (`p-2`) padding and `rounded-lg` (`8px`) inner controls (`outer - padding = inner`), surface `#19191B`, border `1px solid rgba(237, 237, 237, 0.08)`, focus border `--accent-border`.
* **Typography Stack & Scale**:
  - Sans: `IBM Plex Sans`, system sans (`400` and `500` weights); Mono: `IBM Plex Mono`, `"SFMono-Regular", Consolas, Menlo, monospace` (`tabular-nums`). Minimum UI text size is `12px` (`text-xs`).

### 8.4 CSS Design Tokens (`app/globals.css`)

```css
@import "tailwindcss";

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
}
```

---

### 8.5 Dashboard Shell Tokens & States (`--gx-*`, V1_022)

The signed-in dashboard shell (sidebar, `/chat`, composer, floating controls) uses a scoped `--gx-*` token set so login, landing, triage and conflict surfaces keep the Graphite tokens above. Depth comes from layered matte surfaces, never drop shadows.

| Token | Value | Use |
| :--- | :--- | :--- |
| `--gx-canvas` | `#0B0C0E` | Main canvas and collapsed rail |
| `--gx-sidebar` | `#17181A` | Expanded sidebar |
| `--gx-composer` | `#1E1F22` | Composer and menu surfaces (1px `--gx-border` `#2E3036`) |
| `--gx-pill` / `--gx-pill-border` | `#26282D` / `#42454E` | Explore pill, active mode pill, New chat badge, hover fills |
| `--gx-active-row` | `#121315` | Recessed active nav row |
| `--gx-submit` / `--gx-submit-hover` | `#3258D6` / `#3B62F6` | Circular submit button |
| `--gx-rail-w` / `--gx-sidebar-w` | `64px` / `272px` | Collapsed / expanded sidebar widths |

- **Hero glow:** `.gx-glow` radial navy gradient (`#162152` -> `#0F1530` -> canvas) rendered behind the `/chat` empty state only.
- **Sidebar:** `Sidebar` is one `<aside data-state="expanded|collapsed">` whose width animates and pushes the canvas. `uiStore.isSidebarExpanded` is persisted (`wikime-ui` in localStorage, rehydrated in `AppShell` after mount). Collapsed shows the icon rail; expanded adds the Workspace group, the filterable `All` history list (mock data in `lib/mockHistory.ts`), and the footer identity row. Below `md` it is a drawer.
- **Composer:** `ChatComposer` is a single CSS-grid form (`data-state="compact|expanded"`). Compact is a 60px pill; it becomes a 26px-radius card (min 210px) on newline, text wrap, or attachment, and stays a card until the draft is cleared. The `⤢` toggle raises it to 340px. Image attachments are local previews only; they are not sent.
- **Modes:** `ModeSwitcher` toggles `uiStore.composerMode` (`chat` streams a reply; `capture` calls `useQuickCapture` -> `POST /api/v1/ingest`). `ThinkMenu` (Fast / Think) is bound to `isThinkModeActive`.
- **Top-right control:** a single dashed circle toggles `isIncognitoMode` (temporary chat). Quick capture remains available via the composer `+` menu, Capture mode, and `Cmd/Ctrl+Shift+K`.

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

### 9.3 Nginx Reverse Proxy VPS Configuration

```nginx
# Host Configuration: /etc/nginx/sites-available/wikime
server {
    listen 80;
    server_name brain.wikime.internal;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name brain.wikime.internal;

    ssl_certificate /etc/letsencrypt/live/brain.wikime.internal/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/brain.wikime.internal/privkey.pem;

    # Client Web Application Container
    location / {
        proxy_pass http://localhost:3000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host $host;
        proxy_cache_bypass $http_upgrade;
    }

    # API Gateway Ingress with SSE Stream Support
    location /api/v1/ {
        proxy_pass http://localhost:8000/api/v1/;
        proxy_http_version 1.1;
        proxy_set_header Connection '';
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 600s;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Accel-Buffering "no";
    }
}
```

---

## 10. Phased Implementation Roadmap & Verification Plan

```
- [ ] V1_002: Project Scaffold & Design System Architecture (STEP_07_01)
      - Initialize Next.js 15 App Router project with pnpm & TypeScript strict mode
      - Configure Tailwind CSS v4 @theme design tokens (OKLCH dark-first)
      - Setup Shadcn/UI primitives (Button, Input, Textarea, Dialog, Sheet, Tooltip, Sonner)
      - Implement AppShell layout (collapsible Sidebar, Header, ThemeToggle)
      - Add multi-stage Dockerfile and docker-compose.yml with standalone output
- [ ] V1_003: QuickCaptureBar & Sub-Second Capture UX (STEP_07_02)
- [ ] V1_004: Rich Typography, LaTeX Math & Code Syntax Engine (STEP_07_03)
- [ ] V1_005: Conversational Chat View & Real-Time SSE Streaming (STEP_07_04)
- [ ] V1_006: Dead Reports Triage Dashboard (STEP_07_05)
- [ ] V1_007: Conflict Resolution Drawer (STEP_07_06)
- [ ] V1_008: Client Authentication & Session Persistence (STEP_07_07)
```

### Verification Criteria Checklist:
1. **Compilation & Packaging**: `pnpm install && pnpm build` finishes with exit code `0` and zero TypeScript/lint errors.
2. **Container Launch**: Docker container boots under `node server.js` on port `3000` responding with `HTTP 200`.
3. **Capture Latency**: Sonner toast fires in $< 200\text{ms}$ upon Enter key submission in `QuickCaptureBar`.
4. **SSE Consumption**: Event stream parses token, citation, and confirmation channels without connection drops.
5. **Session Isolation**: JWT is never visible in `localStorage`; `session_id` persists across browser reloads via `sessionStorage`.

## Shared interaction motion (V1_024)

Motion uses CSS and the browser Web Animations API with the existing Radix primitives; no animation dependency is added. Shared durations are 120ms feedback, 160ms exit, 240ms dialog/expansion, and 300ms drawer entrance. Reduced motion removes spatial movement.

`MotionDialog` supplies portal presence, scroll locking, focus containment/restoration, and exit animations for search, capture, library, history, manual paste, and mobile navigation. Closed drawers unmount instead of retaining focusable offscreen controls. `Collapse` uses bounded grid-row interpolation with inert closed content for citations, filters, and validation feedback. Existing Radix profile/Think/attachment menus and connected accounts use the same state-driven styles.

Desktop navigation commits its new width once. `useCanvasMotion` translates the main canvas from its previous location without scaling text or recalculating chat layout each frame. It cancels on resize, preference changes, and unmount. The composer retains its bounded min-height transition; streaming tokens do not trigger entrance animations.

Use explicit transition properties, avoid permanent `will-change`, and keep background effects static. Browser motion checks cover opening/closing, repeated use, focus restoration, mobile navigation, and reduced motion. Recorded rAF intervals are diagnostic evidence from the host browser, not a guarantee of frame rate on every device. Measure production builds without concurrent build work and keep screenshot capture outside timing samples.
