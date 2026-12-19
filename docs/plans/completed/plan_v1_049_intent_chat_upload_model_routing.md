# V1_049 — Intent-Aware Chat, Unified Upload UX & Functional Model Routing

Author/Assignee: @siddhantdeshwal1

Status: Implementation complete and verified across all local service suites; opt-in live NVIDIA endpoint matrix deferred to host environment with NVIDIA_API_KEY.

## Phase 0 — Authorized intake and implementation planning

- [x] Read governance, task registry, and sprint; obtain authorization to add V1_049 alongside unfinished tasks.
- [x] Register V1_049 in docs/PROGRESS.md, then add its sprint entry.
- [x] Inspect frontend, backend, AI, persistence, extraction, and provider contracts; write the full implementation plan.
- [x] Verify documentation changes and print the full plan in the terminal.

Execute future implementation checkboxes sequentially. Verify and check off each step before advancing; stop and report blockers under the repository HITL rules.

## Outcome and boundaries

Make chat understand the request before selecting a pipeline. Greetings and conversation receive natural replies; general questions receive general answers; questions about saved knowledge retain grounded retrieval. Uploads use one inline workflow, meaningful review, and background publication. Model and effort controls must change actual provider requests.

This document plans implementation; this session changes only the plan and task tracking. No application implementation, migration execution, commit, push, or deployment is included in the planning session.

Defaults: “signup modal” means PrivacyConsentModal; new persistent chat URLs are `/chat/<32 lowercase hexadecimal characters>`; general questions may use model knowledge without pretending to cite saved memories. Existing temporary-chat privacy remains intact. No web-search integration, code execution, archive extraction, OCR, or model fine-tuning is included. “Fine change” means fixing routing, prompts, contracts, state, and UX first.

The existing ThoughtChain component remains the visual building block. Its content is concise application progress and review information, never raw model reasoning. Question progress is independent of whether provider reasoning is enabled.

## Findings from the current code

| Area | Observed implementation | Required correction |
| --- | --- | --- |
| Intent | Backend chat invokes `stream_rag_chat` for every accepted message; `RagPipeline.stream` immediately starts retrieval and returns `no_answer` when evidence is empty. | Add an intent dispatcher before either v1 or v2 retrieval. |
| Progress | `useChatStream` immediately sets `preparing`; `StreamingMessage` shows ThoughtChain whenever no answer content exists. | Wait for an authoritative intent/progress decision; no panel flash for greetings. |
| Conversation | Backend already creates a UUID before inference, but the frontend sets it from `done`; only `/chat` exists. | Emit identity immediately, add a canonical URL and route hydration, and protect first-request retries. |
| Upload layout | ChatPage considers only messages, streaming, and errors when choosing the landing layout. `/upload` is handled inside ChatComposer and bypasses its parent submission state. | Include upload-entry/submission state in a shared workspace lifecycle. |
| Attachments | PromptInput's picker accepts `image/*`; ChatComposer rejects file submission and directs users elsewhere. | Accept supported documents and send attachments through ingest. |
| Upload presentation | IngestReviewCard and draft tabs show raw statuses, including Queued, Indexing, and Indexed. | Add one public progress projection and reuse ThoughtChain for inline review. |
| File extraction | Backend allows PDF, DOCX, TXT, MD, MARKDOWN; AI already extracts Markdown. The text parser trims and reconstructs paragraphs. | Extend backend validation and provide code-safe, whitespace-preserving extraction. |
| Models | PromptInput returns model and effort, but ChatComposer forwards only text; backend request has only `think_mode`. | Carry typed model/effort selections through every boundary. |
| Save latency | Durable worker jobs and batched embeddings already exist; upload polling is approximately two seconds. Publication reconstructs chunks and can re-extract when stored extracted text is missing. | Measure each stage and reuse validated artifacts; do not equate a UI rename with a performance fix. |
| Signup modal | Shared ModalCard is capped at 448px and uses stacked sections/buttons. | Add a privacy-specific wide, compact layout. |

