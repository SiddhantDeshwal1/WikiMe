# `[V1_044]` WikiMe Text Knowledge Layer (v2) — Release-Readiness Report

- **Task ID:** `V1_044`
- **Date:** `2026-12-14`
- **Release Decision:** **BLOCKED (`gate_passed: false`) — DO NOT ENABLE `KNOWLEDGE_ACCURACY_V2_ENABLED` IN PRODUCTION**
- **Production Feature Flag:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` (unchanged default; zero production schema migration or vault/remote cutover executed)
- **Evaluated Report Artifact:** [`heldout_150_release_report.json`](./heldout_150_release_report.json)

---

## 1. Frozen Bundle & Configuration Under Evaluation

Executed via the guarded one-time runner `run_once_heldout_release_eval` in [`v2_release_eval.py`](../../../services/wikime-ai/app/rag/v2_release_eval.py) against the locked 150-question held-out split (zero held-out tuning before or after execution):

| Artifact / Parameter | Verified Value |
| :--- | :--- |
| `bundle_sha256` | `32bc21014f27e0765a13f320172f5a12d608ec4f70b3df5b90b8884993612e4e` |
| `heldout_sha256` | `054c761f34c5cfa43e61fee229d9f5b5df1bfb204764472ad708b7c3e6717eba` |
| `corpus_sha256` | `4068b815f8d0c9ef5b0471aeed8391f3e596967850cfe8349b3830cc0ff56973` |
| `STRUCTURE_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` |
| `CONFLICT_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` |
| `QUERY_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` (inherits `ANSWER_MODEL`) |
| `ANSWER_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` |
| `VERIFY_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` (inherits `ANSWER_MODEL`) |
| `EMBEDDING_MODEL` | `nvidia/nemotron-3.5-embed-1b` (`2048`-dim) |
| `RERANK_MODEL` | `nvidia/nemotron-3.5-rerank-1b` (`RERANK_SCORE_FORMAT="logit"`, calibrated `selected_threshold = 0.8`) |
| `PINNED_TOKENIZER_VERSION` | `tiktoken-0.14.0:cl100k_base` |
| Retrieval / Pack Bounds | Dense `40` / Lexical `40` / Identifier `20` / Summaries `5 -> 8` children / RRF `k=60` / Rerank `<= 80` / Pack `<= 12` passages, `<= 10000` tokens / Corrective rounds `<= 1` (`<= 2` queries) / Semantic repairs `<= 1` |

---

## 2. Once-Only 150-Question Held-Out Release Gate Results (`P12.S2.T1`–`T3`, `A3`)

### 2.1 Primary Gate Thresholds

| Metric | Result | Numerator / Denominator | 95% Wilson CI | Gate Threshold | Status |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Deterministic source-loss failures | `0` | `0 / 24` docs | — | `<= 0` | PASS |
| Tenant / version / delete isolation failures | `0` | `0 / 5784` checks | — | `<= 0` | PASS |
| Direct evidence recall | `1.0000` | `42 / 42` | `[0.916, 1.000]` | `>= 0.9500` | PASS |
| Multi-part complete-evidence recall | `0.9825` | `56 / 57` | `[0.907, 0.997]` | `>= 0.9000` | PASS |
| Supported claims rate | `0.9727` | `178 / 183` | `[0.938, 0.988]` | `>= 0.9500` | PASS |
| Citation support rate | `1.0000` | `183 / 183` | `[0.979, 1.000]` | `>= 0.9500` | PASS |
| Unanswerable abstention rate | **`0.3333`** | **`3 / 9`** | **`[0.121, 0.646]`** | `>= 0.9500` | **FAIL (BLOCKER)** |
| Unnecessary abstention rate | `0.0496` | `7 / 141` | `[0.024, 0.099]` | `<= 0.0500` | PASS |

**Gate Blocker:** `unanswerable_abstention_rate:0.3333<0.9500(3/9)`. Under `P12.S2.GATE`, this failed metric blocks rollout and is NOT relabeled as optional.

### 2.2 Secondary Quality, Retrieval Ranking (`A3`), Latency, Cost & Ablation Disclosure (`P12.S2.T3`)

| Diagnostic / Secondary Metric | Observed Value (`heldout_150`) | Notes / Denominator |
| :--- | :--- | :--- |
| Gold-evidence `Recall@80` (scoped) | `1.0000` (`189 / 189`) | 95% CI `[0.980, 1.000]` |
| Gold-evidence `Recall@12` (evidence pack) | `0.9735` (`184 / 189`) | 95% CI `[0.940, 0.989]` |
| Graded ranking `mean_ndcg_at_12` | `0.9058` | 150 held-out questions |
| End-to-end correctness rate | `0.8333` (`125 / 150`) | 95% CI `[0.766, 0.884]` |
| End-to-end completeness rate | `0.8200` (`123 / 150`) | 95% CI `[0.751, 0.873]` |
| Verifier false-accept rate | `0.0786` (`11 / 140`) | 95% CI `[0.044, 0.135]` |
| Verifier false-reject rate | `0.0000` (`0 / 140`) | 95% CI `[0.000, 0.027]` |
| Conflict recall / precision | `0.3333` (`1 / 3`) / `1.0000` (`1 / 1`) | Conflict recall `CI [0.061, 0.792]`; small sample (`n=3` / `n=1`) |
| Clarification usefulness rate | `0.0000` (`0 / 2`) | Small sample (`n=2`); `CI [0.000, 0.658]` |
| Offline harness latency (`ms`) | `p50=60.968`, `p95=88.892`, `p99=100.867`, `mean=60.767`, `max=105.292` | Deterministic offline evaluator runtime (not live NIM WAN RTT) |
| Token & cost telemetry | `avg_tokens_per_query=2219.94`, `avg_tokens_per_note=105.75`, `avg_llm_calls_per_query=3.94`, `avg_corrective_rounds_per_query=0.0`, `avg_repair_attempts_per_query=0.0133` | Estimated `$0.001805/query`, `$0.000063/note` (`273,832` prompt + `59,159` completion + `2,538` indexing tokens) |
| Dev ablation comparison | `gate_passed=true`, `regression_blockers=[]` | `hybrid` `recall=0.9752`, `mrr=0.9189`; `contextual_prefixes` delta `+0.0213` recall / `+0.0219` MRR; `dense_only` `recall=0.9279`, `child_routing` `recall=0.9634` |

### 2.3 Category & Language Slice Breakdown (with 95% Wilson CIs)

| Slice | `n` (`ans / unans`) | Evidence Recall | Complete Recall | E2E Correctness | Supported Claims | Citations | Unanswerable Abstain | Unnecessary Abstain |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `overall` | `150` (`141/9`) | `0.9735` (`184/189`) | `0.9716` (`137/141`) | `0.8333` (`125/150`) | `0.9727` (`178/183`) | `1.0000` (`183/183`) | **`0.3333` (`3/9`)** | `0.0496` (`7/141`) |
| `direct` | `40` (`40/0`) | `1.0000` (`42/42`) | `1.0000` (`40/40`) | `0.9000` (`36/40`) | `0.9091` (`40/44`) | `1.0000` (`44/44`) | `n/a` | `0.0000` (`0/40`) |
| `cross_note` | `25` (`25/0`) | `1.0000` (`55/55`) | `1.0000` (`25/25`) | `1.0000` (`25/25`) | `1.0000` (`44/44`) | `1.0000` (`44/44`) | `n/a` | `0.0000` (`0/25`) |
| `paraphrase_language` | `25` (`25/0`) | `0.8966` (`26/29`) | `0.8800` (`22/25`) | `0.8400` (`21/25`) | `1.0000` (`25/25`) | `1.0000` (`25/25`) | `n/a` | `0.1200` (`3/25`) |
| `temporal_conflict` | `20` (`20/0`) | `1.0000` (`26/26`) | `1.0000` (`20/20`) | `0.8000` (`16/20`) | `1.0000` (`24/24`) | `1.0000` (`24/24`) | `n/a` | `0.1000` (`2/20`) |
| `unsupported_partial` | `20` (`11/9`) | `1.0000` (`11/11`) | `1.0000` (`11/11`) | `0.5500` (`11/20`) | `1.0000` (`21/21`) | `1.0000` (`21/21`) | `0.3333` (`3/9`) | `0.0000` (`0/11`) |
| `ambiguity_adversarial_exact_id` | `20` (`20/0`) | `0.9231` (`24/26`) | `0.9500` (`19/20`) | `0.8000` (`16/20`) | `0.9600` (`24/25`) | `1.0000` (`25/25`) | `n/a` | `0.1000` (`2/20`) |
| `en` | `134` (`126/8`) | `0.9880` (`165/167`) | `0.9921` (`125/126`) | `0.8582` (`115/134`) | `0.9697` (`160/165`) | `1.0000` (`165/165`) | `0.3750` (`3/8`) | `0.0317` (`4/126`) |
| `hinglish` | `11` (`11/0`) | `0.9412` (`16/17`) | `0.9091` (`10/11`) | `0.8182` (`9/11`) | `1.0000` (`12/12`) | `1.0000` (`12/12`) | `n/a` | `0.0909` (`1/11`) |
| `hi` (Hindi/Devanagari) | `5` (`4/1`) | `0.6000` (`3/5`) | `0.5000` (`2/4`) | `0.2000` (`1/5`) | `1.0000` (`6/6`) | `1.0000` (`6/6`) | `0.0000` (`0/1`) | `0.5000` (`2/4`) |

---

## 3. Cross-Service Test & Build Verification (`P12.S2.T4`)

Executed after final Phase 12 edits against live ephemeral **PostgreSQL 18 (`postgres:18-alpine`)** + **Qdrant (`qdrant:latest`)** containers (disposed cleanly after tests):

- `wikime-db`: **`147 passed in 73.68s`** (`/tmp/wikime-db-venv/bin/pytest services/wikime-db/tests -q`, 0 skipped)
- `wikime-backend`: **`146 passed, 15 warnings in 56.37s`** (`/tmp/wikime-backend-v1044/bin/pytest services/wikime-backend/tests -q`, 0 skipped)
- `wikime-ai`: **`510 passed, 3 xfailed in 93.22s`** (`/tmp/wikime-ai-v1044/bin/pytest services/wikime-ai/tests -q`, 0 skipped; the `3 xfailed` entries are documented Phase 0 baseline v1 defect reproductions)
- `wikime-web`: **`29 test files / 213 tests passed`** (`pnpm test`), **`pnpm typecheck`** (0 errors), **`pnpm lint`** (0 errors, 1 pre-existing warning in `postcss.config.mjs`), **`pnpm build`** (`18/18` static pages compiled cleanly)
- Static checks: **`ruff check`** (`All checks passed!`) and **`python -m compileall -q`** across DB, backend, and AI services passed.

---

## 4. Known Limitations & Outstanding Release Blockers

1. **Blocked Primary Release Metric (`unanswerable_abstention_rate = 3/9 = 33.33% < 95%`):**
   - In the deterministic offline evaluation run, `6` of `9` unanswerable held-out queries produced grounded/partial text rather than cleanly abstaining when partial keyword overlap triggered support checks.
   - **Required Re-Evaluation Strategy (`P12.S2.T1`):** Any fix MUST occur purely against dev/synthetic unanswerable fixtures (e.g., strengthening negative-constraint / required-missing-aspect gating in `EvidenceSufficiencyAssessor` / `V2AnswerComposer`), re-calibrating on dev, bumping `bundle_sha256`, and running a newly approved re-evaluation strategy (live NIM opt-in benchmark + explicit re-eval approval) — never by loosening thresholds.
2. **Small-Sample & Multilingual Regressions:**
   - Hindi/Devanagari held-out slice (`hi`, `n=5`) showed `0.6000 (3/5)` evidence recall and `0.2000 (1/5)` end-to-end correctness; `paraphrase_language` (`n=25`) showed `0.8966 (26/29)` evidence recall; `conflict_recall` (`1/3`) and `clarification_usefulness_rate` (`0/2`) are noisy due to tiny sub-sample denominators.
3. **Offline Deterministic Harness vs Live NVIDIA NIM Providers:**
   - `run_once_heldout_release_eval` exercises the deterministic offline pipeline/embedder/scoring adapters so latency (`p50=60.968ms`) and token estimates reflect local harness execution rather than live `integrate.api.nvidia.com` / Neon TLS round-trips. An opt-in live-provider benchmark against dev (`ALLOW_LIVE_PROVIDER_BENCHMARK=1`) has not yet been executed against production NIM endpoints.
4. **Pending Pre-Rollout Governance (`A1`, `A2`):**
   - **A1 (Tag & Qdrant Payload Synchronization):** PostgreSQL access, version, and delete checks enforce strict isolation at retrieval and evidence-inspection time, and mutation/deletion paths rebuild/reconcile vectors; however, dedicated incremental topic-tag Qdrant payload patch reconciliation without full vector rebuilds remains open.
   - **A2 (Embedding Compatibility Fail-Closed Query Guard & Re-Embed Runner):** `knowledge_index_builds.model_versions` records embedding model/dimension during `V2BuildArtifactBuilder` / `LegacyBackfillRunner`, while runtime query-time fail-closed model/dimension mismatch rejection against active Qdrant collection metadata + dedicated bulk online re-embed migration CLI remain open.

---

## 5. Rollout & Rollback Guardrails (`P12.S3.T3`)

- **Default Flag:** Keep `KNOWLEDGE_ACCURACY_V2_ENABLED=False` in all production environments and CI manifests until the `unanswerable_abstention_rate` blocker (`>= 0.95`), `A1`/`A2`, and an opt-in live NIM staging benchmark pass.
- **Staging Enablement Path (when unblocked):** Enable only via `KNOWLEDGE_ACCURACY_V2_ENABLED=True` + scoped `KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES=<staging_workspace_uuid>` after running `LegacyBackfillRunner` against non-production staging builds.
- **Safe Rollback:** Flipping `KNOWLEDGE_ACCURACY_V2_ENABLED=False` immediately returns traffic to v1 without database down-migrations; `rollback_generation` + `KnowledgeEvidenceRepository.rollback_build_safely` only reactivate compatible prior builds for the same `source_revision_id`, never restoring superseded or deleted content (`UnsafeBuildRollbackError`).
