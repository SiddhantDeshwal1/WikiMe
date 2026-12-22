# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_053 - WikiMe Master Execution (merged V1_033, V1_044, V1_046, V1_051)
- **Started:** 2026-12-19 20:12:27
- **Plan:** `docs/plans/ongoing/plan_v1_053_master_execution.md`
- **Merged work:** V1_033 Neon recovery, V1_044 knowledge accuracy gate, V1_046 Neon/Resend live operations, and V1_051 AI quality. Their prior sprint checklists are preserved in Git history; open work and blockers are tracked only in the master plan.

## Sprint Checklist (`V1_053`)

- [x] Phase 0: Consolidate plans and sprint records; inventory branch, flags, model roles, and all open blockers.
- [x] Phase 1: Build labeled AI quality baseline and stage traces.
  - NOTE: Completed locally with redacted evidence in `v1_053_phase1_baseline.md`, `v1_053_e2e_trace.json` (8 HTTP SSE cases + Playwright Chromium `AQ001`/`AQ017`/`AQ013` PDF upload + PG18/Qdrant/NVIDIA probes), and `v1_053_v2_dev_stage_trace.json`. Live text routing measured `25/29 = 86.2%`. Live NVIDIA `embed-1b` (`400 DEGRADED`) and `rerank-1b` (`ReadTimeout`) are currently failing upstream. Live `wikime.dev` 25-question `obs.md` dry run moved to `## Test todo` at end of master plan.
  - NOTE: The master plan now includes an unchecked full chat-path dry run using the exact 25 prompts and expected answers in `docs/history/ai-implementation/v1_053_obs_pipeline_25_eval.md`. The current memory-route error is `NVIDIA_UPSTREAM_ERROR: NVIDIA API transport error after 1 attempts: ReadTimeout`; the other 13 prompts received generic uncited answers. The run must cover upload/review/worker publication, scoped PostgreSQL and Qdrant verification, authenticated chat, reranking, SSE, and the visible answer before Phase 1 can close.
- [x] Phase 2: Correct demonstrated routing and upload failures.
  - NOTE: Live NVIDIA routing improved `25/29 (86.2%) -> 28/29 (96.55%)` (target `>=95%`, zero greeting retrieval; `AQ028` sole mismatch). Added `is_no_file_upload_request()` guard and fixed backend `effective_model: null` telemetry. Tests: AI `7 passed`, backend `69/69` on PG18. Report: `docs/history/ai-implementation/v1_053_phase2_report.md`.
- [x] Rollout & Data Protection (2026-12-20): Verified `alpha-home-01` running `c1f4fd6` + live FTS fallback (`HIT` `degraded_fts_only`, `MISS` `degraded_no_match`), pinned 3 chat models in `/opt/wikime/env/prod.env` (backup kept, embed/rerank untouched), gitignored `/docs/knowledge_base/obs.md`, and scrubbed personal details from tracked reports/fixture (`c7d9fa0` history caveat noted).
- [x] Phase 6 (2026-12-20 — ahead of 2026-12-25): Completed V1_033 independent Neon recovery.
  - NOTE: Created private versioned OCI bucket `alpha-database-backups` (`NoPublicAccess`, `versioning: Enabled`, `ap-mumbai-1`, namespace `bmr9y5652f5e`) + scoped IAM policy `alpha-database-backups-access` (`alpha-instances`). Generated laptop-only RSA-4096 GPG recovery keypair (`F517 3D3D 314E BBC4 E68A 5A5B 7D5F 2130 3476 C573`; public key only on `alpha-home-01`). Installed `infra/scripts/neon-backup-dataops.py` + daily `03:30 UTC` `wikime-neon-backup.timer` (`5` retained generations, `wikime_backup` direct TLS `verify-full`, `postgres:18-alpine`). First live backup `wikime-neon-20261220T160648Z.dump.gpg` (`133,955` B, SHA-256 verified) passed isolated laptop PG 18 restore drill (`38` tables, `3` items, `6` versions, `117` chunks, `4` users, `3` outbox, `11` migrations through `0011`). Local cutover hold dumps preserved through `2026-12-25`.