Primary implementation areas: web ChatPage, ChatComposer, PromptInput, useChatStream, chat/ingest stores, StreamingMessage, IngestReviewCard, QuickCapture and history navigation; backend chat/knowledge routers and schemas, ai_client, upload storage; AI dispatcher, NVIDIA adapter, extraction/chunking, worker and v1/v2 RAG; DB conversation/idempotency/ingest repositories and an additive upload-association migration.

## Target request flow

1. Validate authentication, nonempty content, file limits, selections, ownership, and idempotency.
2. Persist or resolve the conversation and accepted user turn; send the conversation identity immediately.
3. Recognize explicit commands and upload actions. Otherwise classify the message using bounded conversation context.
4. Dispatch to conversation, general answer, grounded memory answer, save proposal, or clarification.
5. Publish only relevant application progress, approved answer text, citations where grounded, and actionable errors.
6. Persist result metadata and usage; finish the response. Upload jobs continue independently of the browser.

| Request | Route | Visible behavior |
| --- | --- | --- |
| `hi`, `hello`, `thanks`, emoji greeting | Conversation | Brief natural response; no retrieval and no ThoughtChain. |
| `How are you?`, casual back-and-forth | Conversation | Direct reply; no retrieval/progress panel. |
| `Explain Python decorators` or `Help me debug this function` | General answer | Answer from model knowledge/current message; question/task progress, no fabricated memory citations. |
| `What did I save about decorators?` | Memory answer | Grounded retrieval, meaningful progress, cited evidence; honest no-answer if missing. |
| `Hi, what did I save about Python?` | Memory answer | Substantive request takes priority over greeting. |
| `And what about the second one?` | Contextual continuation | Resolve from previous turns; ask once if still ambiguous. |
| `/upload` | Upload entry | Hide hero and dock composer immediately; inline text/file entry, no empty database chat yet. |
| `/upload <text>` or submitted files | Ingest | Create/resolve chat, Parsing, Review, background saving, Done. |
| `Remember that my preferred language is Python` | Save proposal | Explicit save intent leads to the existing review/confirmation workflow; never silently publish. |
| Unclear reference or mixed save-and-question | Clarification | Ask which action is intended; do not mutate knowledge based on a guess. |

## Phase 1 — Contracts, baseline, and reproductions

- [x] Record baseline tests and screenshots for the eight reported issues, plus stage timing for small pasted text, Markdown, one code file, and a five-file batch. Use synthetic data; report cold and warm measurements separately.
- [x] Lock shared enums: `intent = greeting | conversation | general_question | memory_question | save_memory | clarification`; `response_mode = conversational | general | grounded | ingest | clarification`; `model_profile = everyday | reasoning`; `effort = low | medium | high`. Explicit upload commands bypass statistical classification. Classifier output contains routing fields, not freeform reasoning.
- [x] Extend chat DTOs with optional `model_profile` and `effort`; default new UI to everyday/low. Preserve old clients: when effort is omitted, map `think_mode=true` to high and false to low; explicit effort wins. Keep existing UUID `conversation_id` fields and add derived `chat_id` to conversation responses.
- [x] Define additive SSE events: `conversation {conversation_id, chat_id, request_id}`, `intent {intent, response_mode, show_progress}`, and `save_proposal {request_id, text}`. Persist save proposals as assistant interaction metadata so reload preserves the action; accepting a proposal calls ingest with its stable idempotency key. Retain status/token/citation/clarification/error/done; emit public status codes and allowlisted messages, not arbitrary provider diagnostics. Include effective model/effort in final response metadata.
- [x] Add authenticated `GET /api/v1/chat/capabilities` for enabled model profiles, supported efforts, defaults, file extensions, MIME hints, and existing size/count limits. Source it from server-owned settings; no provider discovery request on every page load.
- [x] Add ingest public fields `display_stage`, `display_message`, `can_review`, `can_retry`, and optional conversation identity. Keep internal lifecycle status for compatibility but stop rendering it in normal user surfaces.

