# V1_053 Phase 1 — Baseline Report & End-to-End Stage Traces

**Date:** 2026-12-20. **Status:** Phase 1 complete (local full-stack + live NVIDIA NIM probes + offline V2 dev trace). Live `wikime.dev` 25-question `obs.md` dry run is explicitly deferred to `## Test todo` at the end of [`plan_v1_053_master_execution.md`](../../plans/ongoing/plan_v1_053_master_execution.md).

All outputs in this report and linked JSON artifacts are redacted (zero credentials, cookies, tokens, API keys, or private user note prose). Held-out `v2_benchmark/heldout_150.json` labels were **not** inspected or tuned against.

---

## 1. Evidence artifacts

| Artifact | Scope | Execution mode |
| --- | --- | --- |
| [`v1_053_intent_baseline.json`](v1_053_intent_baseline.json) | 30-case `agent_quality_dev.json` (`29` text, `1` attachment) | Deterministic + live NVIDIA classifier |
| [`v1_053_e2e_trace.json`](v1_053_e2e_trace.json) | 8 authenticated backend → AI → SSE cases + PG18/Qdrant/NVIDIA probes + Playwright Chromium traces (`AQ001`, `AQ017`, `AQ013`) | Real ephemeral PG18, Qdrant, `wikime-ai`, `wikime-backend`, Next.js dev, Chromium (`v2=false`) |
| [`v1_053_obs_25_eval.md`](v1_053_obs_25_eval.md) | 25 indirect `obs.md` questions, full file in prompt | Direct live NVIDIA answer model |
| [`v1_053_obs_pipeline_25_eval.md`](v1_053_obs_pipeline_25_eval.md) | Same 25 `obs.md` questions through `ChatDispatcher` + v1 `RagPipeline` | Real isolated PG18 + Qdrant + live NVIDIA |
| [`v1_053_v2_dev_stage_trace.json`](v1_053_v2_dev_stage_trace.json) | V2 `dev_150.json` full pipeline stages (`planner` → `verifier` → SSE) | Offline deterministic harness (`dev` only) |
| [`v2_release_readiness_report.md`](v2_release_readiness_report.md) | Frozen V1_044 `heldout_150` gate report (pre-A1/A2 baseline) | Offline deterministic harness (held-out, once-only) |

---

## 2. Model, prompt, and index versions measured

| Component | Version / ID | Live status (2026-12-20) |
| --- | --- | --- |
| Intent / everyday model | `nvidia/nemotron-3.5-lightning-30b-a3b` | **HTTP 200** (`465 ms` probe) |
| Answer / reasoning model | `nvidia/nemotron-3.5-super-vl-120b-a12b` | **HTTP 200** (`350 ms` probe) |
| Embedding model | `nvidia/nemotron-3.5-embed-1b` (`2048`-dim) | **HTTP 400** (`DEGRADED function cannot be invoked`, function `df5396b2-ecdb-45f0-9a79-d1cc9a18d769`, `193–349 ms`) |
| Rerank model | `nvidia/nemotron-3.5-rerank-1b` | **`ReadTimeout`** (`12.1 s`, `20.4 s`, prior `10 s` & `120 s`; HEAD responds) |
| Vector collection | `wikime_memories_v1_2048` (`2048`-dim) | Healthy locally (`59` pts in `obs.md` replay, `1` synthetic pt in E2E trace) |
| Intent prompt SHA-256 | `fee63d5d3212542ffc1f7b2ef2d58eb7be0bd942d2b7eca530405541e94960c0` | Active in `dispatcher.py` |
| Dev fixture SHA-256 | `0aa75037d85e2c36bdb415d850bc9e2415e45ce7d9aabdd04f63d860030dece3` | `agent_quality_dev.json` v1.0 |
| V2 frozen bundle SHA-256 | `32bc21014f27e0765a13f320172f5a12d608ec4f70b3df5b90b8884993612e4e` | `KNOWLEDGE_ACCURACY_V2_ENABLED=False` |

---

## 3. End-to-end trace summary (Browser → Backend → Dispatcher → Pipeline → SSE)

### 3.1 Playwright Chromium browser traces (`console_error_count: 0`)

- **Login & first-run modal:** `POST /api/v1/auth/login` landed on `/chat` (`1,016 ms`); newly seeded account presented `PrivacyConsentModal` (`We value your privacy`), dismissed via `Continue`.
- **`AQ001` (`Hi`):** HTTP `200`, SSE `conversation → intent → token → done`, canonical `/chat/<32-hex>` URL published, `thought_chain_visible_count: 0`, reply visible, reload preserved both URL and reply.
- **`AQ017` (`What about that one?`):** HTTP `200` (`2,303 ms`), SSE `conversation → intent → token×8 → done`, routed to `conversation` (`show_progress: false`) instead of `clarification`; canonical URL published.
- **`AQ013` (`Please save this attached PDF` + valid 1-page PDF):** Attaching the file auto-mounted the unified upload composer (`prompt_inputs_after_attach: 1`, exact label `Prompt`), submitted **only** `POST /api/v1/ingest` → `202 QUEUED` (`chat_endpoint_called: false`), published `/chat/<32-hex>`, and rendered review/status UI cleanly (`console_error_count: 0`).

