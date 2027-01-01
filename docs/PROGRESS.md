# WikiMe Progress and Architecture Index

## Current context

The [approved text knowledge design](architecture/text-knowledge-design.md) and [technical system prompts](architecture/text-knowledge-prompts.md) are the canonical target for pasted-text ingestion and answering. They prioritize immutable sources, evidence-linked assertions, contextual hybrid retrieval, explicit conflict decisions, and verification before answer display.

**Implemented production baseline:** V1_026–V1_032 provide reviewed ingestion, NVIDIA adapters, Qdrant + PostgreSQL FTS, RRF/reranking, and streamed RAG answers. V1_049 adds intent-first chat, upload workflows, and functional model routing. Production still uses the v1 knowledge path.

**Accuracy v2 release blocked:** V1_044 implemented lossless source handling, verified assertions, child retrieval, query planning, evidence sufficiency, and pre-display verification. Its held-out unanswerable abstention was `3/9`, below the required `0.95`; documented re-evaluation after A1/A2 and live-provider staging evidence remain outstanding. Keep `KNOWLEDGE_ACCURACY_V2_ENABLED=False` until the existing gate passes.

**Deferred:** reels/scraping, graph retrieval, fine-tuning, semantic answer caching, synthetic question indexing, and HyDE experiments. PostgreSQL remains canonical; Qdrant is derived. LiteLLM and Jev are not requirements of the approved design. The two active V1_053 rebuild plans are [`plan_v1_053_knowledge_first_assistant_rebuild.md`](plans/ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md) and [`plan_v1_053_ingestion_rebuild.md`](plans/ongoing/plan_v1_053_ingestion_rebuild.md); the prior [master execution plan](plans/completed/plan_v1_053_master_execution.md) is archived as superseded (preserving its unclosed live `V1_046` operational notes).

The former multimodal blueprint, high-level specifications, and PHASE/STEP checklists are preserved in [historical architecture](history/architecture_before_text_accuracy_design.md). Operational topology remains in [the platform overview](architecture/overview.md), [database hub](database/README.md), and [deployment hub](deployment/README.md). Existing task IDs and completion history below remain intact.

# Roadmap & Tasks

- [x] **V1_056: Modal `wikime-inference` (`Qwen3-Embedding-8B` + `Qwen3-Reranker-4B`) & Full Local DB Migration** ([completed plan](plans/completed/plan_v1_056_modal_qwen3_and_local_dbs.md))
  - [x] Build `infra/wikime-inference/` Modal app (two independent `gpu=["A10G", "L4"]` functions: `embed` BF16 24 GiB RAM + `rerank` BF16 16 GiB RAM, Volume v2 `wikime-model-cache`, separate secrets, `POST /warm`, `raw_score` + `probability`, `50` cap, `scaledown_window=5s`).
  - [x] Add `modal-qwen3` embedding/rerank adapters, async non-blocking reranker pre-warming, versioned scoring config, and `150s`/`150s`/`180s`/`210s`/`200s` timeout chain across `wikime-ai`, `wikime-backend`, and Caddy (keeping `cloudflare.py` and `nvidia/` intact).
  - [x] Prepare fault-tolerant local DB Quadlets (`postgres:18-alpine` volume `wikime_postgres_v18_data`, `qdrant:v1.21.0` volume `wikime_qdrant_v2_data`, disposable `wikime-redis`), `fetch-oci-secrets.py` + `deploy.sh` updates, CI contract test step, and passing local/CI test suites.
  - [x] Deploy Modal, migrate Neon PG 18.7 -> local PG 18 (6/6 parity), re-embed into local `wikime_memories_qwen3_8b_1024` (`115` chunk + `3` summary = `118` exact points), lock provisional `RERANK_RELEVANCE_THRESHOLD=0.10` (`qwen3-rerank-4b-cal-v1-provisional`), cut over `main.yml` + `oci-secrets.json` (leaving `alpha-vault-01` and cloud resources untouched/disconnected), disable `wikime-neon-backup.timer`, and pass deploy-independence + restart verification.
  - NOTE: Added alongside active `V1_053` and `V1_055` at the user's explicit request. Off-host backups and Redis query/rerank caching deferred per user instruction. `RERANK_RELEVANCE_THRESHOLD=0.10` is provisional pending held-out validation (Recall@5/10, nDCG@10, FPR, zero-result rate). Authenticated live browser upload/chat E2E was not run from the server (no user session token).

- [ ] **V1_055: Four-Service Low Level Design Refactor** ([active plan](plans/ongoing/plan_v1_055_four_service_lld_refactor.md))
  - [ ] Freeze behavior and contract baselines across database, backend, AI, and web.
  - [ ] Refactor proven design hotspots behind stable public interfaces, one verified service at a time.
  - [ ] Pass full affected suites and cross-service regression gates without changing user-visible behavior.
  - NOTE: Added alongside active V1_053 at the user's explicit request; V1_053 release and cutover gates remain independent.

- [ ] **V1_053: Knowledge-First Assistant & Three-Layer Ingestion Rebuilds** ([assistant plan](plans/ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md), [ingestion plan](plans/ongoing/plan_v1_053_ingestion_rebuild.md), [repair and release plan](plans/ongoing/plan_v1_053_repair_and_release.md), [cutover runbook](deployment/v1-053-cutover-and-rollback.md))
  - [x] Archive superseded [master plan](plans/completed/plan_v1_053_master_execution.md) and activate only the two rebuild plans.
  - [x] Implement & verify assistant rebuild locally (`KnowledgeAssistantPipeline`, migration `0012`, Layer-2 `knowledge_units` search, 4-layer verification gate, automatic labeled general fallback, all 6 disappearing-message fixes + `chatId` preservation fix, `e2e/chat-message-lifecycle.spec.ts` `10/10`, `test_v1_053_full_pipeline_e2e.py` `33/33`).
  - [x] Implement & verify ingestion rebuild locally (12 synthetic fixtures `12/12`, migration `0013`, hardened ingress & idempotency fixes, XXE/lossless extractors, 3-layer worker handlers, resumable backfill CLI, 5-state review UI + `validateIngestFilesPartial`, `e2e/ingestion-rebuild.spec.ts` `6/6`).
  - [x] Pass full local monorepo verification: DB `172/172`, Backend `263/263`, AI `750/750` (`2` expected xfails), Web Vitest `278/278`, Playwright Chromium `16/16`, `pnpm build` (`18/18`), Infra/Governance `42/42`.
  - [ ] Remaining external/gated steps: live-provider `dev_150` & `obs.md` `20+25+controls+browser` runs, ARM64 Docling benchmark (`DOCLING_ENABLED=False` default), authorized `alpha-home-01` expand/backfill/canary (`wikime_memories_kf_bge_m3_1024`, rollback `wikime_memories_cf_bge_m3_1024` intact), and post-soak legacy module retirement.
  - NOTE: Unclosed `V1_046` live operational observation items (24–48h Neon sleep confirmation, signed Resend webhook event, 3 historical `needs_reconciliation` welcome IDs) remain documented in archived `plan_v1_053_master_execution.md`.

- [x] **V1_054: Chat Composer, Sidebar, Model Menu, and Usage Gauge Polish** ([completed plan](plans/completed/plan_v1_054_chat_ui_polish.md))
  - [x] Clear the chat composer as soon as a query is accepted for submission.
  - [x] Hide the sidebar scrollbar and arrows except while scrolling.
  - [x] Update the model menu to the current model list with original provider logos.
  - [x] Show actual usage inside the usage limit circle and verify the frontend changes.

- [ ] **V1_051: AI Agent Quality, Adaptive Retrieval & Release Gates** ([superseded plan](plans/completed/plan_v1_053_master_execution.md))
  - NOTE: Verified work and remaining gates are merged into V1_053 because the user requested one master plan and sprint checklist. See the active master plan for completion evidence; this original task remains open until its gates pass.
  - [x] Merge the intent, enterprise-checkpoint, and agentic-retrieval research drafts into one pending plan based on the latest V1_049 implementation.
  - [ ] Measure routing, upload, search, evidence, answer, safety, cost, and model-change failures by stage without duplicating completed V1_049 work.
  - [ ] Resolve V1_044's failed abstention gate through its documented re-evaluation and live-provider staging procedure before enabling v2.
  - [ ] Gate future external actions and semantic caching on a concrete product need, permission contract, and measured benefit.

