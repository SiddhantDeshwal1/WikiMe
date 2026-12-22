# Post-Implementation Summary — [V1_053] Knowledge-First RAG Recovery & 25-Question Live Evaluation

- **Task ID & Title:** `[V1_053]` WikiMe Master Execution — Knowledge-First RAG Recovery & 25-Question Live Evaluation
- **Date:** `2026-12-22`
- **Status:** Knowledge-first Phases 1–3 and 25-question + 8-control full-pipeline dry run verified (`V1_053` remains open for broader `dev_150`/V1_044 release gates, Phase 5/7/8, and production canary; `KNOWLEDGE_ACCURACY_V2_ENABLED=False` globally).

## Changes Summary

1. **Database Repositories (`services/wikime-db`):**
   - Added tenant-scoped active section heading listing/search, complete section block/chunk fetches, and immutable source revision text queries in `evidence.py`.
   - Upgraded v1 `search_chunks_fts` in `memories.py` to strict-AND + relaxed-OR weighted FTS.
2. **Zero-LLM Lossless Ingestion & Deterministic v2 Builds (`services/wikime-ai`):**
   - Updated `lossless_parser.py` and `text_md.py` (`preserve_lossless=True`) to preserve exact blank lines, line offsets, empty list slots (`6.`), links, strikethrough spans (`~~...~~`), empty sibling headings, and inline subheaders.
   - Added `deterministic_ingest.py` (`KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED=True`) and wired `_publish_deterministic_v2_build` in `worker.py` (0 LLM calls during upload/review/publish, running before `mark_indexed` with PG/Qdrant count parity and atomic `activate_build`).
3. **Knowledge-First Retrieval, Direct Extraction, Buffered Verification & Strict Fallback (`services/wikime-ai`):**
   - Added deterministic `knowledge_query_analyzer.py`, multi-route `knowledge_first_retriever.py` (heading, exact, FTS, dense, anti-cliff-edge reranking, complete-section scans), `deterministic_evidence.py`, and `buffered_grounded_synthesizer.py`.
   - Removed v1 `_resolve_citations` fallback in `pipeline.py`.
   - Wired `ChatDispatcher._stream_knowledge_first` with strict per-message general-knowledge fallback (`"Outside your notes"`, `0` citations, never for personal facts/prior turns), `knowledge_status` in SSE `done`, and guaranteed non-null `request_id` propagation.
4. **Backend & Web Contract (`services/wikime-backend`, `services/wikime-web`):**
   - Propagated `allow_general_knowledge: bool = False`, `knowledge_status`, `outside_notes`, and guaranteed non-null `request_id` across schemas, AI client, SSE streaming, and persisted history.
   - Added default-off per-message general-knowledge checkbox (resets on every send) and `"Outside your notes"` / `"Limited search"` badges in chat UI.
5. **Evaluation & Governance Records:**
   - Added gitignore rules for private `obs.md` fixtures and live responses (`0600` local only).
   - Added reusable authenticated runner `services/wikime-ai/scripts/run_obs_25_eval.py`, redacted pre-fix baseline, and redacted 25-row + 8-control full-pipeline dry-run report.

## Files Touched / Created

- `services/wikime-db/wikime_db/repositories/evidence.py`, `memories.py`
- `services/wikime-ai/app/extraction/{lossless_parser.py,text_md.py,deterministic_ingest.py}`
- `services/wikime-ai/app/chunking/{contextualizer.py,v2_chunker.py}`
- `services/wikime-ai/app/{config.py,worker.py,main.py}`
- `services/wikime-ai/app/rag/{knowledge_query_analyzer.py,knowledge_first_retriever.py,deterministic_evidence.py,buffered_grounded_synthesizer.py,pipeline.py,prompts.py,dispatcher.py}`
- `services/wikime-ai/scripts/run_obs_25_eval.py`
- `services/wikime-ai/tests/{test_knowledge_first_pipeline.py,test_worker.py,test_baseline_defect_reproductions.py,test_v2_observability_and_bounds.py}`
- `services/wikime-backend/app/{ai_client.py,chat/schemas.py,chat/router.py}`
- `services/wikime-backend/tests/test_chat_knowledge_first_contract.py`
- `services/wikime-web/{lib/dtos.ts,hooks/useChatStream.ts,components/chat/ChatComposer.tsx,components/chat/ChatWorkspace.tsx,components/chat/ChatMessage.tsx}`
- `services/wikime-web/__tests__/knowledge-first-fallback.test.tsx`
- `.gitignore`, `SPRINT.md`, `docs/plans/ongoing/plan_v1_053_master_execution.md`, `docs/history/ai-implementation/v1_053_knowledge_first_25_{baseline,live_report}.md`

## Verification

- Full actual pipeline dry run (real backend, AI, worker, PG 18, Qdrant, Redis, live Cloudflare Workers AI, live NVIDIA NIM): **`25/25` PASS** (exact line spans, `0` missing facts, `0` false `no_answer`, `0` generic bypasses, `25/25` `request_id` & DB persistence parity, median `1048.31 ms`), **`8/8` negative controls PASS**, `parity_ok=True` (`v2_blocks=200`, `v2_chunks=57`, `qdrant_points=74`).
- Unit & build suites: `wikime-ai` (`627+` unit + `67` re-verified + `8` regression), `wikime-backend` (`76` passed), `wikime-db` (`68` passed), `wikime-web` (`253` Vitest + `format:check` + `lint` + `typecheck` + `next build`), and `infra-check` all passed.