Verification: contract tests reject unknown model/effort values, preserve old requests, and parse both old and new event streams. Confirm existing v1 production flags and v2-disabled defaults remain unchanged.

## Phase 2 — Intent-first orchestration across the complete pipeline

- [x] Add a request-scoped AI chat dispatcher before RagPipeline/v2 selection. Deterministic handling covers exact greetings/thanks and explicit supported commands. Match whole utterances, not greeting prefixes or a question-mark heuristic.
- [x] Use a bounded structured-output Nano classification call for other messages. Pass the current request plus up to the existing ten recent turns, capped at 4,000 context tokens; preserve clarification metadata and explicit knowledge references. Use strict enum validation, a 256-token output cap, reasoning disabled, and at most one repair attempt. On timeout/invalid output, return an actionable retry error; do not silently route to retrieval.
- [x] Route general discussion and general questions to separate prompts with no retrieval. General answers must not claim access to saved facts or invent citations. Handle explicit personal-memory references conservatively; ambiguous referents produce clarification. Exact greetings can use a short server-owned reply with zero provider calls.
- [x] Route memory questions through the existing grounded pipeline, preserving tenant filtering, negative grounding, clarification continuation, citations, v2 sufficiency/verifier behavior, and deletion checks. A failed memory search must never silently become an answer from general knowledge.
- [x] Route save intent to a proposal using the existing ingest/review API. The server issues a bounded proposed text payload for review; require the user to accept the proposal before ingest submission. `/upload` remains the explicit direct-ingest path. No new general-purpose tool agent is needed.
- [x] Send `intent` before question status events. Use `show_progress=false` for greetings, conversation, and simple clarification; true for questions/tasks and accepted uploads. Before classification completes, render a small neutral pending indicator, not ThoughtChain.
- [x] Update frontend reducers and StreamingMessage to respect response mode; remove unconditional `preparing` ThoughtChain activation. Keep empty-stream failures, cancellation, no-answer, and clarification as distinct outcomes.
- [x] Count classification and conversational calls in usage accounting; record route, model, timing, and failures without raw prompt/reasoning logs. Cancel provider work on disconnect and release database connections during model waits.

Verification: a fixed routing corpus covers greetings, misspellings, punctuation, mixed greetings/questions, Hindi/Hinglish examples, follow-ups, quoted commands, explicit memory queries, coding tasks, and save requests. Exact greeting fixtures invoke zero retrieval/embedding/reranking calls. All explicit memory fixtures remain grounded. Evaluate semantic classification separately and require at least 95% overall routing accuracy on the labeled set before rollout.

## Phase 3 — Early backend identity and canonical chat navigation

- [x] Keep PostgreSQL UUID primary keys and foreign keys. Derive `chat_id = conversation_id.hex` server-side; expose 32 lowercase alphanumeric characters without introducing a second ID table or changing stored IDs. Accept existing hyphenated UUID API identifiers and resolve URL hex identifiers to the same UUID.
- [x] Protect new-chat creation with the existing scoped IdempotencyRepository. In one short transaction reserve the first-request key, create the conversation and initial messages, and store its identity mapping. Identical retries resolve to the same conversation; changed payload under the same key returns 409. Existing in-progress/completed message handling still governs inference replay.
- [x] Emit the `conversation` event immediately after persistence and before classification or provider calls, including replay responses. Preserve the identity on subsequent inference failure. Retain it in `done` for older clients. Reuse the original client request ID on retries rather than creating a new one.
- [x] Add `/chat/[chatId]` using the same workspace component as `/chat`. On the first identity event, update URL with replace semantics without remounting or aborting the stream. Use a persistent chat layout/controller; hydration must skip a matching already-live store and fetch only on fresh load or navigation to a different ID.
- [x] Update New Chat, history drawer, sidebar links, back/forward, and conversation deletion. New Chat cancels the active stream and clears current-chat state; late frames must be ignored by request identity. Deep links load owned history; invalid/deleted/foreign IDs produce an appropriate unavailable state without revealing ownership.
- [x] Add nullable conversation association to ingest drafts in a forward-only migration, enforcing ownership in repository operations. For chat-origin upload submissions, atomically create/resolve conversation, record an upload timeline entry referencing the draft, and return identity in the ingest acceptance response. Existing Quick Capture/triage uploads remain valid without a conversation.
- [x] Hydrate upload timeline entries and linked drafts on reload; filter by conversation so another chat's uploads do not appear. Deleting a chat removes its history association, not the user's saved memories. Existing unassociated drafts remain available in triage.
- [x] Preserve temporary chats: no persisted conversation or persistent URL. Explicit uploads still save memories through review, with a clear “saved to your library” indication and no persisted temporary-chat association.