- [ ] Phase 7: Complete V1_046 Neon sleep and Resend live operations.
  - NOTE: Vault `--check-only` `11/11` PASS; `RESEND_WEBHOOK_ENABLED=true` live (`POST /api/v1/webhooks/resend` unsigned -> `401 INVALID_WEBHOOK_SIGNATURE`); Redis wake channels live (`wikime:wake:outbox NUMSUB=1`, `wikime:wake:knowledge NUMSUB=1`); workers healthy (`IDLE_POLL_SECONDS=360`). Over `6h 44m` (`2026-12-20 09:23Z -> 16:07Z`), Neon burned only `+0.13 CU-h` (`+481s`, `7.8%` duty cycle, `25.36 -> 25.50 CU-h`, `~14 CU-h/mo` pace vs `100` cap!). **Open:** 24–48h sleep confirmation, 1 real signed webhook row in `email_webhook_inbox` (currently `0`), and owner dashboard review of 3 `needs_reconciliation` welcome rows (`10ccd51b`, `259574e8`, `cb4fda8e`).
- [x] Phase 3 (2026-12-20 — cutover live; broader calibration tracked in Recovery P3 / Phase 4): Switched production retrieval to all-Cloudflare Workers AI (`@cf/baai/bge-m3` `1024`-dim + `@cf/baai/bge-reranker-base`, `e65607c`, CI run `50646866835`), hardened reranker ID/completeness/range validation + tests, and reconciled stale `2048`-dim docs.
  - NOTE: Rebuilt `wikime_memories_cf_bge_m3_1024` (`green`, `61` points, `dim=1024`, exact point-ID parity, `wikime_memories_v1_2048` kept for rollback). Vault `--check-only` `11/11` PASS; least-privilege scoping verified. Live `HybridRetriever` verified (`MATCH` `degraded_reason=None` `top_score=1.0`, `UNANSWERABLE` `survivors=0`, `CROSS_USER` `0` hits). `0.02` threshold needs broader `dev_150` calibration alongside Phase 4 and `## Test todo`. Local ARM64 Qwen3/BGE saved under `## Optional local retrieval todo`.
- [ ] Phase 4: Resolve abstention failures and pass V1_044 release gates.
  - NOTE: Live `dev_150` fixes verified: `V2AnswerComposer._apply_sufficiency_guards()` downgrades `UNSUPPORTED`+`PARTIAL` -> `ABSTAIN` (`0/9 -> 8/8` abstentions, `0` forbidden leaks); `ANSWER_VERIFIER_SYSTEM_PROMPT` tightened (`Q221`/`Q224`/`Q225` `3/3 VERIF_OK`); `AQ028` fixed (`obs_indirect_25`: `12 -> 16` `memory_question`; `AQ016` passed adapter at `max_tokens=512`). See `v1_053_recovery_p4_report.md`. Holdout untouched; v2 remains disabled until live retrieval recovers and full gate runs.
- [ ] Phase 5: Verify guardrails, cost, and model-change regression controls.
- [ ] Phase 8: Reconcile delivery evidence and close merged tasks.
- [ ] Test todo: Full 25-question `obs.md` chat pipeline dry run on `wikime.dev` (backend API pass completed 2026-12-20; original-request trace correlation and browser rendering remain open). Dedicated API-only test account, all 25 exact responses, cross-user checks, results, and first failing stages are documented in `docs/history/ai-implementation/v1_053_live_obs_25_dry_run.md`; private source and responses stay gitignored.

### Knowledge-First RAG Recovery & 25-Question Live Evaluation (`V1_053` — added 2026-12-22)

