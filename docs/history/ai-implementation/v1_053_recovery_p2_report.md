# V1_053 Recovery P2 — Safe FTS-Only Outage Fallback

**Date:** 2026-12-20. **Status:** Implemented & verified locally (unit + real PG18 + Qdrant + live degraded NVIDIA `embed-1b`).

## Changes made

1. **`services/wikime-ai/app/nvidia/client.py`**
   - Detects HTTP `400` responses containing `"degraded function"` or `"cannot be invoked"` and raises `NvidiaUpstreamError(status_code=400, retryable=True, code="NVIDIA_MODEL_DEGRADED")` with no tight inner retry loop.
   - Keeps normal malformed HTTP `400` responses non-retryable (`NvidiaProviderError`).
   - Ensures `wikime-knowledge-worker` (`fail_job(..., retryable=True)`) leaves failed upload indexing jobs **pending & retryable** without marking the source `INDEXED` (vectors are upserted before the PG `INDEXED` commit in `worker.py:1104`).
2. **`services/wikime-ai/app/rag/retriever.py`**
   - Changed parallel dense + PG FTS retrieval to `asyncio.gather(..., return_exceptions=True)` so an embedding outage cannot discard an independently successful PostgreSQL FTS query.
   - Wrapped `rerank_passages()` in a `try/except` so a reranker timeout/outage falls back to **only** PG-verified FTS matches (dense-only unranked hits are excluded!).
   - Double-verifies FTS fallback candidates via `verify_indexed_chunks()` (enforcing `workspace_id`, `user_id`, `deleted_at IS NULL`, `lifecycle_status = 'INDEXED'`, `current_version_id`, and `iv.status = 'INDEXED'`).
   - Preserves existing `NvidiaAuthError` / `NvidiaRateLimitError` propagation when `fts_hits` is empty.
3. **`services/wikime-ai/app/rag/prompts.py` & `services/wikime-ai/app/rag/pipeline.py`**
   - Added `SEARCH_LIMITED_NOTICE` (`"Text search only — semantic search and reranking are temporarily unavailable."`) and `SEARCH_LIMITED_MISS_MESSAGE`.
   - When `retrieval.fts_fallback_used` is `True`, **never invokes the LLM (`stream_chat`)**:
     - On verified FTS hit: emits `SEARCH_LIMITED_NOTICE` + up to 3 verbatim extracts with `[E1]`..`[Ek]` + verified `citation` events (`finish_reason="degraded_fts_only"`, `degraded=True`, `effective_model=None`, zero token usage).
     - On FTS miss: emits `SEARCH_LIMITED_MISS_MESSAGE` (`finish_reason="degraded_no_match"`, never `NO_ANSWER_MESSAGE`, zero citations, zero token usage).

## Verification

- `services/wikime-ai/tests/test_outage_fts_fallback.py` + `services/wikime-ai/tests/test_rag_pipeline.py`: **`14 passed in 9.37s`** (covers `400 DEGRADED` retryability, malformed `400` non-retryability, embed outage hit/miss, reranker timeout hit/dense-only exclusion, cross-user isolation, stale version exclusion, zero LLM calls, and existing `429`/auth error propagation).
- Real ephemeral **PG18 + Qdrant + live degraded NVIDIA `embed-1b`** end-to-end check:
  - `LIVE_OUTAGE_HIT_OK: degraded_fts_only embedding_unavailable cites= 1`
  - `LIVE_OUTAGE_MISS_OK: degraded_no_match embedding_unavailable`
  - `LIVE_OUTAGE_CROSS_USER_OK`
  - `LIVE_OUTAGE_STALE_VERSION_OK`
- Note: `test_worker.py` and `test_nvidia_adapter.py` passed earlier in the full batch run (`45 passed` prior to our 2-line fix).