Verification: first identity precedes a deliberately delayed model; URL updates on the next UI frame after receipt. Concurrent duplicate first submissions produce one conversation. Test refresh during generation, completed replay, interrupted turn reload, history navigation, upload-first chats, temporary mode, foreign IDs, and deletion. The URL cannot change to a backend-generated ID before network acknowledgment; no client-fabricated chat IDs.

## Phase 4 — Functional NVIDIA model and effort selection

| UI profile | Provider model | Default |
| --- | --- | --- |
| Everyday — Nemotron Nano | `nvidia/nemotron-3-nano-30b-a3b` | Low |
| Deep reasoning — Nemotron Super | `nvidia/nemotron-3.5-super-vl-120b-a12b` | High when first selecting this profile |

- [x] Replace decorative model names/icons with capability-backed NVIDIA profiles. Keep the user's chosen effort when returning to a previously selected profile. Persist these non-secret preferences per signed-in user; capture an immutable selection snapshot on each submitted turn.
- [x] Forward the full submission object through ChatComposer, page/controller, useChatStream, backend ChatRequest, ai_client, internal RagStreamRequest, dispatcher, and answer composer. Resolve provider names server-side from allowlisted profile IDs. Never mutate a shared adapter's default model per request.
- [x] Implement real effort mappings. Nano: low disables thinking with 2,048 max completion tokens; medium enables thinking with 4,096; high enables thinking with 8,192. Super: low uses `reasoning_effort=none`/2,048; medium uses `low`/4,096; high uses `high`/8,192. Treat these as total provider completion caps, not guaranteed answer length; handle `finish_reason=length` visibly and preserve any usable final answer.
- [ ] Validate exact payloads against the configured hosted endpoints using a small opt-in readiness matrix. Super's published API currently documents none/low/high; do not send generic medium or undocumented budget fields. If a selected capability fails, mark it unavailable and report the blocker; do not silently ignore the setting or substitute a model.
- [x] Keep classifier, extraction, embedding, reranking, and v2 verification on their dedicated configured models. User model selection controls answer generation; changing effort must not bypass grounding/verification or trigger unnecessary upload re-analysis. Existing verification gates apply to both answer profiles.
- [x] Keep greeting fast paths independent of high effort. Explain briefly in the effort tooltip that effort applies to substantive answers. Normalize legacy Think control to the same effort state so two controls cannot disagree.
- [x] Preserve reasoning-content filtering, including streamed/split `<think>` blocks. Only final answer content reaches chat. Add bounded retries for retryable provider errors, respect Retry-After, and show a concise rate-limit/unavailable message. Do not introduce paid-provider fallback.

Verification: intercept provider requests for all six profile/effort combinations; assert distinct payloads, no cross-request selection leakage, correct accounting, cancellation, 429 handling, unsupported-capability handling, and no reasoning leakage. Model readiness must pass before advertising the profile as enabled.