- [x] **V1_052: Plan Archive Organization & Planning Rules**
  - [x] Preserve the latest V1_049 and V1_050 implementations while reconciling the older local plan archive work under a unique task ID.
  - [x] Move Markdown plans into `docs/plans/completed/`, `pending/`, or `ongoing/` according to their current status and repair links.
  - [x] Document the phased checkbox workflow and side-by-side documentation requirement in `RULES.md`.
  - [x] Verify plan inventory and links, make multiple commits, push to origin, and archive the completed plan.

- [x] **V1_050: Refresh NVIDIA Model Portfolio and Production Routing**
  - [x] Verify four hosted models for WikiMe classification/chat, reasoning, embedding, and reranking.
  - [x] Replace the retired Nano classifier and Everyday model; align backend metadata and deployment configuration.
  - [x] Extend NVIDIA readiness coverage and focused tests for all active model roles.
  - [x] Run verification, commit coordinated changes, and push to origin/main.

- [x] **V1_049: Intent-Aware Chat, Unified Upload UX & Functional Model Routing**
  - [x] Complete code-grounded plan [`plan_v1_049_intent_chat_upload_model_routing.md`](plans/completed/plan_v1_049_intent_chat_upload_model_routing.md) and print it in the terminal (authorized alongside existing sprint tasks).
  - [x] Widen and shorten the post-signup privacy modal with responsive layout.
  - [x] Route greetings, conversation, general questions, memory questions, and save/upload requests before retrieval; gate ThoughtChain progress by intent.
  - [x] Publish backend-generated alphanumeric chat URLs on first submission, with reload/history and retry-safe persistence.
  - [x] Unify `/upload`, file attachments, inline review, matching typography, and backend-owned progress presentation.
  - [x] Reduce measured save latency, keep publication work asynchronous, and expose only relevant user-facing stages.
  - [x] Extend validated file ingestion and extraction to source code and structured text; preserve Markdown/PDF/DOCX support.
  - [x] Connect model and effort controls to verified NVIDIA model profiles and request-scoped inference settings.
  - [x] Verify integration, isolation, accessibility, latency, and compatibility; reconcile service docs and release gates.
  - NOTE: V1_004 overlaps intent/model routing only; its cache, LiteLLM, and speculative escalation scope remains deferred. V1_044 accuracy-v2 release gate remains unchanged. Offline provider mocks verify all 6 profile/effort payloads and routing corpus; opt-in live NVIDIA endpoint readiness remains a release-host step when `NVIDIA_API_KEY` is present.

- [x] **V1_001: Improving the Onboarding**
  - [x] Standardize git commit format with `GENAI=YES/NO` convention in `RULES.md` and `GEMINI.md`
  - [x] Establish post-task summary generation (`GIT.md`) and archiving into `docs/history/`
  - [x] Configure `.gitignore` to ignore root `GIT.md`
  - [x] Establish sprint tracking workflow (`SPRINT.md`) and task registration policy in `docs/PROGRESS.md`
  - [x] Add pre-commit policy violation guardrails and task ID validation
  - [x] Create `git-commit` skill (`.agents/skills/git-commit/SKILL.md`) enforcing pre-commit verification and archiving
  - [x] Document system overview and phased technical architecture in `docs/PROGRESS.md`
  - [x] Design multi-layer high-level architecture specification and PlantUML diagram (`docs/diagrams/high_level_design.puml`)
  - [x] Break down architectural phases into roadmap tasks (`V1_002` to `V1_006`)
  - [x] Refine architecture specifications with zero-video-download, parent-child retrieval, and fire-and-forget UX
  - [x] Update PlantUML high-level design diagram (`docs/diagrams/high_level_design.puml`) with idempotency check and deduplication flows
  - [x] Structure modular implementation phases and step-by-step checklists (`PHASE_01` to `PHASE_07`) in `docs/PROGRESS.md`

- [x] **V1_002: Pre-Commit Semantic Conflict & Overlap Resolution Framework** *(integrated into v1 release via `V1_028` & `V1_029`)*
  - [x] Define conflict schemas, draft lifecycle (`QUEUED -> EXTRACTING -> ANALYZING -> AWAITING_REVIEW -> INDEXING -> INDEXED`), and resolution payloads (`KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE`, `DISCARD_NEW`)
  - [x] Implement pre-commit semantic similarity probe (`<0.80` none, `0.80..0.90` warning, `>=0.90` mandatory comparison, identical hash deterministic duplicate; contradictions `<0.90` documented as v1 limitation) and structured claim comparator in `wikime-ai`
  - [x] Implement conflict & ingest triage REST endpoints (`GET /api/v1/conflicts`, `POST /api/v1/conflicts/:id/resolve`, `POST /api/v1/ingest/:id/confirm`)
  - [x] Build client conflict comparison & review card UI (`IngestReviewCard`, `ConflictResolutionDrawer`)
  - [x] Write automated integration tests for threshold boundaries (`0.7999`, `0.80`, `0.8999`, `0.90`), compatible vs contradiction, merge-to-review, and stale-revision `409` reconciliation

- [ ] **V1_003: Enterprise Safety, PII Redaction & Llama Guard Gate**
  - [ ] Deploy Prompt Guard 86M and Llama Guard 3 containerized microservices
  - [ ] Build Ingestion PII text scrubber (Microsoft Presidio) and reversible encrypted PII note vault in canonical cloud storage (Neon PostgreSQL or future Atlas)
  - [ ] Implement Ingress 3-tier safety cascade (Canary/Regex $\rightarrow$ Prompt Guard $\rightarrow$ Llama Guard 3)
  - [ ] Implement real-time Sliding-Window Canary Scanner for streaming SSE responses
  - [ ] Write red-teaming test suite evaluating prompt injection defense and PII protection

- [ ] **V1_004: Semantic Query Cache & Dynamic SLM/Frontier Routing**
  - [ ] Implement Pre-Retrieval Intent Classifier (<50ms) categorizing Chitchat vs Recall vs Actions
  - [ ] Configure Redis RediSearch HNSW semantic vector cache ($\ge 0.95$ cosine match)
  - [ ] Build $O(1)$ Reverse Dependency Cache Invalidator for memory mutations
  - [ ] Implement Composite Query Complexity Evaluator ($C \in [0.0, 1.0]$)
  - [ ] Configure LiteLLM dynamic router steering simple queries to fast SLMs and complex synthesis to Frontier models
  - [ ] Implement speculative SLM generation with early transparent escalation to Frontier models

- [ ] **V1_005: Multi-Tenant Workspaces, RBAC & Audit Logging**
  - [ ] Implement PostgreSQL schema for Organizations, Workspaces, Members, and Collections
  - [ ] Extend Vector DB schemas with engine-level metadata ACL filters
  - [ ] Build FastAPI context guard middleware validating JWT claims and enforcing role permissions
  - [ ] Implement immutable SHA-256 hash-chained cryptographic audit logger
  - [ ] Conduct multi-tenant penetration testing verifying zero cross-tenant vector leakage

- [x] **V1_006: Multi-Repository Architecture, Service Boundaries & Naming Conventions**
  - [x] Define environment-agnostic repository naming rules (why -prod/-dev belong in tags/namespaces, not repo names)
  - [x] Specify strict boundaries and forbidden responsibilities for wikime-web, wikime-backend, wikime-ai, wikime-db, wikime-extractor, and wikime-mobile
  - [x] Define inter-service communication protocols (HTTP/2 SSE, gRPC, RESP3, native Qdrant gRPC)
  - [x] Document 3-stage phased roadmap (Stage 1: Core Web MVP, Stage 2: Deep Extraction, Stage 3: Mobile Ecosystem)
  - [x] Synchronize PlantUML architecture diagram with web-first client and microservice boundaries