- **Added:** 2026-12-22 09:30:00
- **Scope:** Continues registered, active `V1_053` in `docs/plans/ongoing/plan_v1_053_master_execution.md` (no task replaced; `KNOWLEDGE_ACCURACY_V2_ENABLED=False` globally until release gates pass).
- [x] Recovery Phase 1 — Freeze evidence & contracts: record `obs.md` SHA-256, freeze the 25 new `obs.md` questions + 8 negative controls in gitignored `0600` private files, and capture a fresh pre-fix baseline with per-route counts, spans, citations, latency, and first failing stage.
  - NOTE (2026-12-22): Frozen in gitignored `0600` `obs_knowledge_first_25_frozen.json` & `obs_negative_controls_8_frozen.json`; redacted pre-fix baseline in `docs/history/ai-implementation/v1_053_knowledge_first_25_baseline.md` (`25/25` pre-answer LLM router, `0/25` v1 strict FTS hits, blank list slot dropped).
- [x] Recovery Phase 2 — Preserve & find the right note: audit/remove generation-model calls from ingestion; preserve lossless headings, links, strikethroughs, and empty list slots; index full heading paths in v2 blocks/chunks & rebuild derived index generation with parity checks; add scoped heading/exact/lexical/dense routes, complete-section scans, and calibrated ranking.
  - NOTE (2026-12-22): Implemented in `lossless_parser.py`, `deterministic_ingest.py`, `worker.py` (`KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED=True` + `_publish_deterministic_v2_build`), `evidence.py`, `memories.py`, and `knowledge_first_retriever.py`.
- [x] Recovery Phase 3 — Decide & answer from evidence: replace LLM routing/planning/sufficiency with deterministic knowledge-first path; remove v1 citation fallback; add direct source extraction + buffered claim/span verification; add strict per-message `allow_general_knowledge` fallback (`"Outside your notes"`, `0` citations, never for personal facts/prior turns), `knowledge_status` SSE `done` metadata, and guaranteed non-null `request_id` propagation across web, backend, and AI.
  - NOTE (2026-12-22): Implemented in `knowledge_query_analyzer.py`, `deterministic_evidence.py`, `buffered_grounded_synthesizer.py`, `pipeline.py`, `dispatcher.py`, `main.py`, `wikime-backend/app/chat/{schemas,router}.py`, `ai_client.py`, and `wikime-web` (`dtos.ts`, `useChatStream.ts`, `ChatComposer.tsx`, `ChatWorkspace.tsx`, `ChatMessage.tsx`).
- [ ] Recovery Phase 4 — Verify & release: unit/integration tests across all layers (`wikime-ai`, `wikime-backend`, `wikime-db`, `wikime-web`) and full-pipeline `25/25` + `8/8` dry run passed; remaining: broader `dev_150`/v2 release gates and scoped production canary (`KNOWLEDGE_ACCURACY_V2_ENABLED=False` until gates pass).
- [x] Live Dry Run & 25-Row Report (2026-12-22): Executed full actual pipeline (`wikime-backend` + `wikime-ai` + `wikime-knowledge-worker` + PG 18 + Qdrant + Redis + live Cloudflare Workers AI + live NVIDIA NIM) on fresh isolated test accounts with unchanged private `obs.md`: **`25/25` PASS** (exact line spans, `0` missing facts, `0` false `no_answer`, `0` generic bypasses, `25/25` `request_id` & DB persistence parity, median `1048 ms`), **`8/8` negative controls PASS**, `parity_ok=True` (`v2_blocks=200`, `v2_chunks=57`, `qdrant_points=74`). Redacted report: `docs/history/ai-implementation/v1_053_knowledge_first_25_live_report.md`; exact private output gitignored `0600` at `docs/knowledge_base/obs_knowledge_first_25_live_run.json`.

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_054 - Chat Composer, Sidebar, Model Menu, and Usage Gauge Polish
- **Started:** 2026-12-21 15:40:30
- **Finished:** 2026-12-21 15:55:29
- **Plan:** `docs/plans/completed/plan_v1_054_chat_ui_polish.md`

## Sprint Checklist (`V1_054`)