Provider evidence checked during planning: [Nano catalog](https://build.nvidia.com/nvidia/nemotron-3-nano-30b-a3b), [Nano API/model documentation](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3-nano-30b-a3b), and [Super API parameters](https://build.nvidia.com/nvidia/nemotron-3.5-super-vl-120b-a12b/apireference). Catalog presence does not verify access for this account. NVIDIA describes free API access as prototyping/development access in its [General FAQ](https://docs.api.nvidia.com/nim/docs/product); do not label it unlimited or assume production entitlement. Confirm the account's applicable access and limits during release readiness.

## Phase 5 — One upload workspace, review UI, and public progress language

- [x] Replace the message-count-only empty state with explicit workspace activity: idle, upload entry, submitting, active. Recognizing `/upload`, submitting a question, or adding supported attachments enters active layout; bare `/upload` opens inline capture. Canceling unused upload entry returns to idle only if no messages/drafts exist.
- [x] Unmount the Hero/typewriter and its cursor when leaving idle; clear its timers. Keep a single composer instance mounted while moving to the bottom layout so text, selected files, model settings, voice state, and focus survive. Keep the transcript/review scrollable above the composer with mobile safe-area spacing.
- [x] Route `/upload text`, file picker, paste, drag/drop, Quick Capture, and triage through the same validation/submission logic. Chat attachments are ingestion inputs, not unsupported image prompts. Preserve drafts/files after failure and clear them only on accepted submission. Bare `/upload` does not create an empty chat or fake progress.
- [x] Replace the normal upload-review banner/popup presentation with inline ThoughtChain steps and compact per-upload cards in the timeline. Reuse existing review APIs, revision guards, conflict actions, evidence inspection, retry, discard, and completion behavior. Keep triage as the management view using the same review component.
- [x] Apply the application IBM Plex Sans font and existing spacing/color tokens throughout labels, controls, and review text; reserve monospace for actual code. Show filename/type/size, concise title/summary, and information requiring a decision. Put long evidence and conflicts behind explicit expansion; do not remove information needed to decide a conflict.
- [x] Project internal states on the server and consume the same mapping across review, draft tabs, library notifications, and Quick Capture:

| Internal state | Public display |
| --- | --- |
| QUEUED, EXTRACTING, ANALYZING | Parsing; optional “Preparing your review” message, no queue position or stage internals |
| AWAITING_REVIEW | Review; editable title/summary, relevant conflicts, Save to memory and Discard |
| INDEXING / publication pending | Keep Review complete; show compact “Saving…” action state, no extra indexing step |
| INDEXED / publication active | Done — saved to memory and available for questions |
| FAILED | Could not finish; specific actionable message and retry when safe |
| DISCARDED | Discarded |

- [x] After confirmation acceptance, release the composer immediately and collapse the review into a compact pending card. Keep background work visible only when relevant. Emit Done only when publication is actually searchable; on failure keep retry available and never show success prematurely.
- [x] For question progress, show only applicable labels such as “Understanding your question”, “Checking your saved knowledge”, and “Preparing your answer”. Never show retrieval implementation names, token budgets, database IDs, or fabricated completed stages. Respect reduced motion and announce meaningful changes with aria-live.

Verification: `/upload` alone, upload with pasted text, five files, cancellation, failed submit, return from another page, multiple chats/drafts, stale-review 409, conflict resolution, keyboard operation, and reload. Assert no hero cursor after activation, no raw lifecycle labels in visible text, consistent computed fonts, and a bottom composer without transcript overlap.

## Phase 6 — Supported files and faithful extraction

- [x] Keep PDF, DOCX, TXT, MD, MARKDOWN. Add UTF-8/UTF-8-BOM text formats: `.py`, `.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs`, `.java`, `.c`, `.h`, `.cpp`, `.hpp`, `.cs`, `.go`, `.rs`, `.rb`, `.php`, `.swift`, `.kt`, `.kts`, `.scala`, `.sh`, `.bash`, `.zsh`, `.sql`, `.html`, `.htm`, `.css`, `.scss`, `.json`, `.jsonl`, `.yaml`, `.yml`, `.toml`, `.ini`, `.cfg`, `.xml`, `.csv`, `.tsv`, `.log`, `.rst`, `.mdx`; allow exact extensionless names Dockerfile and Makefile. MDX/HTML are text sources, never executed/rendered as active code.
- [x] Publish that allowlist through capabilities and apply it consistently to picker, drag/drop, Quick Capture, backend storage, extractor dispatch, and help text. Retain 5 files, 10 MiB/file, 25 MiB total, and existing extracted-character/page limits. Unknown binary/archive/image inputs remain unsupported with a clear format message.
- [x] Validate real bytes, UTF-8 decoding, binary signatures/control bytes, empty content, filenames, and limits on the backend; browser MIME values are hints only. Preserve current PDF/DOCX validation. Store source extension/language as metadata while using canonical text MIME where appropriate.
- [x] Add a code/structured-text extractor that preserves indentation, tabs, newlines, Unicode, and original decoded text. Split by bounded line ranges with exact offsets; do not pass code through prose trimming or Markdown-heading heuristics. Use opaque text blocks for code comments and configuration directives. Preserve fenced code within Markdown without stripping whitespace or interpreting code headings as prose headings.
- [x] Carry source filename and line/character provenance through extraction, chunking, review, publication, retrieval, and citations. Reuse existing source/offset contracts; extend metadata additively for line ranges. Preserve exact uploaded bytes and hashes independently from retrieval normalization.
- [x] Verify both initial analysis and publication reconstruction use the same faithful extracted artifacts. The current reconstructed text/chunk path must not trim code or change its content between review and saving. Treat instructions inside uploaded files as source data in all prompts.

Verification: end-to-end upload → review → save → grounded question for Markdown, Python, TypeScript, JSON, YAML, CSV, Dockerfile, and Makefile. Parameterize validation for every allowlisted extension. Include tabs, CRLF, emoji, BOM, fenced code, long lines, binary renamed as text, invalid encoding, oversized files, path-like names, and empty files. Uploaded code is never run.

## Phase 7 — Actual save latency and durable background work

- [x] Instrument redacted durations for request acceptance, worker wake, extraction, summarization, conflict evaluation, review readiness, confirm acceptance, embedding, vector publication, and UI detection. Record provider calls/tokens, file sizes, chunk counts, cold/warm runs, and p50/p95.
- [x] Keep confirm as a short transaction that validates the current review revision, records decisions, enqueues durable publication, and wakes the worker after commit. Do not wait for provider inference, embeddings, or vector calls in the confirmation HTTP response. Preserve V1_046's wake-driven idle behavior.
- [x] Reuse existing stored extracted text and analysis; persist/reuse exact chunk artifacts keyed by source hash plus extraction/chunking version when reconstruction would otherwise repeat work. Invalidate on correction or relevant version changes. Never reuse stale review or embedding artifacts across models/dimensions/tenants.
- [x] Retain batched embeddings and existing bounded worker concurrency. Tune only the measured bottleneck; do not add speculative unlimited parallelism or remove conflict/verification checks. Avoid holding database connections/transactions across provider calls where this can be changed without violating publication atomicity.
- [x] Keep one visibility-aware poll coordinator for active uploads, batch draft reads where supported, stop at terminal state, and use backoff on failure. Refresh immediately after confirm and on page focus. Do not replace this with a persistent DB-polling loop or add an ingestion SSE subsystem solely for animation.
- [x] Verify worker restart, browser close, repeated confirmation, provider timeout/429, vector write failure, and retry. A pending save must survive navigation and restart; retry must not duplicate memories or publish obsolete revisions.

Acceptance targets: in a controlled warm environment with provider calls mocked, p95 confirm acceptance under 500ms and composer release within 100ms of acceptance. UI observes completion within one configured active poll interval plus response latency. For real providers, publish baseline versus after-change p50/p95 and call counts on identical fixtures; require no regression and removal of demonstrably duplicated work. Do not promise a fixed live-provider completion time without measurements.

## Phase 8 — Wider, shorter post-signup privacy modal

- [x] Add a scoped wide/compact ModalCard variant used by PrivacyConsentModal only. Set desktop max-width to 720px, width to viewport minus 32px, and retain the existing viewport-height overflow protection.
- [x] At 640px and above, arrange the two feature descriptions in two columns; keep the checkbox and notice full width. Place footer actions in a compact horizontal row where space permits. Reduce excess section spacing and icon block size while retaining readable text and touch targets. Below 640px, use one column.
- [x] Preserve all privacy copy, unchecked-by-default optional sharing, request deduplication, save errors, dismissal semantics, focus trapping, focus restoration, and keyboard accessibility. Use the dashboard font/tokens; do not broaden this into a signup-form redesign.

Verification: compare before/after screenshots at 1280x800 and 1440x900; require the desktop card to be wider and shorter with all actions visible. Check 375x560, 390x844, 768px width, 200% zoom, long error text, keyboard-only operation, and reduced motion. Mobile may scroll vertically but must not overflow horizontally.

## Phase 9 — Integration, documentation, and release gates

- [x] Run frontend lint, format check, typecheck, Vitest, production build, and focused Playwright coverage for all acceptance scenarios. Run affected backend, AI, DB repository/migration suites and then the existing full service regression gates. Inspect screenshots rather than relying only on DOM assertions.
- [x] Add integration tests across the entire event sequence: identity → intent → relevant progress → answer/citations or review → done. Test malformed events, late frames after New Chat, simultaneous users selecting different models, authentication expiry, retry replay, source deletion, and cross-tenant access.
- [ ] Run an opt-in synthetic live NVIDIA matrix for both profiles and all enabled efforts, plus upload-to-recall smoke tests. Record supported payloads and usage; never print credentials or private user content. Offline test success does not replace provider readiness evidence.
- [x] Update web design and API contracts, backend chat/ingest contracts, AI routing/provider/extraction docs, and database association notes. Add user-facing supported-format and effort descriptions. Update V1_004 overlap notes without marking its unrelated cache/router work complete.
- [x] Keep accuracy-v2 disabled in production until V1_044's independent release gate passes. Test dispatcher compatibility with v1 and v2 in development; this task must not bypass the existing failed abstention gate or replace verification with faster ungrounded output.
- [x] Prepare rollout in dependency order: additive DB changes → AI/backend accepting optional fields/events → frontend using new contracts. Preserve old clients during rollout. Roll back frontend/feature configuration if needed while retaining additive data; do not reverse/drop the migration.
- [x] Observe routing errors, greeting retrieval count, time-to-identity, first-answer latency, save acceptance/completion latency, failed/retried jobs, 429s, and token usage. Health probes must not invoke models or keep Neon awake. Configure concise user errors and internal diagnostic detail separately.
- [x] After all verified implementation checkboxes are complete, update sprint/progress and report completion. Commit/push/deploy only under the relevant authorized workflows and skills. Archive this working plan in docs/history when implementation is concluded, keeping SPRINT.md at the root.

## Final acceptance checklist

- [x] `hi` yields a greeting without a knowledge miss or ThoughtChain flash.
- [x] Questions, including greeting-prefixed questions, select the correct general/grounded route; missing saved evidence never produces invented memory facts.
- [x] Questions/uploads show concise genuine progress; casual talk shows none.
- [x] First persistent submission produces a backend-issued alphanumeric URL before answer generation; reload and retry preserve one conversation.
- [x] `/upload` stops the hero cursor, docks the composer, and uses inline ThoughtChain review with matching fonts.
- [x] Uploads show Parsing, Review, and Done; saving remains asynchronous and truthful, with usable retry on failure.
- [x] Supported code/Markdown/structured-text files work through backend extraction, review, publication, and cited retrieval.
- [x] Every enabled model/effort selection demonstrably changes the real provider payload; unavailable options are honest.
- [x] Signup privacy modal is wider/shorter on desktop and accessible on mobile.
- [x] Existing privacy, tenant isolation, source verification, temporary chats, and background-worker durability remain intact.
