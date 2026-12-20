# `wikime-ai` Development Roadmap & Status

## Current source of truth

The task registry in [`docs/PROGRESS.md`](../../../docs/PROGRESS.md) owns task completion status. Remaining V1_044 work is tracked in the [V1_053 master plan](../../../docs/plans/ongoing/plan_v1_053_master_execution.md); the approved target and prompt contracts remain in the [text knowledge design](../../../docs/architecture/text-knowledge-design.md) and [prompt catalog](../../../docs/architecture/text-knowledge-prompts.md).

## Implemented production baseline

V1_026–V1_032 established the production v1 knowledge loop: internal FastAPI service boundaries, direct pooled NVIDIA NIM adapters, reviewed ingestion and conflict handling, PostgreSQL-backed persistence, derived Qdrant indexing, hybrid Qdrant + PostgreSQL full-text retrieval, RRF and reranking, tenant/version checks, and grounded SSE answers. Production uses this v1 path with `KNOWLEDGE_ACCURACY_V2_ENABLED=False`.

## V1_044 accuracy implementation and release gate

V1_044 has implemented the accuracy-focused pipeline through source evidence, lossless parsing, assertion verification, safe corrections and merges, versioned publication, bounded query planning, hybrid retrieval, evidence sufficiency, answer verification, frontend inspection, legacy compatibility, tag synchronization, and embedding rebuild support. Add-ons A1–A3 are recorded in the master task registry.

The v2 path remains disabled. Its held-out release report records `unanswerable_abstention_rate=3/9` (`0.3333`), below the required `0.95`; the release gate is blocked. The required documented re-evaluation after A1/A2 and opt-in live-provider staging evidence remain outstanding. Do not change the feature flag based on documentation or unit-test results alone. See the [release-readiness report](../../../docs/history/ai-implementation/v2_release_readiness_report.md).

## Deferred evaluation

LiteLLM and gRPC, Redis semantic answer/query caching, HyDE, synthetic question vectors, TypeSafe AI Jev, GraphRAG, fine-tuning, autonomous web search, and the Prompt Guard/Llama Guard/Presidio safety cascade are not current requirements. Revisit them only through a registered task and measured design decision.
