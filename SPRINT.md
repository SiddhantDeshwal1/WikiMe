# Current Sprint

## V1_056 — Modal `wikime-inference` (`Qwen3-Embedding-8B` + `Qwen3-Reranker-4B`) & Full Local DB Migration

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_056 - Modal `wikime-inference` (`Qwen3-Embedding-8B` + `Qwen3-Reranker-4B`) & Full Local DB Migration
- **Started:** 2027-01-01 09:28:00
- **Plan:** `docs/plans/ongoing/plan_v1_056_modal_qwen3_and_local_dbs.md`
- **Assignment:** Added alongside `V1_053` and `V1_055` at the user's explicit request.

### Sprint Checklist (`V1_056`)

- [x] Phase 0: Register `V1_056` in `docs/PROGRESS.md`, add to `SPRINT.md`, and save plan to `docs/plans/ongoing/`.
- [x] Phase 1: Build `infra/wikime-inference/` Modal app & contract tests, download pinned models into Volume v2, deploy `wikime-inference` live (`gpu=["A10G", "L4"]`), and verify `/healthz` + `401` auth.
- NOTE (2027-01-01): Live deployed URLs: Embed `https://siddhantdeshwalwork--wikime-inference-embedworker-serve.us-east.modal.run` (`Qwen/Qwen3-Embedding-8B` @ `1d8ad4ca9b3dd8059ad90a75d4983776a23d44af`, cold `/healthz` `25.5s`, `14.4 GiB` VRAM, unauth `401` `0.62s`); Rerank `https://siddhantdeshwalwork--wikime-inference-rerankworker-serve.us-east.modal.run` (`Qwen/Qwen3-Reranker-4B` @ `22e683669bc0f0bd69640a1354a6d0aebcfeede5`, `/healthz` `0.80s`, `7.7 GiB` VRAM, `yes=9693`/`no=2152`, unauth `401` `0.68s`). L4 & T4 timed out in scheduling so `modal_app.py` uses `gpu=["A10G", "L4"]`. Python 3.11.15 `./.venv` verified `101/101` (`test_api_contracts.py`, `test_modal_qwen3_adapters.py`, `test_calibrate_qwen3_rerank.py`, `test_v2_config.py`, `test_v2_reranker.py`) and authenticated `test_smoke_modal.py` (`CHECK_POST_IDLE=1`) **ALL PASSED** (`cosine=1.000000`, `top_raw_delta=0.000000`, `413`/`422` oversized). Live `calibrate_qwen3_rerank.py` on `obs.md` (20 natural queries x 50 candidates, 29 relevant): `mrr=0.9267`, `recall_at_5=0.9650`, `recall_at_10=1.0000`; true negative misses (`NCV2_01`/`02`/`08`) all `max_prob <= 0.0005` (`raw <= -7.56`); `prob=0.10` gives recall `0.8966` / FPR `4.9%` (`0.05` -> `0.9310` / `7.5%`; max-F1 `0.80` -> `0.5862` / `1.3%`).
- [ ] Phase 2: Add `modal-qwen3` adapters, async `POST /warm`, versioned scoring config, and `150s`/`150s`/`180s`/`210s`/`200s` timeout chain in `wikime-ai`, `wikime-backend`, and Caddy.
- [x] Phase 3: Prepare local PG 18 & Qdrant Quadlets, `fetch-oci-secrets.py`, `deploy.sh`, `prod.env.j2`, CI tests, and verify infra/unit suites.
- NOTE (2027-01-01): Code complete for Phases 1–3 (`infra/wikime-inference/`, `modal-qwen3` adapters + `prewarm()` + `CompositeModelProvider.aclose()`, `150s`/`150s`/`180s`/`210s`/`200s` timeouts, PG 18 `/var/lib/postgresql` mount guard, `deploy.sh` dynamic `POSTGRES_USER`, CI contract step). Infra tests all passed (`validate-oci-secrets-map`, `12/12` naming, `23/23` fetch, `9/9` pull_deploy, `12/12` deploy_oci_vault, `shellcheck`, `ansible-playbook --syntax-check`, `caddy validate`). Remaining unrun checks/actions: full Python 3.11+ `pytest` (`wikime-ai`, `wikime-backend`, and 11 FastAPI/Pydantic Modal tests skipped on host Python 3.9), operator-laptop Modal deploy + `test_smoke_modal.py`, Phase 4 host PG 18 rehearsal/backfill/threshold calibration, and Phase 5 cutover (`main.yml` + `oci-secrets.json` + live `alpha-home-01` untouched).
- [ ] Phase 4: Rehearse Neon PG 18.7 -> local PG 18 migration, re-embed `wikime_memories_qwen3_8b_1024`, recalibrate `RERANK_RELEVANCE_THRESHOLD` (pending operator `wikime-deploy`/sudo execution).
- NOTE (2027-01-01): Repo prep for Phases 4–5 is complete (`infra/scripts/cutover-local-pg18.sh` + `test_cutover_local_pg18.sh` `8/8` & `shellcheck` clean, `services/wikime-ai/scripts/calibrate_qwen3_rerank.py` + `test_calibrate_qwen3_rerank.py` `9/9` on Py3.9 & Py3.11, `docs/database/v1-056-local-cutover-runbook.md`, plus `docs/database/README.md`, `docs/authentication/vault.md`, `infra/README.md`, `infra/wikime-inference/README.md` synced). Live host execution requires `wikime-deploy`/`sudo` & plaintext Vault keys (unaccessible to `opc`).
- [ ] Phase 5: Cut over `main.yml` + `oci-secrets.json`, disable `wikime-neon-backup.timer`, verify deploy independence & restart resilience, sync docs.

