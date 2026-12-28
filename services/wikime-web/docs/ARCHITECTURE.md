# Architecture Specification: `wikime-web`

## Approved text accuracy interaction target

The [approved design](../../../docs/architecture/text-knowledge-design.md) keeps `/upload <text>` for saving and normal chat for questioning. Review every submission, optionally inspect assertions/source excerpts, and provide explicit factual correction controls. Preserve disagreements until the user resolves them. Render clarification and progress through understanding/searching/checking/verifying; display answer text progressively only after verification. **Implementation is pending; diagrams below describe the baseline.**

**Presentation Edge & Web Client Architecture**

This document specifies the technical architecture, component hierarchy, data-flow sequences, and boundary constraints for `wikime-web` — the client web application powering WikiMe.

---

## 1. High-Level Architectural Overview

`wikime-web` operates strictly at the **Presentation Edge** of the WikiMe ecosystem. It renders the authenticated chat, upload/review, memory library, search, and conflict workflows while delegating all file extraction, vector search, overlap evaluation, and AI synthesis to `wikime-backend` (`/api/v1/*`) and `wikime-ai`.

```mermaid
graph TD
    subgraph Browser ["Client Presentation Edge (wikime-web)"]
        UI_Shell["Application Shell & Router Layout"]
        UploadComposer["Unified Composer (/upload & Upload Mode)\n+ QuickCaptureBar"]
        ReviewCard["IngestReviewCard\n(2s Visibility-Aware Polling + Edit/Confirm)"]
        ChatStream["ChatStreamView & useChatStream\n(Markdown / LaTeX / SSE + Stop + rAF Batching)"]
        ConflictDrawer["ConflictResolutionDrawer\n(Side-by-Side Reconciliation)"]
        LibrarySearch["LibraryDrawer, SearchModal, HistoryDrawer\n(Live Authenticated APIs)"]
        AuthStore["BrowserAuthStore\n(In-Memory JWT & Workspace State)"]
    end

    subgraph Gateway ["WikiMe API Gateway (:8000)"]
        APIGateway["FastAPI / Ingress Gateway\n/api/v1/*"]
    end

    UploadComposer -->|"POST /api/v1/ingest (multipart/JSON -> 202 Accepted)"| APIGateway
    ReviewCard -->|"GET/PATCH /api/v1/ingest/:id\nPOST /confirm | /discard | /retry"| APIGateway
    ChatStream -->|"POST /api/v1/chat (SSE Stream)\nGET/DELETE /api/v1/conversations*"| APIGateway
    ConflictDrawer -->|"GET /api/v1/conflicts\nPOST /api/v1/conflicts/:id/resolve"| APIGateway
    LibrarySearch -->|"GET/DELETE /api/v1/memories*\nGET /api/v1/search & /dead-reports"| APIGateway
    AuthStore -.->|"Bearer Token & Workspace Headers"| APIGateway
```

---

## 2. Core Component Specifications

### 2.1 Conversational Chat View (`ChatStreamView` & `useChatStream`)

`ChatStreamView` delivers grounded conversational recall over the user's saved knowledge:

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant View as ChatStreamView
    participant Hook as useChatStream (rAF + AbortController)
    participant GW as wikime-backend (/api/v1/chat)
    participant AI as wikime-ai (/internal/v1/rag/stream)

    User->>View: Submits prompt
    View->>Hook: startStream({ conversation_id?, query, client_request_id, temporary?, think_mode? })
    Hook->>GW: POST /api/v1/chat (Authorization: Bearer <JWT>)
    GW->>AI: POST /internal/v1/rag/stream (X-Internal-Service-Token)
    activate GW
    loop Real-Time Server-Sent Events (SSE)
        GW-->>Hook: event: status (data: {"message": "Retrieving saved knowledge..."})
        GW-->>Hook: event: token (data: {"token": "..."})
        Hook->>View: rAF-batched token append
        GW-->>Hook: event: citation (data: {"item_id": "...", "title": "...", "excerpt": "..."})
        View->>View: Register verified source citation card
    end
    alt No Grounded Evidence
        GW-->>Hook: event: no_answer (data: {"message": "Nothing found in your saved knowledge."})
    end
    GW-->>Hook: event: done (data: {"conversation_id": "...", "message_id": "..."})
    deactivate GW
