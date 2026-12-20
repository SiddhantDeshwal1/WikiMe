# GIT Summary — [V1_053] Safe FTS Outage Fallback, Personal Routing & Live V2 Guard Fixes

- **Task ID & Title:** `[V1_053]` WikiMe Master Execution — Recovery P2 & P4 checkpoint (unfinished external/release gates remain open in `docs/PROGRESS.md` and `SPRINT.md`)
- **GENAI:** `YES`

## Changes Summary
- **Recovery P2 (Safe Outage Response):**
  - Classified NVIDIA HTTP `400` `"degraded function"` / `"cannot be invoked"` as retryable `NvidiaUpstreamError(code="NVIDIA_MODEL_DEGRADED")` with no hot inner retry loop (`services/wikime-ai/app/nvidia/client.py`), keeping upload indexing jobs pending & retryable without marking sources `INDEXED`.
  - Updated `HybridRetriever` to run dense + PG FTS with `return_exceptions=True` and fall back strictly to PG-verified FTS matches on embedding outage or reranker timeout (excluding dense-only unranked hits; preserving `429`/`401`/`403` error propagation when FTS is empty).
  - Updated `RagPipeline` & `prompts.py` to emit verbatim extracts with verified `[E#]` citations and explicit `"Text search only"` notice on FTS hit (`degraded_fts_only`), or temporary-limitation notice on miss (`degraded_no_match`, never claiming absence), with zero LLM calls.
- **Model Portfolio Verification:**
  - Live-probed every chat/reasoning/embedding candidate from the updated NVIDIA Build catalog (`v1_053_model_selection_2026_12_20.md`); confirmed the already-configured Top 3 models (`super-vl-120b-a12b`, `lightning-30b-a3b`, `nano-omni-30b-a3b-reasoning`) are the best working trio.
- **Recovery P4 (Personal Routing & Live V2 Fixes):**
  - Fixed `AQ028` and implicit personal-plan routing (`obs_indirect_25`: `12 -> 16` `memory_question`), bumped `IntentClassificationOutput` `max_tokens` to `512` (`AQ016` passed live adapter).
  - Fixed `V2AnswerComposer._apply_sufficiency_guards()` to downgrade `PARTIAL` -> `ABSTAIN` when `final_outcome == FinalSufficiencyOutcome.UNSUPPORTED` (live `dev_150`: `0/9 -> 8/8` completed abstentions, `0` forbidden leaks).
  - Tightened `ANSWER_VERIFIER_SYSTEM_PROMPT` with explicit `ClaimVerdict` keys and `release_decision` enum (live `Q221`/`Q224`/`Q225`: `3/3 VERIF_OK`).
- Excluded `docs/knowledge_base/obs.md` from staging so personal notes stay out of git.

## Files Touched / Created
- Code: `services/wikime-ai/app/nvidia/client.py`, `services/wikime-ai/app/rag/{dispatcher,pipeline,prompts,retriever,v2_answer_composer,v2_answer_verifier}.py`, `services/wikime-ai/scripts/evaluate_agent_quality.py`.
- Tests: `services/wikime-ai/tests/test_outage_fts_fallback.py`, `services/wikime-ai/tests/test_v2_answer_composer.py`.
- Docs & evidence: `SPRINT.md`, `services/wikime-ai/docs/ROADMAP.md`, `docs/plans/ongoing/plan_v1_053_master_execution.md`, `docs/history/ai-implementation/v1_053_{recovery_p2_report,recovery_p4_report,model_selection_2026_12_20}.md`, `docs/history/ai-implementation/v1_053_live_v2_abstention_diag.json`.

## Verification
- `pytest` (7 affected AI test files): `72 passed in 59.72s`.
- `ruff check` on all changed AI files: `All checks passed!`.
- `python -m compileall -q`: OK.
- Real ephemeral PG18 + Qdrant + live degraded NVIDIA `embed-1b`: `LIVE_OUTAGE_HIT_OK`, `LIVE_OUTAGE_MISS_OK`, `LIVE_OUTAGE_CROSS_USER_OK`, `LIVE_OUTAGE_STALE_VERSION_OK`.
- Live NVIDIA checks: `AQ028` & `AQ016` pass (`28/28` measured text cases in `agent_quality_dev`); `dev_150` abstention `8/8` completed (`0` forbidden leaks); `answer_verification` `3/3 VERIF_OK` (`Q221`/`Q224`/`Q225`).
- Open external/release items: NVIDIA `embed-1b`/`rerank-1b` recovery or replacement (Recovery P3), V1_044 held-out gate (`KNOWLEDGE_ACCURACY_V2_ENABLED=False`), V1_033 DataOps recovery, V1_046 Neon/Resend ops, and `## Test todo`.
