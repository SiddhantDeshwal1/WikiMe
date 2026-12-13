# WikiMe Web

`wikime-web` is the Next.js/React presentation layer for authenticated capture, review, saved-memory search, and conversational recall. All data access goes through the backend API; the browser does not connect directly to databases or model providers.

## Approved text accuracy target (implementation pending)

The [canonical design](../../docs/architecture/text-knowledge-design.md) keeps explicit save intent and review for every submission. Add assertion/source inspection, factual corrections, concise query clarification, and source-backed conflict presentation. Show progress while the full answer is generated and verified, then deliver approved text progressively with exact citations. English/Hinglish support and evidence-limited answers are part of the target. These changes are not implemented by this documentation update.

## Implemented baseline

- `/upload <text>` saves a note; bare `/upload` opens Quick Capture. Normal chat asks questions rather than silently saving a knowledge item.
- Quick Capture (`Cmd/Ctrl+Shift+K`) supports notes and bounded files; the backend accepts `.txt`, `.md`, `.pdf`, and `.docx`.
- An accepted upload renders a persistent review card with visibility-aware status polling. Users review/edit and confirm before the item becomes searchable.
- Conflict actions are `KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE`, and `DISCARD_NEW`.
- SSE renders status, tokens, citations, no-answer, errors, and completion; users can stop generation.
- The current baseline streams upstream answer tokens immediately; pre-display verification is a target change.
- Libraries, search, history, and failed-ingestion views use authenticated APIs and honest empty states.

Earlier fire-and-forget URL-scraping and no-polling assumptions are superseded by the review workflow. No sub-200ms processing or factual-correctness guarantee is implied.

## Documentation and development

- [Frontend design](docs/FRONTEND_DESIGN.md): current components, styling, and interactions, with approved-target status.
- [Architecture](docs/ARCHITECTURE.md): service boundaries and baseline workflows.
- [API contracts](docs/API_CONTRACTS.md): current DTOs plus clearly labeled planned additions.
- [Roadmap](docs/ROADMAP.md): historical milestones and pending target direction.
- [Master progress](../../docs/PROGRESS.md): task completion authority.

Use the package scripts in `package.json` with pnpm. The frontend calls the configured API gateway (`NEXT_PUBLIC_API_GATEWAY_URL`; same-origin `/api/v1/*` in production). Keep access tokens in application memory and respect backend refresh/auth contracts. Never import internal AI clients or database modules into the web application.
