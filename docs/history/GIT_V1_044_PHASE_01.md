# GIT Summary: `[V1_044]` Phase 1 — Shared Contracts, Manifests, Feature Flags & Provider Readiness

- **Task ID & Title:** `[V1_044]` Sequential Implementation of WikiMe's Text Knowledge Layer (`Phase 1`)
- **Branch:** `main` (local phased commit; not pushed to `origin/main`)
- **Changes Summary:**
  - **Stage 1.1 (`P01.S1.T1`–`P01.S1.GATE`):**
    - Added `services/wikime-db/wikime_db/contracts.py` (re-exported in `wikime_db/__init__.py`) defining strict `ConfigDict(extra="forbid")` schemas (`EvidenceRef`, `ModelEvidenceRef`, `ResolvedEvidenceSpan`, `Assertion`, `AssertionCandidate`, `AssertionRecord`, `AssertionVerification`, `AssertionRelationship`, `QueryPlan`, `EvidenceAssessment`, `AnswerDraft`, `AnswerVerification`, `ApprovedAnswerRecord`), deterministic Unicode `[start, end)` `resolve_evidence_span`, and frozen `ProcessingManifest` with deterministic SHA-256 `manifest_fingerprint`.
    - Added `KNOWLEDGE_ACCURACY_V2_ENABLED=False`, UUID-validated `KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES`, `is_accuracy_v2_enabled_for_workspace`, and all 19 validated retrieval/chunking/repair budgets in `services/wikime-backend/app/config.py` and `services/wikime-ai/app/config.py`, with no user request overrides.
  - **Stage 1.2 (`P01.S2.T1`–`P01.S2.GATE`):**
    - Added `QUERY_MODEL` and `VERIFY_MODEL` inheriting `ANSWER_MODEL` and `RERANK_SCORE_FORMAT` in `services/wikime-ai/app/config.py`, preserving the single `NvidiaHttpClient` and existing Protocols.
    - Hardened `services/wikime-ai/app/nvidia/{chat,embeddings,rerank,schemas,__init__}.py` with `parse_bounded_json_response`, `StructuredTruncationError` (`finish_reason == "length"`), per-role structured+stream token accounting, `math.isfinite` embedding guards, and logit-vs-probability rerank normalization.
    - Pinned `tiktoken==0.14.0` in `services/wikime-ai/requirements.txt` and SHA-256-verified `cl100k_base` in `services/wikime-ai/Dockerfile`; added `services/wikime-ai/app/chunking/tokenizer.py` (`PinnedLosslessTokenizer`, `LosslessCodePointSplitter`, budget helpers).
    - Extended `services/wikime-ai/scripts/check_nvidia_readiness.py` to probe all 7 roles on English & Hinglish/Devanagari and verify tokenizer assets, saving live nonsecret results to `docs/history/ai-implementation/phase_01_nvidia_readiness.json`.
    - Updated `services/wikime-ai/docs/ARCHITECTURE.md` and `docs/AI_PLAN.md` / `docs/PROGRESS.md` / `SPRINT.md`.
- **Verification:**
  - `wikime-db`: `96 passed in 17.77s` + `ruff check services/wikime-db` (`All checks passed!`)
  - `wikime-backend`: `111 passed in 27.71s` (disposable PG 18)
  - `wikime-ai`: `178 passed, 4 xfailed in 12.61s` (disposable PG 18)
  - Live 7-role NVIDIA NIM readiness (`check_nvidia_readiness.py --require-key`): `all_ok: true`
  - Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, `git diff --check`