- [x] Phase 1: Clear an accepted chat query immediately and verify rejected submissions preserve the draft.
- [x] Phase 2: Hide sidebar scrollbar except during scrolling, without arrows, and verify keyboard and pointer scrolling.
- [x] Phase 3: Update model menu names and provider logos to match current capabilities.
- [x] Phase 4: Show actual usage inside the usage gauge; run frontend checks and update UI documentation.
  - NOTE (2026-12-22): Full local verification passed: web unit `250`, Chromium E2E `37`, format check, lint (one existing warning), typecheck, production build; database `166`, backend `250`, AI `646` with `3` expected xfails, plus infrastructure checks. V1_053 retrieval accuracy gates remain open.

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_034 - Spring-Animated PromptInput & Inline GlyphMound Voice-to-Text UI
- **Started:** 2026-12-11 18:47:37
- **Finished:** 2026-12-11 19:05:06

## Sprint Checklist (`V1_034`)

- [x] Phase 0: Register `V1_034` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_034_ui_input_voice.md`
- [x] Phase 1: Parallel subagents for styling/dependencies (`globals.css`, `package.json`, `vitest.setup.ts`), `components/ui/ai-chat-input.tsx`, and `components/ui/glyph-mound-voice-input.tsx`
- [x] Phase 2: Integrate `ChatComposer.tsx` + `/chat` workspace, update `FRONTEND_DESIGN.md`, and align unit & Playwright E2E tests
- [x] Phase 3: Run full verification gates (`format:check`, `lint`, `typecheck`, `test`, `build`, `test:e2e`, root governance checks)
- [x] Phase 4: Run `git-commit` workflow, push to `origin main`, and monitor CI workflows until passing

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_035 - Chat Composer Width, Attachment Tray & FLIP Gallery, Planetary BG, and Thinking-Phase ThoughtChain UI
- **Started:** 2026-12-11 22:07:30
- **Finished:** 2026-12-11 22:28:39

## Sprint Checklist (`V1_035`)

- [x] Phase 0: Register `V1_035` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, create `plan_v1_035_chat_composer_thought_chain.md`, and capture baseline screenshots
- [x] Phase 1: Widen `PromptInput` (`640px -> 960px`) & `GlyphMoundVoiceInput`, remove `ModeSwitcher` & `Hero` Explore buttons (guarding persisted upload mode and preserving `/upload`), and add obsidian `#030308` planetary horizon background (`PlanetaryHorizonBg`)
- [x] Phase 2: Enlarge attachment thumbnails (`96px`), build independent `z-0` sliding-behind `120px` tray with retained closing animation & URL cleanup, full `opening -> open -> closing -> unmounted` FLIP gallery lifecycle, document tile presentation, and unaccepted-attachment preservation
- [x] Phase 3: Build CSS-animated `ThoughtChain` primitives (`Collapsible`, `Badge`, `ShimmerText`), emit optional SSE `stage` (`retrieving`, `generating`) in `wikime-ai`, and connect transient progress to `useChatStream` -> `StreamingMessage`
- [x] Phase 4: Update `FRONTEND_DESIGN.md`, unit tests (`vitest`), Python tests (`pytest`), and Playwright motion/layout tests, inspect desktop/mobile screenshots, and verify all CI gates pass

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_036 - Ghost 404 Page & Reusable ModalCard Standard
- **Started:** 2026-12-11 23:34:42
- **Finished:** 2026-12-11 23:43:15

## Sprint Checklist (`V1_036`)

- [x] Phase 0: Register `V1_036` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, create `plan_v1_036_ghost_404_modal_card.md`, and establish baseline 404 & dialog behavior
- [x] Phase 1: Add local `ghost-404.png`, scoped `Signika`/`DM_Sans` fonts, layered CSS keyframes & reduced-motion support (`globals.css`), `components/ui/ghost-404-page.tsx`, and `app/not-found.tsx`
- [x] Phase 2: Enhance `MotionDialog` with optional `descriptionId` and create `components/ui/modal-card.tsx` (`ModalCard`, `ModalCardFeature`, footer action helpers)
- [x] Phase 3: Update `docs/FRONTEND_DESIGN.md`, write unit + Playwright tests, inspect desktop/mobile screenshots, and verify all checks, commit, push, and CI pass

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_037 - Homepage Redesign (OrbitHero, OrbitalGalleryHero, AnimatedPrice & PricingSection)
- **Started:** 2026-12-12 12:25:32
- **Finished:** 2026-12-12 12:49:45