### 3.2 Authenticated backend → AI → SSE traces (`v1_053_e2e_trace.json`)

| Case | Expected intent | Observed intent | HTTP / finish | Latency | Reload persisted | Finding |
| --- | --- | --- | --- | ---: | :---: | --- |
| `AQ001` | `greeting` | `greeting` (det.) | `200 / stop` | `321 ms` | Yes | Zero retrieval, **but backend sets `effective_model` to `nemotron-3.5-lightning-30b-a3b` even though AI sent `None`** (`router.py:568-569`). |
| `AQ003` | `conversation` | `greeting` | `200 / stop` | `1,011 ms` | Yes | Classifier prompt puts standalone thanks in `greeting`; label adjudication required before tuning. |
| `AQ004` | `conversation` | **`greeting`** | `200 / stop` | `806 ms` | Yes | **Flipped** from `memory_question` (earlier baseline) to `greeting`, replying `"Hi! How can I help you today?"` to a user worry. Boundary instability. |
| `AQ007` | `memory_question` | `memory_question` | `200 / error` | `12,787 ms` | Yes | Emitted `understanding → retrieving → error (NVIDIA_UPSTREAM_ERROR) → done`; blocked by upstream retrieval timeout/degradation. |
| `AQ011` | `save_memory` | `save_memory` (det.) | `200 / stop` | `253 ms` | Yes | Zero provider calls; same `effective_model` overwrite bug in backend `router.py`. |
| `AQ012` | `save_memory` | `save_memory` | `200 / save_proposal` | `842 ms` | Yes | `"Upload my report"` **without a file** returned `save_proposal` instead of requesting a file or opening the picker. |
| `AQ016` | `clarification` | `save_memory` | `200 / save_proposal` | `804 ms` | Yes | Mixed save + conflict check collapsed to `save_proposal`, silently dropping the conflict question. |
| `AQ017` | `clarification` | `conversation` | `200 / stop` | `1,987 ms` | Yes | Unresolved `"that one"` with zero history routed to chitchat instead of `clarification`. |

### 3.3 Storage & isolation checks (synthetic `Atlas` fixture + `obs.md` replay)

- Synthetic E2E fixture: PG FTS `Atlas` = `1`, `ATLAS_RETRY_BACKOFF_MS` = `1`, other user = `0`; Qdrant `2048`-dim same user = `1`, other user = `0`; PG `verify_indexed_chunks` = `1`.
- `obs.md` isolated replay: Qdrant `59` points (`2048`-dim), semantic query `10` hits, FTS `Inbox Assistant` = `1`, `hobbies` = `1`, paraphrase `cold email` = `0`, cross-user = `0`.

---

## 4. Failure attribution across all 9 required categories