---

## V1_055 — Four-Service Low Level Design Refactor

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_055 - Four-Service Low Level Design Refactor
- **Started:** 2026-12-27 16:42:07
- **Plan:** `docs/plans/ongoing/plan_v1_055_four_service_lld_refactor.md`
- **Assignment:** Added alongside V1_053 at the user's request; V1_053 remains active.

### Sprint Checklist (`V1_055`)

- [x] Phase 0: Freeze baseline behavior, contracts, and test results.
- NOTE (2026-12-27): Baseline green at `9f15450`: DB `180/180`, Backend `265/265`, AI `794 passed / 2 skipped / 2 xfailed` (PG16 `55432` + Qdrant `v1.21.0` `56333`), Web format/typecheck/lint/build/Vitest `280/280`/E2E `56/56`, OpenAPI + DB export snapshots captured. Live-provider `NVIDIA_API_KEY` quality gates remain unrun and gated by V1_053.
- [x] Phase 1: Refactor the shared database evidence repository behind its stable facade.
- NOTE (2026-12-27): `evidence.py` split 7,119L -> 323L facade + `_evidence/` (8 collaborators + `errors.py` + `sql.py`) + `_base.in_tx`. AST/export parity verified; `ruff` clean; DB suite `185/185`, direct AI consumer tests `51/51`. Full backend/AI suites run in Phases 2–3.
- [x] Phase 2: Separate backend ingestion and chat use cases behind existing routes.
- NOTE (2026-12-27): `knowledge/service.py` 5,056L -> 261L facade + 8 modules; `chat/router.py` 2,329L -> 614L + 6 modules. OpenAPI 46/46 byte-identical; `ruff F821–F823` clean; backend suite `276/276` (incl. 11 characterization tests & 3 pinned baseline quirks).
- [x] Phase 3: Separate AI worker handlers and runtime composition.
- NOTE (2026-12-27): `worker.py` 4,658L -> 1,097L + `worker_runtime/` + 7 handlers; `main.py` 1,796L -> 884L + `composition/{assistant,runtime}.py`. OpenAPI `8/8` byte-identical; `ruff F821–F823` clean; affected rerun `44/44` (combined `801 passed, 2 skipped, 2 xfailed`); 12-fixture PG16/Qdrant eval `12/12` (`25/25` builds, `100%` parity/span). Live NVIDIA gates unrun (V1_053).
- [x] Phase 4: Separate web chat, ingestion review, and API client responsibilities.
- NOTE (2026-12-27): `apiClient.ts` 1,351L -> 66L barrel + `lib/api/*`; `useChatStream.ts` 1,197L -> 942L (+ `sseParser`, `chatStreamStages`, `useTokenBatchBuffer`); `IngestReviewCard.tsx` 1,770L -> 1,567L (+ `reviewHelpers`, `PartialExtractionBanner`). `CANVAS_WARNINGS=0`; format/typecheck/lint/build/Vitest `288/288`/E2E `56/56` green.
- [ ] Phase 5: Run cross-service parity and release gates; synchronize documentation.
- NOTE (2026-12-27): All local Phase 5 contract parity checks (`DB` 46 exports, `Backend` 46 OpenAPI paths, `AI` 8 OpenAPI paths, `Web` 94 DTOs, `0` migrations, governance/font checks) and all 4 service `ARCHITECTURE.md` updates passed. Disposable PG16/Qdrant containers removed. Unrun/gated: live `NVIDIA_API_KEY` quality gates, Qdrant `v1.12.6` CI parity, commit/push, and authorized production release (gated on `V1_053`).

