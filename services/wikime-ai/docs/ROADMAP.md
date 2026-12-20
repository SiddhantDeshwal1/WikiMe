# `wikime-ai` Development Roadmap & Status

## Current source of truth

The task registry in [`docs/PROGRESS.md`](../../../docs/PROGRESS.md) owns task completion status. Remaining V1_044 work is tracked in the [V1_053 master plan](../../../docs/plans/ongoing/plan_v1_053_master_execution.md); the approved target and prompt contracts remain in the [text knowledge design](../../../docs/architecture/text-knowledge-design.md) and [prompt catalog](../../../docs/architecture/text-knowledge-prompts.md).

## Implemented production baseline

V1_026–V1_032 established the production v1 knowledge loop: internal FastAPI service boundaries, direct pooled NVIDIA NIM adapters, reviewed ingestion and conflict handling, PostgreSQL-backed persistence, derived Qdrant indexing, hybrid Qdrant + PostgreSQL full-text retrieval, RRF and reranking, tenant/version checks, and grounded SSE answers. Production uses this v1 path with `KNOWLEDGE_ACCURACY_V2_ENABLED=False`.

**Current operational state (2026-12-20):** Production retrieval runs on **all-Cloudflare Workers AI** (`@cf/baai/bge-m3` `1,024`-dim + `@cf/baai/bge-reranker-base`, deployed via `e65607c`, CI run `50646866835`) against **`wikime_memories_cf_bge_m3_1024`** (`green`, `61` points, exact point-ID parity; rollback collection `wikime_memories_v1_2048` preserved). The Top 3 verified live NVIDIA chat/omni models remain `nvidia/nemotron-3.5-super-vl-120b-a12b`, `nvidia/nemotron-3.5-lightning-30b-a3b`, and `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` ([selection matrix](../../../docs/history/ai-implementation/v1_053_model_selection_2026_12_20.md)). Upstream NVIDIA `nemotron-3.5-embed-1b` (`400 DEGRADED` / timeout) and `nemotron-3.5-rerank-1b` (`ReadTimeout`) remain unavailable ([live outage diagnosis](../../../docs/history/ai-implementation/v1_053_live_outage_diagnosis.md)); the safe PostgreSQL FTS-only outage fallback remains active on any provider error or overload ([Recovery P2 report](../../../docs/history/ai-implementation/v1_053_recovery_p2_report.md)). Local ARM64 Qwen3/BGE (`1,658 MB`, `+4.31` logit separation, `4.3 s` rerank) is documented under `## Optional local retrieval todo` in the V1_053 master plan. Broader `dev_150` calibration for Cloudflare's `0.02` threshold, the 25-question chat dry run, and V1_044 held-out gates remain open before any v2 rollout decision.

## V1_044 accuracy implementation and release gate

V1_044 has implemented the accuracy-focused pipeline through source evidence, lossless parsing, assertion verification, safe corrections and merges, versioned publication, bounded query planning, hybrid retrieval, evidence sufficiency, answer verification, frontend inspection, legacy compatibility, tag synchronization, and embedding rebuild support. Add-ons A1–A3 are recorded in the master task registry.

The v2 path remains disabled. Its held-out release report records `unanswerable_abstention_rate=3/9` (`0.3333`), below the required `0.95`; the release gate is blocked. Live `dev_150` diagnosis (2026-12-20) isolated and patched two live V2 defects: `V2AnswerComposer._apply_sufficiency_guards()` (which had let `PARTIAL` slip past `UNSUPPORTED`, flipping live `no_answer` abstentions from `0/9` to `8/8` completed with `0` forbidden leaks) and `ANSWER_VERIFIER_SYSTEM_PROMPT` (explicit `ClaimVerdict` keys & `release_decision` enum, turning `Q221`/`Q224`/`Q225` from `StructuredOutputError` to `3/3 VERIF_OK`). `AQ016` also passed live via `NvidiaChatAdapter` at `max_tokens=512` ([Recovery P4 report](../../../docs/history/ai-implementation/v1_053_recovery_p4_report.md)). Do not change the feature flag until live retrieval recovers, the documented post-A1/A2 re-evaluation runs, and opt-in live-provider staging evidence passes. See also the [release-readiness report](../../../docs/history/ai-implementation/v2_release_readiness_report.md).

## Deferred evaluation

LiteLLM and gRPC, Redis semantic answer/query caching, HyDE, synthetic question vectors, TypeSafe AI Jev, GraphRAG, fine-tuning, autonomous web search, and the Prompt Guard/Llama Guard/Presidio safety cascade are not current requirements. Revisit them only through a registered task and measured design decision.