## Sprint Checklist (`V1_037`)

- [x] Phase 0: Register `V1_037` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_037_homepage_redesign.md`
- [x] Phase 1: Prepare local optimized hero/tile/preview assets (zero base64), typed homepage config (`integer cents`, single currency formatter), and scoped marketing fonts (`Newsreader`/`Inter`) + `#fbfaf7` CSS keyframes/reduced-motion rules
- [x] Phase 2: Implement `OrbitHero`, `OrbitalGalleryHero`, `AnimatedPrice`, `PricingSection`, compact footer, and rewire `LandingPage.tsx` (preserving authenticated/visitor CTAs and dark dashboard isolation)
- [x] Phase 3: Update `docs/FRONTEND_DESIGN.md`, update & expand Vitest + Playwright E2E tests (`375/768/1024/1440`, 200% zoom, short viewport, pricing digits, pause/reduced-motion), and inspect desktop/mobile screenshots
- [x] Phase 4: Run all lint/format/typecheck/unit/build/E2E gates, archive plan & `GIT.md` via `git-commit`, commit, push to `origin main`, and monitor CI workflows until passing

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_038 - Authentication Redesign (Canvas 2D Dot Field, Compact Card Shell & Preserved Login/Signup/OTP/OAuth Flows)
- **Started:** 2026-12-12 13:34:00
- **Finished:** 2026-12-12 13:47:00

## Sprint Checklist (`V1_038`)

- [x] Phase 0: Register `V1_038` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_038_auth_redesign.md`
- [x] Phase 1: Implement scoped Inter typography, `.wm-auth*` CSS keyframes/fallback/reduced-motion (`app/globals.css`), Canvas 2D `AuthDotBackground`, compact `#121212` `AuthCard` shell, and persistent `(auth)/layout.tsx`
- [x] Phase 2: Restyle `LoginForm`, `SignupFlow`, `OtpVerificationForm`, `SocialAuthButtons` (below form with conditional divider), and `auth/callback/page.tsx` while preserving all contracts, validation, focus management, capability gating, and transitions
- [x] Phase 3: Update `docs/FRONTEND_DESIGN.md`, expand Vitest & Playwright E2E tests (`375x560` short viewport, `390x844`, `1280x800`, canvas fallback, reduced motion, persistent shell navigation), inspect visual screenshots, pass all checks, commit, push to `origin main`, and verify CI passes

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_039 - Chat & Homepage UI Polish, 60fps Transitions, Motion Principles & Frontend Docs
- **Started:** 2026-12-12 08:45:18
- **Finished:** 2026-12-12 09:10:28

## Sprint Checklist (`V1_039`)