---

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_053 - Knowledge-First Assistant & Three-Layer Ingestion Rebuilds
- **Started:** 2026-12-24 15:15:00
- **Branch:** `main` (merged from `feat/v1-053-knowledge-first-rebuild`)
- **Active Plans:**
  - `docs/plans/ongoing/plan_v1_053_knowledge_first_assistant_rebuild.md`
  - `docs/plans/ongoing/plan_v1_053_ingestion_rebuild.md`
  - `docs/plans/ongoing/plan_v1_053_repair_and_release.md`
- **Cutover Runbook:** `docs/deployment/v1-053-cutover-and-rollback.md` (production rollout NOT executed; gated on approval).
- **Local Full-Suite Verification (2026-12-24):** DB `172/172`, Backend `263/263`, AI `750/750` (`2` expected xfails), Web Vitest `278/278` (`35/35` files), Playwright Chromium `16/16`, `pnpm build` (`18/18` routes), Infra/Governance `42/42`.
- **Archived:** `docs/plans/completed/plan_v1_053_master_execution.md` (superseded; unclosed live `V1_046` observation notes preserved inside it).
- **PG16 + Qdrant `1.21.0` full-suite verification (2026-12-25):** DB `180/180`, Backend `264/264`, AI `788 passed, 2 xfailed` (`0` failed), `run_ingestion_eval.py --with-postgres --with-qdrant` `12/12` fixtures (`25/25` builds, `100.0%` parity & span accuracy, `0` invented dates), `test_v1_053_generation_routing.py` `6/6`, `test_v1_053_backend_worker_handoff.py` `2/2`, Web Vitest `280/280`, Chromium E2E `19/19`, `pnpm build` `18/18`. Fixed 3 real generation-routing bugs caught by Phase 2 tests (primary build target collection, primary manifest recording, and supersession of prior `item_version_id` rows on edit). Synthetic containers removed. Live-provider `dev_150`, authenticated `obs.md` `20+25+8`, legacy-item inventory/reconstruction, and authorized canary remain open.
- **Stage 1 checkpoint (2026-12-26):** Full isolated AI suite `796 passed, 2 xfailed`; corrected live benchmark runner passed an 8/8 dev smoke. Full corrected `dev_150` remains blocked by recurrent NVIDIA HTTP 429, including after cooldown and 5-second call pacing. The original 150-question diagnostic score is invalid because the runner omitted production's answerability assessor. See `docs/history/ai-implementation/v1_053_stage1_provider_diagnostic_2026-12-26.md`. No heldout, `obs.md` live upload, or production cutover was run.

## Sprint Checklist (`V1_053` — Active Rebuild Plans)

### Audit Repair and Release (`plan_v1_053_repair_and_release.md`)
- [x] Phase 0: Read-only baseline, frozen expectations, and reproducible defects (Vault 11/11, Neon/Qdrant counts, backup healthy, private 20+25+8 fixtures, ten source-level defect reproductions).
- [ ] Phase 1: Ingestion and publication repairs (1.1–1.3 & 1.5 verified on PG16 + Qdrant `1.21.0`; 1.4 overlap verified, live-provider `obs.md` summary lift measurement remains open).
- [ ] Phase 2: Reversible index generation and backfill (2.1, 2.3, 2.4 verified on PG16 + Qdrant `1.21.0` incl. pre-`0014` upgrade, dual-index soak new/edit + supersession, CAS switch/rollback, cross-user isolation; 2.2 live-embedder production backfill & legacy-item inventory remain open).
- [ ] Phase 3: Retrieval, grounding, and model-routing repairs (local PG16 + Qdrant `1.21.0` suites passed; live-provider accuracy check remains open in Phase 5).
- [x] Phase 4: Chat lifecycle verification (`router.replace` in `useIngest.ts` & `ChatMessage.tsx`, Vitest `280/280`, lint, typecheck, build `18/18`, Chromium E2E `19/19`).
- [ ] Phase 5: Live quality evaluation and full local gates (all local DB/Backend/AI/Web/12-fixture gates green; live-provider `dev_150`, authenticated `obs.md` `20+25+8`, and human span review remain open).
- [ ] Phase 6: Authorized canary, rollback drill, rollout, and closeout.