| Failure category | Measured denominator | Reproducible cases / root cause | Evidence source |
| --- | --- | --- | --- |
| **1. Route** | `25/29` (`86.2%`) text intent vs. `>=95%` target; `13/25` `obs.md` queries sent to `general_question` | `AQ003` (label adjudication), `AQ004` (flipped `memory_question` → `greeting`), `AQ012` (no-file upload → `save_proposal`), `AQ016` (mixed intent dropped conflict check), `AQ017` (unresolved ref → `conversation`); 13/25 `obs.md` personal prompts routed without retrieval (requires contract adjudication). | `v1_053_intent_baseline.json`, `v1_053_e2e_trace.json`, `v1_053_obs_pipeline_25_eval.md` |
| **2. Interpretation** | `22/25` pass, `2/25` partial, `1/25` fail (full-context NVIDIA) | `obs.md` Q1 treated struck-through completed portfolio item as upcoming; Q22 misspelled `Central District` as `Central Distrikt`. | `v1_053_obs_25_eval.md` |
| **3. Index** | `0/24` V2 source loss; `0/5784` held-out & `0/6230` dev isolation failures; live `embed-1b` **0/1** healthy | Local PG18/Qdrant indexing & scoping pass (`59` pts, `0` cross-user leaks). **External live blocker:** `nvidia/nemotron-3.5-embed-1b` returns HTTP `400 DEGRADED function cannot be invoked`, blocking new live embeddings. | `v1_053_e2e_trace.json`, `v1_053_v2_dev_stage_trace.json`, `v2_release_readiness_report.md` |
| **4. Candidate** | PG FTS paraphrase `0/1` (`cold email`); V2 dev `Recall@80 = 197/197`; held-out `Recall@80 = 189/189`; held-out `paraphrase_language = 26/29`, `hi = 3/5` | Lexical FTS misses paraphrases (`cold email`), expected to rely on dense search (currently blocked by `embed-1b` HTTP 400). Multilingual `hi` slice (`3/5`) regressed on held-out. | `v1_053_obs_pipeline_25_eval.md`, `v2_release_readiness_report.md` |
| **5. Ranking** | Live `rerank-1b`: **`0/12`** `obs.md` memory queries + **`0/1`** E2E probe + **`0/1`** direct 20s probe succeeded | **`nvidia/nemotron-3.5-rerank-1b` stalls (`ReadTimeout` at 10s, 12s, 20s, and 120s)** even though HTTP HEAD responds. Blocks **100%** of v1 grounded memory answers. | `v1_053_obs_pipeline_25_eval.md`, `v1_053_e2e_trace.json` |
| **6. Evidence** | V2 dev `Recall@12 = 197/197`, `multipart = 58/58`; held-out `Recall@12 = 184/189`, `multipart = 56/57` | Offline dev harness is saturated (`1.0`); `5` held-out spans missed the 12-passage pack (`paraphrase_language`, `hi`, `exact_id`). | `v1_053_v2_dev_stage_trace.json`, `v2_release_readiness_report.md` |
| **7. Sufficiency / abstention** | V2 dev **`9/9`** unanswerable; frozen held-out **`3/9` (`33.33%`)** vs. **`>=95%`** gate; `dev` incomplete **`2/150`** (`Q230`, `Q233`) | **Primary V1_044 release blocker:** 6/9 unanswerable held-out queries were answered instead of abstained. Because `dev_150` reports `9/9` (`1.0`) and `150/150` E2E correctness offline, the offline deterministic harness does **not** capture real abstention generalization. | `v1_053_v2_dev_stage_trace.json`, `v2_release_readiness_report.md` |
| **8. Citation** | Full-context `obs.md`: `24/25` complete (`1` partial); V2 held-out `183/183`; v1 pipeline `0/12` (upstream rerank timeout) | `obs.md` Q20 cited `[341–344]`, omitting `Godly` on line `345`. | `v1_053_obs_25_eval.md`, `v2_release_readiness_report.md` |
| **9. Presentation / telemetry** | `8/8` backend SSE traces overwritten `effective_model`; `0/8` forwarded `event: usage`, `retrieved_count`, `citation_count`, or `request_id` on `done` | `services/wikime-backend/app/chat/router.py:568-569` replaces `effective_model=None` with `nemotron-3.5-lightning-30b-a3b` on zero-provider deterministic routes (`AQ001`, `AQ011`), and strips `usage`/counts from the public SSE stream. Browser UI itself had `0` console errors across `AQ001`, `AQ017`, `AQ013`. | `v1_053_e2e_trace.json`, `router.py:568-569` |

---

## 5. Cost & latency baseline summary

- **Deterministic greeting/command (`AQ001`, `AQ011`):** `253–321 ms` API, `0` provider calls, `0` tokens (browser `AQ001` cold run `8.98 s` included Next.js dev compilation/hydration wait).
- **Live intent classifier (26 calls):** median `672 ms` (`473–1,565 ms`), `10,199` prompt + `539` completion = `10,738` tokens (`~413 tokens/call`).
- **Live `obs.md` v1 pipeline replay:** general routes median `8.9 s`; failed memory routes median `61.2 s` (rerank timeout).
- **V2 offline deterministic `dev_150` harness:** `p50=102.4 ms`, `p95=163.0 ms`, `p99=199.3 ms`; `2,847.5` avg tokens/query (`3.95` avg LLM calls/query; est. `$0.00222/query`). Not live NIM WAN latency.

---

## 6. Key conclusions entering Phase 2

1. **External provider blocker (outside routing):** Both `nvidia/nemotron-3.5-embed-1b` (`400 DEGRADED`) and `nvidia/nemotron-3.5-rerank-1b` (`ReadTimeout`) are currently failing on NVIDIA NIM. No live memory query or new embedding can succeed until those endpoints recover or replacement models are approved and validated.
2. **Concrete Phase 2 targets (reproduced):**
   - Adjudicate `AQ003` (standalone thanks contract) and the 13 ambiguous `obs.md` prompts.
   - Fix `AQ004` boundary instability (`greeting` vs `conversation` vs `memory_question`), `AQ012` (no-file upload should request a file/picker, not `save_proposal`), `AQ016` (preserve conflict check in mixed intent), and `AQ017` (unresolvable reference → `clarification`).
   - Fix `services/wikime-backend/app/chat/router.py:568-569` so zero-provider deterministic routes report `effective_model: null` instead of fabricating a model call.
3. **Offline V2 harness limitation:** Do not rely on `v2_release_eval.py`'s offline deterministic `dev_150` `150/150` score to diagnose V1_044's `3/9` held-out abstention failure; Phase 4 requires live-provider/generalizable unanswerable reproductions.