- [x] **V1_007: Local Workspace Orchestration & Multi-Repo Services Setup**
  - [x] Document Pattern A (Central Workspace / Umbrella Architecture) in docs/PROGRESS.md Section 8.6
  - [x] Update root .gitignore to ignore /services/*, keeping nested service repositories decoupled
  - [x] Create services/ directory structure with 4 target folders: wikime-web, wikime-backend, wikime-ai, wikime-db
  - [x] Bind / clone frontend repository (git@github.com:SiddhantDeshwal1/wikime-web.git) into services/wikime-web
  - [x] Configure root local developer orchestration (docker-compose.yml) for shared infrastructure

- [x] **V1_008: Layer Documentation Transfer & Infrastructure Cleanup**
  - [x] Remove premature root docker-compose.yml and .env.example
  - [x] Author wikime-web documentation pack under services/wikime-web/docs/
  - [x] Author wikime-backend documentation pack under services/wikime-backend/docs/
  - [x] Author wikime-ai documentation pack under services/wikime-ai/docs/
  - [x] Author wikime-db documentation pack under services/wikime-db/docs/
  - [x] Verify cross-service schema consistency, commit child/workspace changes, and archive plan

- [x] **V1_009: Governance Rules Distribution & Remote Git Push**
  - [x] Push parent WikiMe workspace commits to origin main on GitHub
  - [x] Distribute RULES.md, GEMINI.md, SPRINT.md, git-commit skill, and .gitignore to wikime-web
  - [x] Commit and push wikime-web repository to origin main
  - [x] Distribute governance files, initialize git (git init -b main), and commit in wikime-backend
  - [x] Distribute governance files, initialize git (git init -b main), and commit in wikime-ai
  - [x] Distribute governance files, initialize git (git init -b main), and commit in wikime-db
  - [x] Audit multi-repo git status and push states

- [x] **V1_010: Update Root Project README with Product & High-Level Technical Overview**
  - [x] Author non-technical product overview (problem statement, core second-brain capabilities, user flows)
  - [x] Author high-level technical architecture summary (Next.js, FastAPI, Redis, Qdrant, PostgreSQL, LiteLLM/AI safety)
  - [x] Update root README.md with balanced technical and non-technical sections
  - [x] Verify clarity, formatting, and file cross-references

- [x] **V1_011: Monorepo Consolidation & Multi-Container Docker Orchestration**
  - [x] Migrate repository structure from 4 separate repos to single master monorepo
  - [x] Remove `services/*` from `.gitignore` and remove references to `wikime-web` external URL
  - [x] Update documentation across `docs/PROGRESS.md`, `README.md`, and architecture diagrams reflecting monorepo with 4 containerized services
  - [x] Scaffold `services/wikime-web` with Next.js, Tailwind CSS, and `Dockerfile`
  - [x] Scaffold `services/wikime-backend` with FastAPI, dependencies, and `Dockerfile`
  - [x] Scaffold `services/wikime-ai` with AI service, dependencies, and `Dockerfile`
  - [x] Scaffold `services/wikime-db` with database migration/readiness runner and `Dockerfile`
  - [x] Author root `docker-compose.yml` and `.env.example` orchestrating 4 services and datastores
  - [x] Verify container builds, compose configuration, and single master git tracking

- [x] **V1_012: Document Updated Container Architecture, DB Persistence & Deployment Strategy**
  - [x] Document the 7-container topology (`wikime-web`, `wikime-backend`, `wikime-ai`, `wikime-db-migrate`, `postgres`, `redis`, `qdrant`) and inter-service communication rules in `docs/PROGRESS.md` and `docs/diagrams/high_level_design.puml`
  - [x] Document the `wikime-db` dual-role pattern (shared Python repository library + one-shot migration runner) and polyglot persistence (PostgreSQL source of truth + derived Qdrant/Redis) in `services/wikime-db/docs/ARCHITECTURE.md` and `services/wikime-db/README.md`
  - [x] Document the decoupled CI/CD deployment strategy (`docker-compose.infra.yml` vs. `docker-compose.app.yml`), named volumes, expand-and-contract migrations, off-VPS backups, VPS crash/OOM hardening, and local dev workflow (local containers + deterministic seeds)
  - [x] Update root `README.md` with the updated 7-container deployment topology, DB isolation/safety model, and local dev guidelines
  - [x] Verify documentation consistency, commit with `GENAI=YES`, archive artifacts, and push to `origin main`

- [x] **V1_013: Frontend Auth MVP & Oracle Linux Deployment**
  - [x] Reconcile `services/wikime-web` around one Next.js 15 / React 19 / Tailwind 4 app (`app/`, `next.config.ts`, `postcss.config.mjs`, `@/*` alias, lockfile-aligned `package.json`, quality & test scripts)
  - [x] Implement real authentication UI, memory-only access JWT, HttpOnly refresh-cookie reload bootstrap, logout, responsive `/login`, protected `/chat`, and placeholder MVP states
  - [x] Implement minimal authentication slice in `services/wikime-backend` (`/api/v1/auth/{login,refresh,logout,me}`, `/healthz`, Argon2id, rotating refresh tokens, lockout, strict CORS, non-root runtime)
  - [x] Convert `services/wikime-db` into one-shot `wikime-db-migrate` with forward-only versioned migrations and idempotent `seed-owner`
  - [x] Author multi-stage production Dockerfiles (`wikime-web`, `wikime-backend`, `wikime-db-migrate`) and native parallel dual-arch (`ubuntu-latest` + `ubuntu-24.04-arm`, zero QEMU) GHCR `:production` / `:sha-<sha>` / `:latest` manifest + provenance GitHub Actions CI/CD with zero SSH secrets
  - [x] Author idempotent Oracle Linux 9 Ansible bootstrap (rootless Podman, Quadlet `wikime-postgres.service`, `podman-restart.service`, 2-minute `wikime-auto-deploy.timer` -> `pull-deploy.sh` -> `deploy.sh` pull-based auto-deploy, host Caddy, firewalld, SSH hardening, `/opt/wikime`) and health-gated rollback
  - [x] Verify all frontend, backend, DB, container, and Ansible test gates

- [x] **V1_014: Unslop & Redesign WikiMe Web UI**
  - [x] Establish shared Graphite dark tokens, IBM Plex Sans/Mono typography, 4px spacing scale, unified archival brand mark, and motion curve in `services/wikime-web`
  - [x] Unslop auth and navigation shell (`LoginForm`, `AuthLayout`, `AppShell`, `Sidebar`, `TopActions`, `UserAvatar`)
  - [x] Unslop chat workspace, greeting/context header, composer, streaming message, markdown typography, and citation provenance cards
  - [x] Unslop global overlays (`QuickCaptureBar`, `SearchModal`, `HistoryDrawer`, `LibraryDrawer`)
  - [x] Unslop `/triage` and `/conflicts` operational surfaces across all 9 passes
  - [x] Verify lint, typecheck, Vitest unit suite, production build, and Playwright desktop/mobile screenshots

- [x] **V1_015: Signup, Email Verification, and Social Authentication**
  - [x] Add forward-only migration `0002_signup_oauth_and_outbox.sql` (`users.email_verified_at`, `signup_challenges`, `oauth_identities`, `oauth_states`, `auth_exchange_codes`, `email_outbox`) and preserve seeded owner login continuity
  - [x] Implement open email signup (`/api/v1/auth/signup/{start,resend,verify}`) with Argon2id hashing, hashed 6-digit OTP via Resend (`WikiMe <no-reply@wikime.dev>`), cooldown/attempt/daily caps, atomic account + personal workspace creation, and retryable welcome `email_outbox`
  - [x] Implement Google OIDC and GitHub OAuth sign-in/signup, verified-email checks, non-auto-link email collision guidance, short-lived one-use session exchange (`/api/v1/auth/oauth/exchange`), and explicit account linking/unlinking (`/api/v1/auth/identities`)
  - [x] Build responsive `/login`, `/signup` (with 6-slot OTP entry, paste, resend countdown, and error states), `/auth/callback`, and profile-menu Connected Accounts modal in `services/wikime-web`
  - [x] Add Resend, Google, GitHub, and callback settings to backend config, `.env.example`, `docker-compose.yml`, and Ansible vault/templates with production fail-fast credential checks
  - [x] Update auth API, DB, and web contract docs and pass all DB, backend, frontend, E2E, infra lint, and container build checks

- [x] **V1_016: WikiMe Public Home Page, OLED Theme, Auth Hardening, Email Outbox Worker & OpenBao Deployment Injection**
  - [x] Add forward-only migration `0003_outbox_worker_lease_and_delivery.sql` adding multi-instance claim/lease fields, Resend accepted vs confirmed inbox delivery status fields, and due-message partial index on `email_outbox`
  - [x] Harden backend OTP challenge send/persist atomicity, configure separate `no-reply@wikime.dev` (OTP) and `welcome-no-reply@wikime.dev` (welcome) Resend senders, add public nonsecret `GET /api/v1/auth/capabilities`, and build dedicated multi-instance `wikime-outbox-worker` with atomic claim/lease recovery, bounded backoff, and 24h Resend idempotency reconciliation
  - [x] Establish OLED `#000000` + near-black surface + restrained electric blue + green design tokens (removing amber) and apply consistently across dashboard navigation, chat, composer, capture, triage, conflicts, and overlays
  - [x] Replace `/` redirect with honest public home landing page (keeping `/` visible to signed-in users via updated `AuthGuard`), redesign `/login`, `/signup`, OTP, and `/auth/callback`, and gate Google/GitHub options via `/api/v1/auth/capabilities`
  - [x] Deploy `wikime-outbox-worker` in Compose and Podman/`deploy.sh`, add OpenBao AppRole deployment-time secret injection + internal host/CA routing in Ansible/scripts, and update docs & verification suites

- [x] **V1_017: OCI Vault Instance Principal Deployment-Time Secret Injection**
  - [x] Define non-sensitive env-to-OCI-secret mapping (`infra/config/oci-secrets.json`) and host-side `fetch-oci-secrets.py` using existing `python39-oci-sdk` and Instance Principal auth with timeouts, bounded retries, Base64 decoding, and fail-fast validation
  - [x] Integrate OCI Vault secret fetching into `infra/scripts/deploy.sh` before container stop/recreate using ephemeral `tmpfs` (`$XDG_RUNTIME_DIR`) scoped env files per container (`backend`, `worker`, `migrate`, non-secret `web`), preserving `prod.env` rollback
  - [x] Update Ansible (`main.yml`, `bootstrap.yml`, `prod.env.j2`, `oci-vault.env.j2`, `wikime-postgres.container.j2`) and `infra/README.md` to support secret-free `prod.env` when `wikime_oci_vault_enabled` is true
  - [x] Add automated unit/integration tests for `fetch-oci-secrets.py` and `deploy.sh` OCI Vault flows and verify local infra checks; production cutover remains a separate host operation
  - [x] Reconcile OCI secret versions during the two-minute host poll, pin a validated secret snapshot per deployment, and rotate the existing PostgreSQL role password with automatic rollback while preserving its data volume
  - [x] Gate GHCR publication on infra checks, reject mixed image revisions, and add an Ansible timer control for a verified production cutover

- [x] **V1_018: Unslop & Clean Redesign of WikiMe Web UI**
  - [x] Establish calm Archival Graphite palette (`#0f0f10` / `#141415` / `#19191b` / `#232325`), crisp off-white primary actions, restrained archival cobalt accent (`#6e9ef8`), 4px spacing scale, `12px` minimum type, and `min-height: 100%` scroll fix in `services/wikime-web`
  - [x] Unslop public `/` landing page (`LandingPage.tsx`) removing pill badges, repeated icon-box 3-card grids, uppercase tracked eyebrows, and truncated debug preview in favor of quiet header, clean editorial workflow strip, asymmetric capabilities spec, and realistic product preview
  - [x] Unslop auth views (`AuthLayout`, `LoginForm`, `SignupFlow`, `OtpVerificationForm`, `SocialAuthButtons`, `CallbackPage`, `ConnectedAccountsModal`) removing pill badges, duplicate logo marks, loading ellipses, hardcoded `#FCA5A5`, and drop shadows
  - [x] Unslop dashboard shell, chat workspace, overlays, typography, triage, and conflicts (`AppShell`, `Sidebar`, `TopActions`, `UserAvatar`, `Chat*`, `RichContent`, `CodeBlock`, `QuickCaptureBar`, `SearchModal`, `HistoryDrawer`, `LibraryDrawer`, `Triage*`, `ConflictResolutionDrawer`) migrating all leftover amber hexes and tightening chrome
  - [x] Sync `FRONTEND_DESIGN.md`, Vitest unit tests, Playwright E2E tests, and verify formatting, lint, typecheck, unit, build, E2E, and visual screenshots

- [x] **V1_019: Restore Production Email Signup and Hide Unavailable OAuth**
  - [x] Report email signup availability from Resend configuration and reject unavailable signup early
  - [x] Fail closed on unavailable auth capabilities and hide unconfigured Google and GitHub controls
  - [x] Verify auth tests and complete OCI Vault cutover with a verified backup and healthy services

- [ ] **V1_020: Verify Live Signup Email Delivery**
  - [ ] Send a signup OTP to an approved test address and confirm delivery and account creation

- [x] **V1_021: Establish Root Agent Architecture, Docs Hierarchy, Skills, and OCI Vault Standards**
  - [x] Unify root `AGENTS.md` and `GEMINI.md` with identical rules/index, remove `OPENCODE.md` and duplicate root `skills/`, update `RULES.md` with active-keys-only Vault policy, and add `.agents/skills/{manage-secrets,manage-database,deploy-service}/SKILL.md`
  - [x] Create domain-first documentation under `docs/architecture/`, `docs/authentication/` (`README.md`, `vault.md`, `ssh.md`, `runbooks/`), `docs/database/`, and `docs/deployment/` incorporating `alpha-home-01` and Vault key audit rules
  - [x] Clean inactive `alpha-home-server-*` entries from `infra/config/oci-secrets.json`, add `scripts/authentication/` validation/wrapper tools, and wire naming & sync checks into CI

- [x] **V1_022: Gemini-style Dashboard Shell, Sidebar & Composer Redesign**
  - [x] Add scoped `--gx-*` dashboard tokens, persisted sidebar-expanded and composer-mode UI state, and IBM Plex Sans 300 weight in `services/wikime-web`
  - [x] Rebuild `AppShell`, `Sidebar` (collapsible rail <-> expanded sidebar that pushes the canvas), `TopActions` (single temporary-chat control), and circular `UserAvatar`
  - [x] Build centered `Hero` with radial glow, adaptive pill-to-card `ChatComposer` (image preview, Think menu, mic, submit), and Chat/Capture `ModeSwitcher`
  - [x] Add Vitest coverage, update `FRONTEND_DESIGN.md`, and pass lint, typecheck, tests, build, and Playwright screenshots

- [x] **V1_023: Enable Google OIDC Login in Production**
  - [x] Register `GOOGLE_CLIENT_SECRET` (`alpha-home-01-wikime-google-client-secret`) in `infra/config/oci-secrets.json` and enable `wikime_google_oauth_enabled` + `wikime_google_client_id` in `infra/ansible/group_vars/all/main.yml`
  - [x] Expand OCI secret fetcher (including `worker.env` least-privilege OAuth flag exclusion), naming validator, and backend OIDC readiness verification for enabled Google OAuth
  - [x] Update `docs/authentication/vault.md` and `infra/README.md` active secret inventories and provisioning docs
  - [x] Verify all local gates, commit cleanly without disturbing `V1_022`, push to `origin/main`, and watch GitHub Actions workflows to completion


- [x] **V1_024: Smooth, Lightweight UI Motion**
  - [x] Implement shared dependency-free motion, accessible overlays, expansion, and reduced motion
  - [x] Verify browser interactions, performance, and frontend gates
  - [x] Commit, push, and monitor GitHub Actions

- [x] **V1_025: Add InterviewReady Low Level Design Skill**
  - [x] Copy full `interviewready-low-level-design` skill (`SKILL.md`, `README.md`, `references/`, `assets/`) into `.agents/skills/interviewready-low-level-design/`
  - [x] Register `interviewready-low-level-design` in `RULES.md`, `AGENTS.md`, and `GEMINI.md` (preserving exact `AGENTS.md` / `GEMINI.md` parity)
  - [x] Verify skill tracking, parity/infra checks, commit with `GENAI=YES`, archive sprint artifacts, and push to `origin main`

- [x] **V1_026: Specification Reconciliation & Shared `wikime_db` Storage Package**
  - [x] Reconcile platform/service architecture, DB, AI, and API docs around NVIDIA Nemotron 2,048-dim RAG, PostgreSQL jobs, and review-before-index workflow
  - [x] Add forward-only migration `0004_knowledge_ingestion_and_recall.sql` extending `items` and `audit_logs` and adding `item_versions`, `ingest_drafts`, `upload_sources`, `memory_chunks` (weighted `simple`+`english` FTS), `knowledge_jobs`, `conflicts`, `conversations`, `conversation_messages`, and `api_idempotency_keys`
  - [x] Implement installable shared `wikime_db` package (`pyproject.toml`, Repository Pattern DAOs, `QdrantStore` with 2,048-dim schema guard & UUIDv5 deterministic point IDs, workspace advisory-lock serializer)
  - [x] Verify migration idempotency, existing user preservation, and repository/FTS integration tests

- [x] **V1_027: NVIDIA Model Adapters & Readiness Gate**
  - [x] Implement pooled `httpx.AsyncClient` NVIDIA adapter in `wikime-ai` using Strategy/Factory roles (`STRUCTURE_MODEL`, `CONFLICT_MODEL`, `ANSWER_MODEL`, `EMBEDDING_MODEL`, `RERANK_MODEL`)
  - [x] Enforce `Semaphore(2)` concurrency cap, `Retry-After` bounded backoff, `enable_thinking=False` + Pydantic validation + 1 JSON repair attempt, `input_type=passage|query`, and raw-logit/sigmoid rerank normalization
  - [x] Build `scripts/check_nvidia_readiness.py` and mocked provider fault-tolerance tests (`429`, timeouts, malformed JSON, stream abort)

- [x] **V1_028: Upload, Extraction, Summarization, Conflict Comparison & Review Lifecycle**
  - [x] Implement `POST /api/v1/ingest` (multipart streaming to private `wikime_uploads_data` volume, max 5 files, 10 MiB/file, 25 MiB total, magic-byte validation, transactional `202 Accepted`)
  - [x] Implement isolated subprocess extractors via Strategy/Factory (`.txt`/`.md`, `pypdf` `.pdf` <=100 pages with encrypted/scanned detection, `python-docx` `.docx` with ZIP-bomb guard, <=200k extracted chars)
  - [x] Implement map-reduce summarization for long documents, 400-token/50-overlap chunking, exact hash + `<0.80` / `0.80..0.90` / `>=0.90` similarity & claim comparison, and `GET/PATCH/discard/retry` ingest endpoints

- [x] **V1_029: Serialized Publication, Conflict Decisions & Retry-Safe Qdrant Indexing**
  - [x] Implement `POST /api/v1/ingest/{id}/confirm` & `POST /api/v1/conflicts/{id}/resolve` (`KEEP_BOTH`, `REPLACE_EXISTING`, `MERGE` returning to `AWAITING_REVIEW`, `DISCARD_NEW`)
  - [x] Serialize workspace publication via `pg_advisory_xact_lock`, recheck newly saved memories prior to indexing (`409` refresh on new mandatory conflict or stale `review_revision`), and execute crash-safe Qdrant upserts + superseded version cleanup
  - [x] Add `CLEANUP_EXPIRED_DRAFTS` 7-day draft/file expiration and partial-write reconciliation

- [x] **V1_030: Hybrid RAG Recall, Evidence Grounding, Streaming Chat SSE & Conversations**
  - [x] Implement `POST /api/v1/chat` SSE endpoint + `wikime-ai` `/internal/v1/rag/stream` (query condenser, parallel Qdrant + PostgreSQL FTS `limit=20`, RRF, NVIDIA reranker, authoritative PG ownership/version check, up to 8 passages / 8,000-token budget, adjacent chunk expansion)
  - [x] Enforce strict negative grounding (`"Nothing found in your saved knowledge."` when unsupported, explicit partial-answer gap reporting, real provider error propagation, client disconnect cancellation)
  - [x] Implement `GET /api/v1/conversations*`, `GET/DELETE /api/v1/memories*` + authenticated source downloads, `GET /api/v1/search`, and a curated RAG evaluation test set

- [x] **V1_031: Fresh Workspace Web UI, Unified Upload/Review, Streaming & Fixture Removal**
  - [x] Remove all production fixture imports (`mockAiStream`, `mockHistory`, `MOCK_*`, `INITIAL_MOCK_*`) and wire `LibraryDrawer`, `SearchModal`, `HistoryDrawer`, `Sidebar`, `/conflicts`, and `/triage` to authenticated server APIs with honest empty states
  - [x] Build unified `/upload` leading command (strict boundary check, unknown `/cmd` help) + `Upload` mode button + `QuickCaptureBar` multi-file upload, draft retention on failure, and persistent `IngestReviewCard` (2s visibility-aware polling, editable title/summary, conflict actions)
  - [x] Build `useChatStream` (POST SSE `status`/`token`/`citation`/`no_answer`/`error`/`done`, Stop generation, no duplicate auto-retry, rAF token batching) and clear query/chat caches on logout or workspace change

- [x] **V1_032: CI Gates, `wikime-ai` Dual-Arch Builds, Qdrant/Worker Podman Deployment & OCI Vault**
  - [x] Update `.github/workflows/ci-deploy.yml` (`pnpm format:check`, real `web`/`db`/`backend`/`ai` tests, native dual-arch `wikime-ai` build + `context: .` for Python services)
  - [x] Provision `wikime-qdrant` Quadlet, `wikime_qdrant_data` & `wikime_uploads_data` volumes, `wikime-ai` + `wikime-knowledge-worker`, and Caddy streaming/upload config
  - [x] Register `NVIDIA_API_KEY`, `AI_INTERNAL_TOKEN`, and `QDRANT_API_KEY` in `oci-secrets.json`, update `fetch-oci-secrets.py` / `pull-deploy.sh` / `deploy.sh` / `healthcheck.sh` + tests, and configure feature-flagged rollout (`KNOWLEDGE_RAG_ENABLED`)

- [ ] **V1_033: Cloud Database Migration (Neon PostgreSQL) & Store Governance**
  - NOTE: Verified work and remaining gates are merged into V1_053 because the user requested one master plan and sprint checklist. See the active master plan for completion evidence; this original task remains open until its gates pass.
  - [x] Phase 0: Register task, align `dataops/PLAN.md`, establish live DB/host inventory, and verify Neon `alpha-home-01-wikime-postgres` (`flat-brook-78326106`) capacity
  - [x] Phase 1: Make deployment, Vault secret fetcher (`POSTGRES_PROVIDER=local|neon`), Ansible, `wikime-db-migrate`, `wikime_db`, `wikime-backend`, and `wikime-ai` independent of local PostgreSQL (with TLS `verify-full` and least-privilege role grants)
  - [x] Phase 2: Provision `wikime` DB/roles/rehearsal branch in dedicated `alpha-home-01-wikime-postgres` (`flat-brook-78326106`, PG 18.7), test `pgcopydb --follow` (per Step 2.5 boundary), and pass write-paused PG 18 `pg_dump`/`pg_restore` rehearsal (`0.32s`/`16.11s`) + parity & TLS checks
  - [x] Phase 3: Execute approved PostgreSQL cutover to Neon with write freeze (`0.35s` dump / `13.65s` restore), parity gate (`23` tables / `76` indexes / `111` non-`NOT NULL` constraints / `4` migrations), live HTTPS & worker probes, and 14-day local `wikime_postgres_data` hold (`2026-12-25`)
  - [ ] Phase 4: Register WikiMe Neon in DataOps for encrypted 24h OCI Object Storage backups and isolated restore drill before Pulse marks protected
  - [ ] Phase 5: Sync architecture/roadmap docs (disposable local Redis, Qdrant Cloud gating, MongoDB Atlas contract) and verify all gates

- [x] **V1_034: Spring-Animated PromptInput & Inline GlyphMound Voice-to-Text UI**
  - [x] Configure Tailwind v4 `tw-animate-css`, `#0b0b0b` / `#f4f4f4` shadcn theme tokens in `services/wikime-web/app/globals.css`, and jsdom observer/canvas polyfills in `vitest.setup.ts`
  - [x] Create `services/wikime-web/components/ui/ai-chat-input.tsx` (`PromptInput`, `320px -> 480px` spring resize, model dropdown, effort bars, image attachments & FLIP gallery modal, streaming stop & voice slot)
  - [x] Create `services/wikime-web/components/ui/glyph-mound-voice-input.tsx` (`GlyphMoundVoiceInput` canvas glyph/dot mound + real Web Speech API & `AnalyserNode` mic levels + inline embedded mode)
  - [x] Integrate `PromptInput` + inline `GlyphMoundVoiceInput` morph into `ChatComposer.tsx` and `/chat` workspace, update `FRONTEND_DESIGN.md` & unit/E2E tests, verify all checks pass, and push to `origin main`

- [x] **V1_035: Chat Composer Width, Attachment Tray & FLIP Gallery, Planetary BG, and Thinking-Phase ThoughtChain UI**
  - [x] Phase 0: Register `V1_035` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, create `plan_v1_035_chat_composer_thought_chain.md`, and capture baseline screenshots
  - [x] Phase 1: Widen `PromptInput` (`640px -> 960px`) & `GlyphMoundVoiceInput`, remove `ModeSwitcher` & `Hero` Explore buttons (guarding persisted upload mode and preserving `/upload`), and add obsidian `#030308` planetary horizon background (`PlanetaryHorizonBg`)
  - [x] Phase 2: Enlarge attachment thumbnails (`96px`), build independent `z-0` sliding-behind `120px` tray with retained closing animation & URL cleanup, full `opening -> open -> closing -> unmounted` FLIP gallery lifecycle, document tile presentation, and unaccepted-attachment preservation
  - [x] Phase 3: Build CSS-animated `ThoughtChain` primitives (`Collapsible`, `Badge`, `ShimmerText`), emit optional SSE `stage` (`retrieving`, `generating`) in `wikime-ai`, and connect transient progress to `useChatStream` -> `StreamingMessage`
  - [x] Phase 4: Update `FRONTEND_DESIGN.md`, unit tests (`vitest`), Python tests (`pytest`), and Playwright motion/layout tests, inspect desktop/mobile screenshots, and verify all CI gates pass

- [x] **V1_036: Ghost 404 Page & Reusable ModalCard Standard**
  - [x] Phase 0: Register `V1_036` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, create `plan_v1_036_ghost_404_modal_card.md`, and establish baseline 404 & dialog checks
  - [x] Phase 1: Download local ghost PNG (`public/images/ghost-404.png`), add layered CSS animations + reduced-motion rules (`app/globals.css`), create `components/ui/ghost-404-page.tsx` with scoped `Signika`/`DM_Sans` fonts and accessible disclosure, and wire `app/not-found.tsx`
  - [x] Phase 2: Add optional `descriptionId` to `components/motion/MotionDialog.tsx`, create `components/ui/modal-card.tsx` (`ModalCard`, `ModalCardFeature`, footer action helpers), and keep existing dialogs unchanged
  - [x] Phase 3: Update `docs/FRONTEND_DESIGN.md`, add Vitest & Playwright coverage (`ghost-404`, `modal-card`, `motion`, reduced-motion, no-JS, responsive/HTTP 404 checks), verify visual parity screenshots, and pass all CI gates

- [x] **V1_037: Homepage Redesign — Capsule Nav, OrbitHero, OrbitalGalleryHero & Illustrative Pricing**
  - [x] Phase 0: Register `V1_037` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, create `plan_v1_037_homepage_redesign.md`, and establish local marketing assets & typography
  - [x] Phase 1: Build typed homepage config & currency utilities (`integer cents`, single currency formatter, 20% yearly discount), scoped `Newsreader`/`Inter` fonts, warm ivory `#fbfaf7` marketing styles, and local hero/workspace preview assets (zero inline base64 payloads)
  - [x] Phase 2: Implement `OrbitHero` (capsule navigation with active section pill, `1440x981` desktop stage + independent tablet/mobile flow, 339px curved 3D glass orbit panels from typed React data, rAF ring outside React state, visibility/off-viewport auto-pause & pause/resume toggle, floating side cards, circular badge, and doc-format badge stack) and `OrbitalGalleryHero` (1,000px gallery with 500px orbit of 10 upright counter-rotating 16:9 previews across 5 illustrative WikiMe workspace states, central ivory mask, mobile scroll-snap gallery, and 3-column Capture/Review/Recall strip)
  - [x] Phase 3: Implement `AnimatedPrice` & `PricingSection` (Pro `$20`/`$16`/`$192`, Pro Plus `$100`/`$80`/`$960`, Business `$1,000`/`$800`/`$9,600`, sliding Monthly/Yearly `Save 20%` pill, changed-digit-only tabular crossfade, SR complete-price label, disabled `"Subscriptions coming soon"` buttons + active `"Get started with WikiMe"` link, illustrative disclosure), compact footer, and wire `components/home/LandingPage.tsx`
  - [x] Phase 4: Update `docs/FRONTEND_DESIGN.md`, write/update Vitest & Playwright responsive/motion/pricing/SR tests, visually verify `375/768/1024/1440` + 200% zoom + short viewports, pass all local checks, commit, push to `origin/main`, and verify GitHub Actions pass

- [x] **V1_038: Authentication Redesign — Black Dot-Matrix Canvas, Compact Card Shell & Preserved Auth Flows**
  - [x] Phase 0: Register `V1_038` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_038_auth_redesign.md`
  - [x] Phase 1: Build shared Canvas 2D dot-matrix background (`AuthDotBackground` with 30fps cap, DPR<=2, hidden-tab pause, static reduced-motion, CSS fallback, no Three.js), scoped Inter font (`--font-auth-sans`), `.wm-auth*` transitions/reduced-motion CSS (`app/globals.css`), compact `#121212` `AuthCard` shell, and persistent `(auth)/layout.tsx`
  - [x] Phase 2: Restyle `LoginForm`, `SignupFlow`, `OtpVerificationForm`, `SocialAuthButtons` (below form with conditional divider), and `/auth/callback`, preserving all validation, password reveal, focus-on-first-invalid-field, rate-limit/lockout, OTP verification, Google OAuth capability gating, and `Back to WikiMe` footer link
  - [x] Phase 3: Update `docs/FRONTEND_DESIGN.md` (documenting `AuthDotBackground`, `AuthCard`, and full-page auth exception to `ModalCard`), update/add Vitest + Playwright E2E coverage (including mobile/short viewports, reduced motion, canvas fallback, and visual screenshots), verify all checks, commit, push to `origin/main`, and monitor CI until passing

- [x] **V1_039: Chat & Homepage UI Polish, 60fps Transitions, Motion Principles & Frontend Docs**
  - [x] Phase 0: Register `V1_039` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_039_ui_polish_motion_principles.md`
  - [x] Phase 1 (Chat UI): Slightly increase collapsed `PromptInput` height (`compact` state only), animate `PlanetaryHorizonBg` with subtle orbital drift/breathing until the user's first prompt is sent (pausing afterward), and add multi-file drag/drop stacking in `PromptInput` (leaving `ThoughtChain` untouched)
  - [x] Phase 2 (Homepage UI): Add buttery smooth 60fps anchor scrolling for header/footer section buttons, slightly slow `AnimatedPrice` digit transitions, remove top `Get started` / `See how it works` CTAs, remove all `Pause motion` buttons, remove bottom `Get started with WikiMe` button, and simplify `HomeNav` right CTA to only `Try WikiMe`
  - [x] Phase 3 (60fps Page Transitions & Applied Motion Principles): Add GPU-composited 60fps page transitions (`app/template.tsx` + CSS `@view-transition`), upgrade `IngestReviewCard` continuous step-connector progress (`ThoughtChain` untouched), live password requirement feedback in `SignupFlow`, elastic list overscroll (`useElasticOverscroll`), subtle completion particle burst (`CompletionBurst`), and natural empty-state transitions across drawers/pages
  - [x] Phase 4 (Docs & Verification): Document all 11 motion/interaction principles and `V1_039` updates in `services/wikime-web/docs/FRONTEND_DESIGN.md`, update/add Vitest & Playwright E2E tests, pass all checks (`format:check`, `lint`, `typecheck`, `test`, `build`, `test:e2e`), create feature-grouped commits, push to `origin main`, and monitor CI until passing

- [x] **V1_040: Alert Stacks, `/settings`, `/profile` AI Token Heatmap, Post-Signup Privacy ModalCard, Dark 3D Footer & Non-Sticky HomeNav**
  - [x] Phase 0: Register `V1_040` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, create `plan_v1_040_ui_settings_profile_footer.md`, install `motion`, self-host local `Outfit` `.woff2`, and register semantic CSS tokens
  - [x] Phase 1 (DB, AI & Backend): Add migration `0005_user_preferences_and_token_usage.sql` (`users.share_testing_data`, `users.privacy_notice_acknowledged_at`, `daily_ai_token_usage`), capture token spend in `wikime-ai` + `wikime-backend`, expose `GET /api/v1/usage/tokens` and `PATCH /api/v1/auth/preferences`
  - [x] Phase 2 (AlertStack & Privacy ModalCard): Build `components/ui/alert-stack.tsx` (matching icon & border colors) + wire `AppShell` Sonner toaster styling, build `PrivacyConsentModal` via `ModalCard` (`"We value your privacy"` + `"Share data for testing purposes"` checkbox) triggered after OTP & OAuth signup
  - [x] Phase 3 (`/profile` Token Heatmap & `/settings` Page): Build green `ActivityHeatmap` (`motion/react` + CSS module) on `/profile` and dedicated `/settings` dashboard consolidating account, connected accounts, privacy toggle, preferences, and alerts with `Sidebar`/`UserAvatar` navigation
  - [x] Phase 4 (Homepage Header & Dark Editorial 3D Footer): Remove sticky positioning from `HomeNav`, replace landing footer with `#000000` `HomeFooter` & cropped satin-blue 3D `wikime` wordmark (`HomeFooterWordmark`)
  - [x] Phase 5 (Docs, Verification, Feature Commits & CI): Update `FRONTEND_DESIGN.md` (alert stack mandatory rule, `/profile`, `/settings`, `PrivacyConsentModal`, footer, header), pass all frontend/backend/AI/DB/E2E tests & screenshot inspection, create feature-grouped commits, push to `origin main`, and watch CI until passing


- [x] **V1_041: Text Knowledge Accuracy Design & Documentation Reconciliation**
  - [x] Publish the approved text-only ingestion, retrieval, verification, prompt, storage, and evaluation design.
  - [x] Reconcile prior architecture, service contracts, frontend/database docs, and roadmaps; retain historical context.
  - [x] Validate links and documentation consistency; commit only this documentation change.
  - **NOTE:** Documentation only; future runtime implementation remains pending. User explicitly requested no changes to `SPRINT.md`.

- [x] **V1_042: Dashboard GPU Fix, Sidebar/Profile Submenu UX, Settings AnimatedSidebar & Sub-Routes, Personalized Hero, Typography/Icon Alignment & Redis + Browser Caching**
  - [x] Phase 0: Register `V1_042` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_042_dashboard_ux_cache.md`
  - [x] Phase 1 (Backend & Redis Cache Infrastructure): Add `redis` dependency, `app/cache.py` read-through/tag-invalidated cache, collapse `get_auth_context` 2-query lookup into 1 SQL query, emit `ETag`/`Cache-Control: private`, add disposable local `wikime-redis` (`redis:7.4-alpine`, `--save "" --appendonly no`) in `deploy.sh` & Ansible Quadlet, and update DB/backend tests & docs
  - [x] Phase 2 (GPU Idle Fix, Hero Typewriter, Unified Font & Thicker Icons): Replace SVG `feGaussianBlur` & infinite drift loops in `PlanetaryHorizonBg` with static GPU-cached CSS radial gradients, implement personalized ~100-template typewriter+backspace+cursor `Hero`, enforce `AlertStack` `IBM Plex Sans` weights across dashboard/modals/menus, and standardize UI icons on `strokeWidth={2}`
  - [x] Phase 3 (`DropdownMenu01` Submenu & Chat Sidebar UX): Build shadcn `Avatar` & `DropdownMenu`, update `UserAvatar` (with `My Profile`, `My Subscription`, `My Invoice`, `Account Settings`, `Signout`), remove Settings button from `Sidebar`, expand collapsed `Sidebar` on clicking anywhere inside rail without remounting menus, and switch nav links to `<Link prefetch>`
  - [x] Phase 4 (Settings `AnimatedSidebar`, Dedicated `/settings/*` Routes, Slim `/profile` & Slim `/settings`, Client Caching): Add BeUI `AnimatedSidebar` (`Profile`, `Accounts`, `Privacy`, `Manage subscriptions`, `Export / import data`), create `/settings/{profile,account,privacy,subscription,data}` routes, strip `Personal · owner` & calendar helper caption from `/profile`, scope `/settings` to Connected Accounts + Privacy Testing Data only, and add `sessionStorage`-persisted TanStack Query caching & `ConnectedAccountsSection` query cache
  - [x] Phase 5 (Docs, Tests, Screenshots, Feature Commits, Push & CI): Update `FRONTEND_DESIGN.md`, pass all unit/Python/infra/build/E2E tests & screenshot inspection, create feature-grouped commits (`GENAI=YES`), push to `origin/main`, and watch GitHub Actions until all jobs pass

- [x] **V1_043: OLED Black Theme, 5h & Weekly Token RateLimitMeters & Gauges, Non-Collapsible Settings Search Sidebar, Smooth Chat Sidebar Motion & Curvy AlertStack**
  - [x] Phase 0: Register `V1_043` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_043_oled_limits_sidebar_polish.md`
  - [x] Phase 1 (Database & Backend Rolling Quota Windows): Add migration `0006_token_usage_windows.sql` (`ai_token_usage_events`), update `TokenUsageRepository` + `POST /api/v1/chat` + `GET /api/v1/usage/tokens` with Redis-cached 5h (`50,000`) & 7-day weekly (`500,000`) non-blocking limits, and pass `wikime-db` & `wikime-backend` `pytest` suites
  - [x] Phase 2 (OLED Theme, `RateLimitMeter`, `Gauge`, Curvy `AlertStack` & Thinner `MicIcon`): Standardize dashboard/sidebar/settings/profile/submenu tokens to `#000000` OLED black, build `RateLimitMeter` (`rate-limit-meter-utils`) and `Gauge` (`green -> blue -> yellow -> red`), update `AlertCard`/`Toaster` to `rounded-2xl` smooth transitions, and slim `MicIcon` stroke
  - [x] Phase 3 (`ProfileView`, `UserAvatar`, `SettingsSidebarShell` & Chat `Sidebar`): Remove `"Open settings"` from `ProfileView` & add 5h/weekly `RateLimitMeter`s; replace `"My Invoice"` in `UserAvatar` with display-only Weekly Limit bar+`Gauge`; make Settings sidebar non-collapsible with top transparent curvy `"Back to app"`, live search bar, and zero `"Back to chat"` buttons; add Chat `Sidebar` footer `Gauge` submenu, bigger/thicker/curvier icons, remove `"Expand sidebar"` button, and smooth 60fps `motion.aside` expand/collapse
  - [x] Phase 4 (Docs, Tests, Screenshots, Push & CI): Update `FRONTEND_DESIGN.md`, update & expand Vitest + Playwright E2E tests, verify all checks & screenshots, commit in feature-grouped commits (`GENAI=YES`), push to `origin/main`, and monitor GitHub Actions until passing

- [ ] **V1_044: Sequential Implementation of WikiMe's Text Knowledge Layer ([superseded plan](plans/completed/plan_v1_053_master_execution.md))**
  - NOTE: Verified work and remaining gates are merged into V1_053 because the user requested one master plan and sprint checklist. See the active master plan for completion evidence; this original task remains open until its gates pass.
  - [x] Phase 0: Establish an executable baseline (repository/code/migration/test-resource inventory, 300-question benchmark corpus & 150/150 split, opt-in live-provider runner, baseline development run & defect reproductions)
  - [x] Phase 1: Shared contracts and provider capabilities (`EvidenceRef`, `Assertion`, `QueryPlan`, `AnswerDraft`/`AnswerVerification`, manifests, `KNOWLEDGE_ACCURACY_V2_ENABLED`, `QUERY_MODEL`/`VERIFY_MODEL`, lossless tokenizer & readiness gate)
  - [x] Phase 2: Authoritative source and evidence storage (forward-only v2 schema & migrations, tenant-safe repositories, revision-aware workflows, build lifecycle, shared exact hashing)
  - [x] Phase 3: Lossless parsing, chunking, and context (lossless source slicing & Unicode handling, structural blocks, parent links, bounded chunks & overlap, verified contextual prefixes)
  - [x] Phase 4: Assertion extraction and verification (versioned prompt templates, section-batched extraction, exact span resolution, deterministic & semantic support verification, faithful summaries, checkpointing)
  - [x] Phase 5: Review, corrections, and conflict resolution (additive review/correction APIs, assertion-level conflict candidate retrieval & bounded comparison, explicit user decisions & merges, `IngestReviewCard` inspection)
  - [x] Phase 6: Crash-safe publication and derived indexing (build artifacts & deterministic UUIDv5 Qdrant indexing, short advisory-locked activation without long DB locks, deletion & correction propagation)
  - [x] Phase 7: Query understanding and clarification (`QueryPlanner` & bounded variants, SSE `clarification` transport & continuation)
  - [x] Phase 8: Hybrid retrieval, routing, and relevance (40/40/20 dense/lexical/identifier search, summary-to-child routing, RRF `k=60`, PG scope/version verification, calibrated reranking & ablations)
  - [x] Phase 9: Evidence assembly and sufficiency (12-passage/10,000-token source-preserving pack with 4 expansion slots, sufficiency assessor, 1-round corrective retrieval, scoped exhaustive scan)
  - [x] Phase 10: Drafting, verification, and approved delivery (server-side structured composer, full-prose verification & 1-shot repair, pre-release PG recheck, progressive verified SSE & atomic persistence)
  - [x] Phase 11: Frontend integration, observability, and reliability (`useChatStream`, waiting/verification UI, citation inspection, clarification/conflict UX, token accounting, redacted diagnostics & load bounds)
  - [ ] Phase 12: Legacy compatibility, backfill, and final acceptance (Stage 12.1 implemented & PG18-verified; Stage 12.2 frozen once-only 150-question held-out evaluation executed & release-readiness report published before A1/A2 — BLOCKED on `unanswerable_abstention_rate: 3/9 < 0.95` + documented re-evaluation required after A1/A2; `P12.S3.T2` push to `origin/main` awaiting explicit user approval; `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved)
  - [x] Add-on A1: Access and tag synchronization (migration `0008`, `KnowledgeTagSyncRepository`, live `workspace_members` check in `_V2_ACTIVE_CHUNK_WHERE`, `TagVectorSyncWorker`, `V2HybridRetriever` PG re-verification, `PUT /api/v1/memories/{item_id}/tags`) — see [`plan_v1_044_addons_a1_a2.md`](plans/completed/plan_v1_044_addons_a1_a2.md)
  - [x] Add-on A2: Embedding compatibility and rebuild (`EmbeddingFingerprint`, migration `0009`, `V2BuildArtifactBuilder`/`LegacyBackfillRunner`, fail-closed `EmbeddingCompatibilityError` guard, resumable `ReembedGenerationRunner` + safe rollback)
  - [x] Add-on A3: Explicit retrieval and answer evaluation (completed in Phase 12)

- [x] **V1_045: Qdrant Cloud Vector Store & OCI Vault Mapping (`alpha-home-01-wikime-qdrant-01`)** *(implemented & verified locally; host `--check-only` / push separate)*
  - [x] Phase 1: Register `QDRANT_API_KEY` (`alpha-home-01-wikime-qdrant-01`, `when:QDRANT_ENABLED=true`, targets `migrate`/`backend`/`ai`/`knowledge_worker`) in `infra/config/oci-secrets.json` and add `QDRANT_PROVIDER=local|cloud` support in `validate-oci-secrets-map.py` & `fetch-oci-secrets.py`
  - [x] Phase 2: Update Ansible (`main.yml`, `prod.env.j2`, `bootstrap.yml`) and `deploy.sh` for Qdrant Cloud (`https://80f72bc9-d7d3-4801-a148-8d0f9b1136fa.ap-northeast-2-0.aws.cloud.qdrant.io`, `wikime_qdrant_enabled: "true"`, skip local `wikime-qdrant` container in cloud mode)
  - [x] Phase 3: Verify `QdrantVectorStore` / `wikime-backend` / `wikime-db-migrate` HTTPS cloud config & add automated `QDRANT_PROVIDER=cloud` tests
  - [x] Phase 4: Reconcile `infra/README.md`, `docs/database/README.md`, `docs/authentication/vault.md`, and run local validation/deploy suites (`validate-oci-secrets-map.py`, `test_deploy_oci_vault.sh`, `test_pull_deploy.sh`)

- [ ] **V1_046: Let Neon Sleep Between Real Work (Zero Idle Pools, Redis Wake Signals, 03:00 UTC Scan & Signed Resend Webhooks)** *(code, DB migration `0010`, infra & tests implemented & verified locally; live Neon 24–48h observation, 2-email Resend dashboard closure, & post-deploy `oci-secret-add` activation remain operational post-deploy steps)*
  - NOTE: Verified work and remaining gates are merged into V1_053 because the user requested one master plan and sprint checklist. See the active master plan for completion evidence; this original task remains open until its gates pass.
  - [x] Phase 1: Repository pool/worker/`/healthz` baseline audit + `min_size=0`/`max_inactive_connection_lifetime=60` pools, DB-free `/healthz` vs DB `/readyz`, and skip starting `wikime-knowledge-worker` when AI/RAG is disabled
  - [x] Phase 2: Post-commit disposable Redis wake signals, local retry/lease timers, Redis reconnect without PG queries, and single 03:00 UTC daily recovery scan
  - [x] Phase 3: Migration `0010` (`email_webhook_inbox` + `email_outbox` reconciliation columns), `POST /api/v1/webhooks/resend` with pre-DB Svix HMAC verification & provider-time ordering, stop `GET /emails` polling & 24h stale `needs_reconciliation`
  - [x] Phase 4: Reconcile Redis deployment wiring, `/readyz` probes, `alpha-home-01-wikime-resend-webhook-secret` activation runbook (`manage-secrets`), and full verification suites (post-deploy 24–48h live Neon observation & Resend dashboard inspection remain after deploy)

- [x] **V1_047: Enable Live AI, Uploads & Hybrid RAG Retrieval (v1 Production Rollout)**
  - [x] Phase 1: Map `NVIDIA_API_KEY` (`alpha-home-01-wikime-nvidia-api-key`) and `AI_INTERNAL_TOKEN` (`alpha-home-01-wikime-ai-internal-token`) in `infra/config/oci-secrets.json`, reconcile Nemotron 3.5 model IDs and flip `wikime_ai_enabled: "true"` + `wikime_knowledge_rag_enabled: "true"` in `infra/ansible/group_vars/all/main.yml` (keeping `KNOWLEDGE_ACCURACY_V2_ENABLED=False`), set calibrated `RERANK_RELEVANCE_THRESHOLD=0.022`, and update active secret/deployment docs
  - [x] Phase 2: Verify local infra checks, Python/web test suites, and live NVIDIA NIM readiness (`check_nvidia_readiness.py --require-key` `all_ok: true` on `alpha-home-01`)
  - [x] Phase 3: Create feature-grouped commits (`GENAI=YES`), push to `origin/main`, and watch `.github/workflows/ci-deploy.yml` until all checks and GHCR image builds pass
  - [x] Phase 4: Deploy to `alpha-home-01` (host config sync, Vault `--check-only`, `pull-deploy.sh`/`deploy.sh` rollout) and verify end-to-end live pipeline (`/readyz`, upload -> extract -> review/confirm -> Qdrant `INDEXED` -> `/chat` RAG streaming retrieval + negative grounding)

- [x] **V1_048: Full Cross-Browser Voice-to-Text Pipeline (Browser Audio Capture + Backend/NVIDIA NIM ASR)**
  - [x] Phase 1: Add NVIDIA NIM ASR adapter (`POST /internal/v1/audio/transcribe`, `ASR_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `NVIDIA_ASR_URL=https://integrate.api.nvidia.com/v1/chat/completions` `input_audio` + multipart fallback, pooled retry client, redacted logging) and infra/Caddy `microphone=(self)` wiring
  - [x] Phase 2: Add backend audio proxy endpoint (`POST /api/v1/audio/transcribe` with `KnowledgeAuthDep`, audio magic-byte/size validation, `AiServiceClient.transcribe_audio`)
  - [x] Phase 3: Upgrade `wikime-web` voice capture (`MediaRecorder` + 16 kHz mono WAV encoder, optional `SpeechRecognition` live interim preview, removal of fake `liveMode` demo simulation fallback, honest permission/error feedback via `AlertStack`, and `POST /api/v1/audio/transcribe` client integration)
  - [x] Phase 4: Verify all AI, backend, web, and infra tests, create feature-grouped commits (`GENAI=YES`), push to `origin/main`, and verify CI + live `/api/v1/audio/transcribe` on `alpha-home-01`