```

#### Key Capabilities:
1. **SSE Streaming & `useChatStream`**:
   - Handles `status`, `token`, `citation`, `no_answer`, `error`, and `done` events.
   - Uses `AbortController` for immediate **Stop generation** and suppresses duplicate automatic retries on failed or aborted streams.
   - Batches high-frequency token updates via `requestAnimationFrame` (`rAF`) for smooth rendering.
2. **Rich Typography & Grounded Citations**:
   - CommonMark/GFM markdown, KaTeX math (`$...$`, `$$...$$`), and Shiki syntax-highlighted code fences with 1-click copy.
   - Collapsible citation cards link directly to authenticated memory detail / source downloads (`/api/v1/memories/{item_id}/sources/{source_id}`).
   - Honest negative grounding displays `"Nothing found in your saved knowledge."` when unsupported.

---

### 2.2 Bounded Upload, Draft Retention & Review-Before-Index (`Upload` / `QuickCaptureBar` / `IngestReviewCard`)

`wikime-web` replaces legacy fire-and-forget URL-scraping capture with a **bounded, review-before-index** knowledge loop supporting **Text, Markdown (`.txt`, `.md`), PDF (`.pdf`), and DOCX (`.docx`)**:

```mermaid
flowchart TD
    A["User uses /upload command, Upload Mode, or QuickCaptureBar"] --> B["Attach up to 5 files (<=10 MiB/file, <=25 MiB total) and/or paste text"]
    B --> C["POST /api/v1/ingest (multipart/form-data or JSON)"]
    C --> D{"Gateway Response"}
    D -->|"202 Accepted (QUEUED)"| E["Toast: 'Upload received—processing.'\nMount persistent IngestReviewCard"]
    D -->|"4xx / 5xx Error"| F["Retain draft text & files in composer; show actionable error"]
    E --> G["Visibility-aware 2s poll: GET /api/v1/ingest/:ingest_id"]
    G --> H{"Draft Status"}
    H -->|"QUEUED / EXTRACTING / ANALYZING"| G
    H -->|"AWAITING_REVIEW"| I["User reviews/edits title & summary, inspects overlap warnings (0.80..0.90) or mandatory conflicts (>=0.90)"]
    I --> J["POST /api/v1/ingest/:ingest_id/confirm (or /discard)"]
    J --> K["INDEXING -> INDEXED ('Saved and searchable')"]
    H -->|"FAILED"| L["Show stage/error + Retry (POST /retry) or Discard"]