### Assistant Rebuild (`plan_v1_053_knowledge_first_assistant_rebuild.md`)
- [x] Phase 0.1, 0.3, 0.4: Activate plan in `ongoing/`, archive master plan, cut `feat/v1-053-knowledge-first-rebuild`, freeze private `0600` `obs_natural_20_frozen.json` & `obs_negative_controls_v2_frozen.json`.
- [x] Phase 1.2 (live wired): Canonical `events.py`, `safety.py`, `assistant_pipeline.py`, `build_assistant_pipeline(...)` in `main.py` (`contextvars`-isolated tenant scoping, fail-loud `503`), full PG16 + Qdrant E2E (`test_v1_053_full_pipeline_e2e.py` + `assistant_pipeline` + `fail_loud`: **33/33** passed). *(Legacy module deletion deferred until remaining 28 AI test suites migrate.)*
- [x] Phase 2.1–2.5: Migration `0012` (`schema.sql` synced; DB `172/172`), `KnowledgeSectionsRepository`, Qdrant payload indexes + `verify_build_vector_parity`, `section_chunker.py`, `index_publisher.py`, `source_retriever.py` (w/ Layer-2 `knowledge_units`, `is_partial_source`, `rerank_relevance_threshold`), backend active-section heading search fallback, resumable `backfill_ingestion_generation.py` CLI (`6/6`).
- [x] Phase 3.1–3.4: `question_planner.py`, `ConditionalQueryPlanner` (hints-only), `evidence_assembler.py` (max 1 corrective round), `run_ablation_eval.py` (`off` `0.5833` -> `conditional` `1.0`, `+0.4167` lift, `0` false fallbacks). *(Live `dev_150` LLM benchmark pending live keys.)*
- [x] Phase 4.1–4.4: `grounded_answerer.py`, 4-layer `verification_gate.py`, automatic labeled general fallback & personal-miss refusal, backend SSE/hydration/citation guards (**11/11** backend passed).
- [x] Phase 5.1–5.4: Keyed pending-turn state machine, all 6 disappearing-message fixes + `setConversationId` `chatId` fix + `/login` `auth-expired-banner`/draft view, Retry, draft restoration, fallback badge/citation suppression (`e2e/chat-message-lifecycle.spec.ts`: **10/10** in real Chromium!).
- [ ] Phase 6: Live-provider `dev_150` & `obs.md` `20+25+controls+browser` runs (`run_obs_rebuild_eval.py --offline-deterministic`: `55` sections, `57` chunks, `352` units, `4/4` honesty, `15/20` offline hits, `5/8` offline controls), legacy cleanup, authorized `alpha-home-01` canary, redacted report.

### Ingestion Rebuild (`plan_v1_053_ingestion_rebuild.md`)
- [x] Phase 0.1–0.4: Activate plan in `ongoing/`, freeze 12 synthetic fixtures, `benchmark_docling_arm64.py` + `x86_64` status note, private QA freeze.
- [x] Phase 1.1–1.3: Migration `0013` (`schema.sql` synced), `ingest.py` batch separation + expired-draft `storage_keys` + job cancellation + `retry_draft` expiry reset, `jobs.py` v2 idempotency, `sections_and_units.py` (incl. paginated `list_units_for_draft`), 4-count parity (**172/172** DB tests).
- [x] Phase 2.1–2.3: Hardened `storage.py`, bounded `request.form()`, `Deprecation: true` on `/assertions`, `/units` endpoints + `PATCH` tags, idempotency non-wedging fixes, `submit_ingest_batch(...)`, full `KnowledgeUnitsRepository` delegation (**11/11** backend tests, zero inline SQL fallback).
- [x] Phase 3.1–3.5: Completeness `protocols.py`, partial-page `pdf.py`, lossless Markdown `docx.py` (XXE/UTF-16LE/chunk-boundary/traversal/entry-cap), lazy `docling_pdf.py` (`DOCLING_ENABLED=False`), lossless parser verification (**83/83** extraction tests).
- [x] Phase 4.1–4.5: `section_builder.py`, `source_stage1_indexer.py`, `bounded_enricher.py`, `span_and_policy_validator.py` (hardened `_INJECTION_MUTATION_RE`), `overlap_detector.py`, `retrieval_aids.py`, worker `INGEST_SOURCE_INDEX`/`ENRICH_SOURCE_UNITS`/`BACKFILL_GENERATION` + first-line `source_header_text` + expired-draft `storage_keys` leak fix (`test_v1_053_worker_three_layer.py`: `6/6`, `test_worker.py`: `6/6`).
- [x] Phase 5.1–5.5: `validateIngestFilesPartial` wired in all 3 upload entry points, 5-state/batch/unit DTOs, concurrent polling + `source_searchable` cache invalidation, active-chat bare `/upload`, 5-state `IngestReviewCard` + partial banner + personal-fact triage + editable tags, `ConflictResolutionDrawer` `target_scope`, `LibraryDrawer` `submitMemoryCorrection` (`e2e/ingestion-rebuild.spec.ts`: **6/6** in real Chromium!).
- [ ] Phase 6: Live-provider `obs.md` QA & authorized `alpha-home-01` backfill/canary (`6.1` 12-fixture eval **12/12** passing in-memory & PG16+Qdrant; `6.2` synthetic ablation `0.7143 -> 1.0`, `+0.2857` lift; `6.3` backfill CLI **6/6** passing; architecture/service docs synced).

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
