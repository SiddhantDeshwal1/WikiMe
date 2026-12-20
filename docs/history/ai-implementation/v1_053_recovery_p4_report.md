# V1_053 Recovery P4 — Personal-Intent Routing & Live V2 Abstention Diagnosis

**Date:** 2026-12-20. **Status:** Routing & `UNSUPPORTED`→`ABSTAIN` composer guard implemented and verified on `dev`; live `answer_verification` schema validation defect uncovered and kept open for Phase 4. **Held-out split (`heldout_150.json`) remains untouched.**

**Artifacts:**
- [`v1_053_live_v2_abstention_diag.json`](v1_053_live_v2_abstention_diag.json) (post-fix live `dev_150` `no_answer`/`partial` run on `nvidia/nemotron-3.5-super-vl-120b-a12b`)
- [`v1_053_model_selection_2026_12_20.md`](v1_053_model_selection_2026_12_20.md) (live catalog probes across all models from the updated NVIDIA Build list)
- [`v1_053_recovery_p2_report.md`](v1_053_recovery_p2_report.md) (safe FTS-only outage fallback)

---

## 1. Personal-intent routing & `AQ028` (`services/wikime-ai/app/rag/dispatcher.py`)

- Updated `INTENT_CLASSIFIER_SYSTEM_PROMPT` (`prompt_sha256`: `7f66ea5404155862b1f490f8b1f119fd7bb1b9f05379cd04908fe0c189ba5ab9`) so:
  - Quoted-command questions are `general_question` **only** when not asking about the user's own notes/plans/files → **`AQ028` (`In my notes, what does "/upload" refer to?`) fixed (`memory_question`, `grounded`)**.
  - Personal-context questions about the user's own plans, choices, mapped roles, background, or saved material route to `memory_question` even without the literal phrase `"my notes"`, while universal questions remain `general_question`.
- Bumped `IntentClassificationOutput` `max_tokens` from `256` to `512` in `dispatcher.py` and `scripts/evaluate_agent_quality.py` after observing `AQ016` truncation.
- **Measured results:**
  - `agent_quality_dev.json`: **`28/28` (`100%`)** of measured text cases correct (including `AQ028`!), `AQ013` pending browser trace. `AQ016` subsequently **passed** via the real `NvidiaChatAdapter` at `max_tokens=512` (`intent: clarification`, `clarification_question` populated).
  - `obs_indirect_25.json`: shifted from `12` → **`16` `memory_question`**, `8` `general_question`, `1` `conversation` (`Q04`). Newly captured without `"my notes"`: `Q03` (mapped roles/tools), `Q05` (AI engineer skills), `Q07` (background details), `Q13` (data engineering role).

---

## 2. Live V2 abstention root cause & fix (`services/wikime-ai/app/rag/v2_answer_composer.py`)

Running all **20 `dev_150` `no_answer` (`9`) and `partial` (`11`)** questions with **fixed `corpus.json` evidence** through the real V2 stages on **live `nvidia/nemotron-3.5-super-vl-120b-a12b`** (zero retrieval dependency) exposed the exact mechanism behind V1_044's abstention gap:

- **Before fix (`dev_150` live):**
  - `EvidenceSufficiencyAssessor`: **`20/20` (`9/9` `insufficient` on `no_answer`, `11/11` `partial` on `partial`)**.
  - `V2AnswerComposer`: returned **`outcome="partial"` on `9/9` `insufficient` assessments (`0/9 = 0%` abstention)**!
  - Root cause: `_apply_sufficiency_guards()` (`v2_answer_composer.py:506`) only downgraded `AnswerOutcome.COMPLETE`, letting `AnswerOutcome.PARTIAL` slip straight through when `final_outcome == FinalSufficiencyOutcome.UNSUPPORTED`.
- **Fix applied:** Extended `_apply_sufficiency_guards()` to also downgrade `AnswerOutcome.PARTIAL` → `AnswerOutcome.ABSTAIN` when `sufficiency_result.final_outcome == FinalSufficiencyOutcome.UNSUPPORTED`.
- **After fix (`v1_053_live_v2_abstention_diag.json`, live `dev_150`):**
  - **`8/8` (`100%`) completed `no_answer` cases abstained cleanly (`forb=False`, `0` forbidden-claim leaks)** (`Q222, Q223, Q226, Q231, Q236, Q238, Q239, Q240`; `Q228` hit a transient `SufficiencyProviderError` at `39.1s`).

---

## 3. Live `V2AnswerVerificationGate` schema fix (`services/wikime-ai/app/rag/v2_answer_verifier.py`)

- **Defect found:** `V2AnswerVerificationGate` failed **`11/11` `partial` cases** on live `nvidia/nemotron-3.5-super-vl-120b-a12b` with `StructuredOutputError` after 1 repair attempt because the prompt did not specify strict `ClaimVerdict` keys (`supporting_evidence_ids`, `issue_codes`; no `evidence_ids`/`notes`) or the exact `release_decision` enum (`approve`/`repair`/`partial_only`/`abstain`; never `reject`).
- **Fix applied:** Added explicit JSON schema key and enum rules to `ANSWER_VERIFIER_SYSTEM_PROMPT`.
- **Live re-check (`Q221`, `Q224`, `Q225`):** **`3/3 VERIF_OK`** (`decision=repair`, `verdicts=3`, zero `StructuredOutputError` / `AnswerVerifierProviderError`).
- `KNOWLEDGE_ACCURACY_V2_ENABLED` remains **`False`** until live embedding/reranking models recover (or replacements migrate) and the documented post-A1/A2 V1_044 release gate passes.

---

## 4. Automated tests verified

- `services/wikime-ai/tests/test_intent_dispatcher.py` + `test_outage_fts_fallback.py` + `test_rag_pipeline.py`: **`21 passed in 69.86s`**.
- `services/wikime-ai/tests/test_v2_answer_composer.py` + `test_v2_answer_verifier.py` + `test_v2_sufficiency.py`: **`44/44 passed`** (including new `test_unsupported_sufficiency_downgrades_llm_partial_to_abstain`).
