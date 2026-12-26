# [V1_053] Knowledge-First Assistant & Three-Layer Ingestion Rebuilds — Stage 1 diagnostic checkpoint

## Changes

- Repaired the live benchmark fixture, model provider construction, observed-outcome scoring, and false general-fallback coverage counting.
- Shared the production span-grounded answerability assessor with the live benchmark.
- Added selected-question diagnostics, chat-call pacing, and a private redacted per-question checkpoint for provider interruptions.
- Recorded the invalid original dev score, corrected smoke evidence, NVIDIA 429 blocker, and retained release hold.

## Files

- `services/wikime-ai/app/rag/answerability_assessor.py`
- `services/wikime-ai/app/main.py`
- `services/wikime-ai/scripts/run_benchmark.py`
- `services/wikime-ai/tests/test_v1_053_ablation_and_obs_eval.py`
- `docs/history/ai-implementation/v1_053_stage1_provider_diagnostic_2026-12-26.md`
- `docs/plans/ongoing/plan_v1_053_repair_and_release.md`
- `SPRINT.md`

## Verification

- Isolated PostgreSQL 16 and Qdrant 1.21.0 migrations 0001–0014 applied; corrected live-provider dev smoke 8/8 supported with required citations.
- Full AI suite: 796 passed, 2 expected xfails; pre-push parity check passed.
- Focused benchmark/answerability tests: 26 passed; changed-file import order and `git diff --check` passed.
- Corrected 150-question live benchmark remains blocked by recurrent NVIDIA HTTP 429. Heldout, authenticated obs evaluation, and production cutover were not run.
