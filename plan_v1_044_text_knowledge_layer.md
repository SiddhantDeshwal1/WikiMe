# Plan: `V1_044` — Sequential Implementation of WikiMe's Text Knowledge Layer (`docs/AI_PLAN.md`)

**Task ID:** `V1_044`
**Branch:** `main` (local commits per phase; push only after explicit user approval)
**Canonical Execution Checklist:** [`docs/AI_PLAN.md`](docs/AI_PLAN.md)
**Evidence Directory:** [`docs/history/ai-implementation/`](docs/history/ai-implementation/)

## Governance & Phase Loop

1. Execute [`docs/AI_PLAN.md`](docs/AI_PLAN.md) phases and checkboxes sequentially (`P00` → `P12`), one task at a time.
2. Do not mark a checkbox until implemented, verified, and recorded in `docs/history/ai-implementation/`.
3. After completing each phase:
   - Mark completed items in `docs/AI_PLAN.md`, `plan_v1_044_text_knowledge_layer.md`, `docs/PROGRESS.md`, and `SPRINT.md`.
   - Update affected docs if needed.
   - Commit locally on `main` (never push without explicit user approval).
   - Ask the user for next steps before starting the next phase.

## Phase 0 — Establish an executable baseline

- [x] **P00.S1.T1:** Verify branch `main`, worktree state, current commit, applicable instructions, and approved documents. Record local/remote branch heads and dirty paths.
- [x] **P00.S1.T2:** Trace public ingest -> durable job -> actual worker -> model adapter -> repositories, and chat -> internal RAG -> backend persistence. Record function/module ownership and actual worker command.
- [x] **P00.S1.T3:** Inventory migrations, SQL constraints, Qdrant collections, feature flags, Python/pnpm versions, and existing test commands; verify schema/checksums in a disposable database.
- [x] **P00.S1.T4:** Identify isolated test PostgreSQL/Qdrant and explicitly configured provider credentials through existing secret governance (no production pointers; no secrets in logs/docs).
- [x] **P00.S1.GATE:** Record Stage 0.1 inventory evidence and pass existing relevant baseline suites.
- [x] **P00.S2.T1:** Build consented/synthetic corpus (personal notes, technical identifiers, lists, code, tables, temporal revisions, contradictory sources, Devanagari Hindi, accented Latin, Romanized Hinglish, emoji, mixed scripts).
- [x] **P00.S2.T2:** Create 300 human-reviewed questions (80 direct, 50 paraphrase/language, 50 cross-note, 40 temporal/conflict, 40 unsupported/partial, 40 ambiguity/adversarial/exact identifiers) with required spans, acceptable claims, missing facts, and forbidden claims.
- [x] **P00.S2.T3:** Split by source-document family into 150 development and 150 held-out questions; freeze split/label checksums.
- [x] **P00.S2.T4:** Implement explicit opt-in live-provider benchmark command separate from ordinary mocked tests.
- [x] **P00.S2.T5:** Run actual baseline on development set, preserve reports, and add minimal reproductions (Unicode reconstruction, hash disagreement, summary hit -> chunk 0, citation fallback).
- [x] **P00.S2.GATE:** Record Stage 0.2 baseline reports and defect reproductions.

## Phase 1 — Shared contracts and provider capabilities

- [x] **P01.S1.T1:** Shared schema definitions (`EvidenceRef`, `Assertion`, `AssertionVerification`, `AssertionRelationship`, `QueryPlan`, `EvidenceAssessment`, `AnswerDraft`, `AnswerVerification`) separating provider outputs from persistence DTOs.
- [x] **P01.S1.T2:** Deterministic Unicode code-point half-open `[start, end)` evidence span resolver rejecting invalid, ambiguous, negative, and out-of-range spans.
- [x] **P01.S1.T3:** Immutable `ProcessingManifest` with version metadata and deterministic `manifest_fingerprint`.
- [x] **P01.S1.T4:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` default, server-controlled workspace allowlist, and validated retrieval/repair budgets with zero user request overrides.
- [x] **P01.S1.GATE:** Stage 1.1 typed contracts and configuration suites pass.
- [x] **P01.S2.T1:** `QUERY_MODEL` and `VERIFY_MODEL` configuration inheriting `ANSWER_MODEL`, preserving single HTTP client and provider Protocols.
- [x] **P01.S2.T2:** Live 7-role English/Hinglish readiness probe recording embedding dimensions, `passage`/`query`, reranker `logit` format, structured output, and payload budgets.
- [x] **P01.S2.T3:** Pinned `tiktoken==0.14.0` (`cl100k_base` SHA-256 verified in `Dockerfile`) and `PinnedLosslessTokenizer` / `LosslessCodePointSplitter`.
- [x] **P01.S2.T4:** Centralized bounded JSON parsing (+1 repair), truncation/NaN/dimension guards, and logit-vs-probability reranker normalization.
- [x] **P01.S2.GATE:** Stage 1.2 readiness artifacts and full service suites pass.

## Phases 2–12

Tracked canonically in [`docs/AI_PLAN.md`](docs/AI_PLAN.md) (`P02` through `P12`). Phase details will be expanded/verified here sequentially only after user confirmation at each phase boundary.