- [x] Phase 0: Register `V1_039` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_039_ui_polish_motion_principles.md`
- [x] Phase 1: Chat UI updates via subagent (`PromptInput` collapsed height, `PlanetaryHorizonBg` pre-prompt orbital drift pausing after first prompt, multi-file drag-drop stacking; `ThoughtChain` untouched)
- [x] Phase 2: Homepage UI updates via subagent (60fps smooth anchor scrolling, slower `AnimatedPrice` digits, remove top hero buttons / all pause motion buttons / bottom pricing CTA, header `Try WikiMe` only)
- [x] Phase 3: 60fps page transitions (`app/template.tsx` + CSS) & applied motion principles via subagent (continuous `IngestReviewCard` progress track, live password requirements in `SignupFlow`, elastic overscroll, `CompletionBurst`, natural empty-state transitions)
- [x] Phase 4: Document all 11 motion/interaction principles & `V1_039` changes in `services/wikime-web/docs/FRONTEND_DESIGN.md`, update Vitest & Playwright tests, run all gates, create feature-grouped commits, push to `origin main`, and verify CI passes

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_040 - Alert Stacks, `/settings`, `/profile` AI Token Heatmap, Post-Signup Privacy ModalCard, Dark 3D Footer & Non-Sticky HomeNav
- **Started:** 2026-12-13 15:18:36
- **Finished:** 2026-12-13 15:45:40

## Sprint Checklist (`V1_040`)

- [x] Phase 0: Register `V1_040` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, create `plan_v1_040_ui_settings_profile_footer.md`, install `motion`, self-host local `Outfit` `.woff2`, and register semantic CSS tokens
- [x] Phase 1: DB migration `0005_user_preferences_and_token_usage.sql`, `TokenUsageRepository`, `wikime-ai` token usage accounting + fallback, and `wikime-backend` `/api/v1/usage/tokens` & `/api/v1/auth/preferences`
- [x] Phase 2: Canonical `AlertStack` (`border` matching variant sign color) + `AppShell` toaster styling, and post-signup `PrivacyConsentModal` (`ModalCard` + `"We value your privacy"` + testing-data checkbox)
- [x] Phase 3: Green `ActivityHeatmap` (`motion/react` + CSS module) & `/profile` token usage page, dedicated `/settings` page, and `Sidebar`/`UserAvatar` navigation updates
- [x] Phase 4: Non-sticky `HomeNav` header (`relative z-40`) & Minimalist Dark Editorial `#000000` `HomeFooter` with cropped 3D satin-blue `wikime` wordmark
- [x] Phase 5: Update `FRONTEND_DESIGN.md`, pass all unit/Python/build/E2E/visual screenshot checks, create feature-grouped commits, push to `origin main`, and watch CI until passing

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_042 - Dashboard GPU Fix, Sidebar/Profile Submenu UX, Settings AnimatedSidebar & Sub-Routes, Personalized Hero, Typography/Icon Alignment & Redis + Browser Caching
- **Started:** 2026-12-13 17:42:13
- **Finished:** 2026-12-13 21:05:30

## Sprint Checklist (`V1_042`)

- [x] Phase 0: Register `V1_042` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_042_dashboard_ux_cache.md`
- [x] Phase 1: Backend single-query auth, `app/cache.py` Redis read-through/invalidation cache, `ETag`/`Cache-Control`, and disposable server-only `wikime-redis` deployment (`deploy.sh` + Ansible Quadlet)
- [x] Phase 2: Eliminate idle `/chat` GPU load (`PlanetaryHorizonBg` static CSS radial gradients), add ~100-template personalized live typewriter `Hero`, align dashboard typography to `AlertStack` (`IBM Plex Sans`), and thicken UI icons (`strokeWidth={2}`)
- [x] Phase 3: Build shadcn `Avatar` & `DropdownMenu` (`DropdownMenu01`), update `UserAvatar` & menus, remove `Sidebar` Settings button, enable click-anywhere-on-rail `Sidebar` expansion, and use `<Link prefetch>`
- [x] Phase 4: Build BeUI `AnimatedSidebar` for Settings (`Profile`, `Accounts`, `Privacy`, `Manage subscriptions`, `Export / import data`), create `/settings/{profile,account,privacy,subscription,data}` routes, clean `/profile` & `/settings`, and add browser `sessionStorage` + TanStack Query caching
- [x] Phase 5: Update `FRONTEND_DESIGN.md`, pass all frontend/backend/infra/E2E/visual checks, commit in feature-grouped commits, push to `origin/main`, and watch GitHub Actions until passing

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_043 - OLED Black Theme, 5h & Weekly Token RateLimitMeters & Gauges, Non-Collapsible Settings Search Sidebar, Smooth Chat Sidebar Motion & Curvy AlertStack
- **Started:** 2026-12-13 21:55:44
- **Finished:** 2026-12-13 22:16:04

## Sprint Checklist (`V1_043`)

- [x] Phase 0: Register `V1_043` in `docs/PROGRESS.md`, add alongside `V1_033` in `SPRINT.md`, and create `plan_v1_043_oled_limits_sidebar_polish.md`
- [x] Phase 1 (Database & Backend Rolling Quota Windows): Add migration `0006_token_usage_windows.sql` (`ai_token_usage_events`), extend `TokenUsageRepository` & `GET /api/v1/usage/tokens` with Redis-cached 5h (`50,000`) & 7-day weekly (`500,000`) windows, and verify Python tests
- [x] Phase 2 (OLED Theme, `RateLimitMeter`, `Gauge`, Curvy `AlertStack` & Thinner `MicIcon`): Shift dashboard/sidebar/settings/profile/submenu tokens to `#000000` OLED black, build `RateLimitMeter` & `Gauge`, update `AlertCard`/`Toaster` to `rounded-2xl`, and slim `MicIcon`
- [x] Phase 3 (`ProfileView`, `UserAvatar`, `SettingsSidebarShell` & Chat `Sidebar`): Remove `"Open settings"` + add 5h/weekly `RateLimitMeter`s; replace `"My Invoice"` with display-only Weekly Limit pill+`Gauge`; make Settings sidebar non-collapsible with top curvy `"Back to app"` & search bar and no `"Back to chat"`; add Chat `Sidebar` footer `Gauge` submenu, bigger/thicker/curvier icons, remove `"Expand sidebar"`, and smooth 60fps expand/collapse
- [x] Phase 4 (Docs, Tests, Screenshots, Feature Commits, Push & CI): Update `FRONTEND_DESIGN.md`, update Vitest & Playwright E2E tests, pass all quality gates & screenshots, archive `plan_*.md`/`GIT.md`, commit & push to `origin/main`, and watch GitHub Actions until passing

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_045 - Qdrant Cloud Vector Store & OCI Vault Mapping (`alpha-home-01-wikime-qdrant-01`)
- **Started:** 2026-12-15 10:21:00
- **Completed:** 2026-12-15 10:49:00

