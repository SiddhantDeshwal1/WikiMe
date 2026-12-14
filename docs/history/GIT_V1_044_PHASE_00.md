# GIT Summary: `[V1_044]` Phase 0 — Executable Baseline, Benchmark Corpus & Defect Reproductions

- **Task ID & Title:** `[V1_044]` Sequential Implementation of WikiMe's Text Knowledge Layer (`Phase 0`)
- **Branch:** `main` (local phased commit; not pushed to `origin/main`)
- **Changes Summary:**
  - Brought [docs/AI_PLAN.md](file:///home/opc/services/wikime/docs/AI_PLAN.md) onto `main`, aligned its branch policy to local phased commits on `main`, linked it from [text-knowledge-design.md](file:///home/opc/services/wikime/docs/architecture/text-knowledge-design.md) and [text-knowledge-prompts.md](file:///home/opc/services/wikime/docs/architecture/text-knowledge-prompts.md), registered `V1_044` in [docs/PROGRESS.md](file:///home/opc/services/wikime/docs/PROGRESS.md), and loaded it alongside `V1_033` in [SPRINT.md](file:///home/opc/services/wikime/SPRINT.md).
  - Updated stale `python -m app.knowledge.worker` references in [infra/README.md](file:///home/opc/services/wikime/infra/README.md) to `python -m app.worker`.
  - Created synthetic 48-document, 24-family corpus (`corpus.json`), 300 human-authored span-verified questions (`questions_300.json`: 80 direct, 50 paraphrase/language, 50 cross-note, 40 temporal/conflict, 40 unsupported/partial, 40 ambiguity/adversarial/exact-ID), and family-separated 150/150 frozen split (`dev_150.json`, `heldout_150.json`, `split_manifest.json`).
  - Implemented explicit opt-in live-provider benchmark runner (`services/wikime-ai/scripts/run_benchmark.py`) with strict `--run-live-provider` + `WIKIME_RUN_LIVE_BENCHMARK=1` + `NVIDIA_API_KEY` + held-out guards and personal-text redaction.
  - Added 4 strict `xfail` baseline defect reproductions (`test_baseline_defect_reproductions.py`) and offline benchmark integrity tests (`test_v2_benchmark_integrity.py`).
  - Executed the live 150-question `dev` baseline against isolated PG 18, ephemeral local Qdrant, and NVIDIA NIM, recording evidence in `docs/history/ai-implementation/phase_00_baseline.md` and `baseline_dev_150_report.json`.
- **Verification:**
  - `wikime-db`: `52 passed` (disposable PG 18 `0001`..`0006` + checksums)
  - `wikime-backend`: `80 passed` (disposable PG 18)
  - `wikime-ai`: `53 passed, 4 xfailed` (after final test additions)
  - `wikime-web`: `format:check`, `lint`, `typecheck`, `vitest run` (`27 files, 201 passed`)
  - Live NVIDIA NIM 5-role readiness probe (`check_nvidia_readiness.py --require-key`): `all_ok: true`
  - Live 150-question `dev` baseline (`run_benchmark.py`): `150/150` executed (`150` dense hits, `13` FTS hits, `0` rerank survivors at uncalibrated `0.35` threshold)
  - Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, `test_oci_naming.py` (`8 tests OK`)