```

#### Key Capabilities:
- **Unified `/upload` Command**: Strict leading `/upload` boundary check in the composer; unknown `/cmd` inputs surface helpful inline command guidance.
- **Draft Retention on Failure**: Input text and attached files are preserved on `4xx`/`5xx` upload failures so work is never lost.
- **Visibility-Aware Polling**: `IngestReviewCard` polls `GET /api/v1/ingest/{ingest_id}` every 2 seconds while the tab is visible until `AWAITING_REVIEW`, `INDEXED`, `DISCARDED`, or `FAILED`.

---

### 2.3 Overlap Warnings & Conflict Resolution (`ConflictResolutionDrawer` & `/conflicts`)

When `OverlapRuleEngine` evaluates an analyzed draft against existing memories:
- **`< 0.80`**: No overlap warning.
- **`0.80 .. 0.90`**: Non-blocking similarity warning surfaced inside `IngestReviewCard` with the similarity score.
- **`>= 0.90` or identical normalized SHA-256 hash (`EXACT_HASH_DUPLICATE`)**: Mandatory comparison & resolution via `ConflictResolutionDrawer` / `/conflicts` (`GET /api/v1/conflicts`, `POST /api/v1/conflicts/{id}/resolve`, or inline on `/confirm`).
- *(v1 limitation: semantic contradictions below `0.90` embedding similarity may be missed.)*

Four resolution actions:
1. **`KEEP_BOTH`**: Publish incoming memory alongside existing record.
2. **`REPLACE_EXISTING`**: Supersede/replace the existing memory with the incoming version.
3. **`MERGE`**: Synthesize a merged draft via `wikime-ai` and return to `AWAITING_REVIEW` for final verification before saving.
4. **`DISCARD_NEW`**: Discard the incoming draft and retain the existing memory intact.

---

### 2.4 Live Library, Search, History & Failed Extraction Triage (`/triage`)

- **No Production Fixtures**: All production fixture imports (`mockAiStream`, `mockHistory`, `MOCK_*`, `INITIAL_MOCK_*`) are removed. `LibraryDrawer`, `SearchModal`, `HistoryDrawer`, `Sidebar`, `/conflicts`, and `/triage` read exclusively from live authenticated endpoints (`/api/v1/memories`, `/api/v1/search`, `/api/v1/conversations`, `/api/v1/conflicts`, `/api/v1/dead-reports`) and display honest empty states when empty.
- **Failed Extractions (`/triage`)**: Queries `GET /api/v1/dead-reports` (returning failed ingest extractions if any, or `[]`) and allows retrying (`POST /api/v1/ingest/{id}/retry`) or discarding (`POST /api/v1/ingest/{id}/discard`).

---

### 2.5 Local Session & Auth Store (`BrowserAuthStore`)

- Stores short-lived `HS256` Access JWT strictly in memory (`stores/authStore.ts`), refreshes via `HttpOnly` `wikime_refresh` cookie (`POST /api/v1/auth/refresh`), and injects `Authorization: Bearer <JWT>` + `X-Workspace-Id` / `X-Org-Id`.
- **Cache Isolation**: Logging out or switching workspace immediately clears TanStack Query caches and in-memory chat/draft state.

---

## 3. In-Scope vs. Forbidden Boundaries

| IN-SCOPE (ALLOWED) | FORBIDDEN (PROHIBITED) |
| :--- | :--- |
| ✓ Web client UI presentation & SSE stream parsing | ✗ Direct PostgreSQL or Qdrant connections |
| ✓ Calling `/api/v1/*` via authenticated fetch client | ✗ Direct NVIDIA API / LLM calls from browser |
| ✓ Bounded multi-file selection (`.txt`, `.md`, `.pdf`, `.docx`) | ✗ Production mock fixture imports (`mockHistory`, `MOCK_*`) |
| ✓ Markdown / LaTeX / Shiki rendering & citations | ✗ Storing Access JWTs in `localStorage` / `sessionStorage` |

## V1_055 Internal Module Boundaries

- `lib/apiClient.ts` (66 lines) is a pure barrel facade preserving all 47+ exports and existing `@/lib/apiClient` test mock boundaries, backed by domain modules under `lib/api/{http,auth,chat,ingest,memories,conflicts,usage,audio}.ts`.
- `hooks/useChatStream.ts` (942 lines) preserves its public hook and re-exports, backed by `lib/sseParser.ts`, `lib/chatStreamStages.ts`, and `hooks/useTokenBatchBuffer.ts`.
- `components/ingest/IngestReviewCard.tsx` (1,567 lines) preserves `IngestReviewCard`, `IngestReviewTray`, default export, and all DOM/ARIA/`data-testid` contracts, with pure formatters in `components/ingest/reviewHelpers.ts` and the persistent non-collapsible banner in `components/ingest/review/PartialExtractionBanner.tsx`.
- All 94 DTO exports in `lib/dtos.ts`, routes, and UX remain unchanged.