## Sprint Checklist (`V1_045`)

- [x] Phase 1: Register `QDRANT_API_KEY` (`alpha-home-01-wikime-qdrant-01`) in `oci-secrets.json` & support `QDRANT_PROVIDER=cloud` in validators/fetchers
- [x] Phase 2: Update Ansible (`main.yml`, `prod.env.j2`, `bootstrap.yml`) and `deploy.sh` for cloud mode
- [x] Phase 3: Verify `QdrantVectorStore` / `wikime-backend` / `wikime-db-migrate` cloud compatibility & automated tests
- [x] Phase 4: Reconcile docs and run full verification gates

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_047 - Enable Live AI, Uploads & Hybrid RAG Retrieval (v1 Production Rollout)
- **Started:** 2026-12-15 17:13:00
- **Finished:** 2026-12-15 18:11:00

## Sprint Checklist (`V1_047`)

- [x] Phase 1: Wire `NVIDIA_API_KEY` & `AI_INTERNAL_TOKEN` in `oci-secrets.json`, reconcile Nemotron 3.5 models & enable `wikime_ai_enabled` / `wikime_knowledge_rag_enabled` in `main.yml` (keeping `KNOWLEDGE_ACCURACY_V2_ENABLED=False`), and sync docs
- [x] Phase 2: Run all local infra validators, unit/integration suites (`db`, `backend`, `ai`, `web`), and live NVIDIA NIM readiness (`check_nvidia_readiness.py --require-key` `all_ok: true` on `alpha-home-01`)
- [x] Phase 3: Create feature-grouped commits (`GENAI=YES`), push to `origin/main`, and monitor `.github/workflows/ci-deploy.yml` until passing
- [x] Phase 4: Sync `alpha-home-01` (`prod.env`, `oci-secrets.json`, `Caddyfile`, `wikime-redis`, `/opt/wikime/bin/*` + `--check-only` + `pull-deploy.sh` rollout) and verify live `/readyz`, upload -> confirm (`INDEXED`), and `/chat` RAG streaming retrieval + negative grounding

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_048 - Full Cross-Browser Voice-to-Text Pipeline (Browser Audio Capture + Backend/NVIDIA NIM ASR)
- **Started:** 2026-12-15 17:27:00
- **Finished:** 2026-12-15 18:11:00

## Sprint Checklist (`V1_048`)

- [x] Phase 1: `wikime-ai` NVIDIA NIM ASR adapter (`POST /internal/v1/audio/transcribe`, `ASR_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `NVIDIA_ASR_URL=https://integrate.api.nvidia.com/v1/chat/completions`) & infra Ansible/env wiring (incl. Caddy `microphone=(self)`)
- [x] Phase 2: `wikime-backend` `POST /api/v1/audio/transcribe` authenticated proxy with magic-byte/size validation & `AiServiceClient.transcribe_audio`
- [x] Phase 3: `wikime-web` cross-browser `MediaRecorder` + 16 kHz mono WAV encoder, honest error states (no fake `liveMode` demo fallback), and `POST /api/v1/audio/transcribe` wiring in `GlyphMoundVoiceInput` / `ChatComposer`
- [x] Phase 4: Full `ai`, `backend`, `web`, and `infra` test verification, feature-grouped commits (`GENAI=YES`), push to `origin/main`, CI watch, and live `/api/v1/audio/transcribe` verification on `alpha-home-01`

---

## V1_049 — Intent-Aware Chat, Unified Upload UX & Functional Model Routing

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_049 - Intent-Aware Chat, Unified Upload UX & Functional Model Routing
- **Started:** 2026-12-15 21:06:32
- **Finished:** 2026-12-15 17:03:01
- **Plan:** `docs/plans/completed/plan_v1_049_intent_chat_upload_model_routing.md`
- **Assignment:** Added alongside existing unfinished tasks with user approval; no task replaced.

#### Sprint Checklist (`V1_049`)

- [x] Phase 0: Register task, inspect affected flows, complete detailed plan, verify docs, and print plan in terminal.
- [x] Phase 1: Lock contracts and reproduce intent, URL, upload, modal, and model-selection defects.
- [x] Phase 2: Add intent-first orchestration and separate conversational/general-answer paths from grounded recall.
- [x] Phase 3: Add early conversation identity events, alphanumeric URLs, hydration, and first-request idempotency.
- [x] Phase 4: Wire NVIDIA model profiles and real effort settings end to end.
- [x] Phase 5: Unify upload layout, ThoughtChain presentation, review interactions, and user-facing stages.
- [x] Phase 6: Extend file formats and lossless code extraction throughout the ingestion pipeline.
- [x] Phase 7: Measure and reduce save latency while preserving durable asynchronous publication.
- [x] Phase 8: Widen and shorten the signup privacy modal with accessible responsive layout.
- [x] Phase 9: Run acceptance gates, update contracts/docs, and prepare release verification.

---

## V1_050 — Refresh NVIDIA Model Portfolio and Production Routing

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_050 - Refresh NVIDIA Model Portfolio and Production Routing
- **Started:** 2026-12-15 19:02:24
- **Finished:** 2026-12-15 19:08:59

### Sprint Checklist (`V1_050`)

- [x] Verify hosted model support and select four role-specific models.
- [x] Update code, deployment settings, and user-facing model metadata.
- [x] Extend readiness checks and run tests against the selected models.
- [x] Complete git-commit workflow and push to origin/main.

## V1_052 — Plan Archive Organization & Planning Rules

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_052 - Plan Archive Organization & Planning Rules
- **Started:** 2026-12-19 19:59:39
- **Finished:** 2026-12-19 20:03:30
- **Plan:** `docs/plans/completed/plan_v1_052_plan_archive_organization.md`
- **Assignment:** Continues the previously authorized archive work alongside active V1_033 and V1_044; the latest V1_049 and V1_050 implementations remain intact.

### Sprint Checklist (`V1_052`)

- [x] Phase 0: Register the archive work under the unique V1_052 ID and retain the latest remote implementation.
- [x] Phase 1: Inventory and classify Markdown plans against current task status.
- [x] Phase 2: Move plans into the canonical status directories and repair links.
- [x] Phase 3: Update governance and current AI documentation.
- [x] Phase 4: Verify, commit, push, and archive the plan.
