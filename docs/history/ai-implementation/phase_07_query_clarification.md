# `[V1_044]` Phase 7 Execution Evidence — Query Understanding and Clarification

**Task ID:** `V1_044`
**Phase:** Phase 7 (`P07.S1.T1` – `P07.S2.GATE`)
**Branch:** `main` (local commits per phase; push deferred until all phases complete)
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 7.1 — Query Planner and Bounded Variants (`P07.S1.T1` – `P07.S1.GATE`)

- **Core Retrieval Planner (`wikime-ai`):**
  - Created [`services/wikime-ai/app/rag/query_planner.py`](../../../services/wikime-ai/app/rag/query_planner.py) and exported via [`app/rag/__init__.py`](../../../services/wikime-ai/app/rag/__init__.py):
    - Installed `QUERY_PLANNER_PROMPT_VERSION = "query_planner_v1"` and `QUERY_PLANNER_SYSTEM_PROMPT` (`cfg.resolved_query_model` / `QUERY_MODEL`) wrapped with untrusted `<conversation_history>` / `<user_query>` XML delimiters and `escape_planner_tags`.
    - Role-preserving history truncation (`truncate_conversation_history`, `max_history_turns=6`, `max_history_tokens=800` via `OfflineTiktokenOrFallback`) used strictly for pronoun/reference resolution while explicitly prohibiting promotion of unverified assistant claims into evidence or `exact_terms`.
    - Deterministic exact-term preservation (`extract_deterministic_exact_terms`) retaining identifiers, filenames, quoted strings, numbers, ISO dates, uppercase symbols, and technical comparison operators (`!=`, `!==`, `==`, `<=`, `>=`).
    - Enforces bounded `subquestions` (`<= 3`), bounded deduplicated `retrieval_variants` (`<= 4`) always containing verbatim `original_query` (plus optional Hinglish-to-English paraphrases without translating filenames/symbols or dropping dates/negations), default `"current"` temporal scope (with explicit historical opt-in excluding deleted sources), bounded 1-shot format repair with deterministic fallback (`fallback_used=True`), material ambiguity `clarification` + normalized `clarification_options`, and distinct `QueryPlannerProviderError` on upstream outages.
  - Created [`services/wikime-ai/app/rag/clarification.py`](../../../services/wikime-ai/app/rag/clarification.py) defining strict `ClarificationPayload`, `build_clarification_event_data`, `build_clarification_done_data` (`finish_reason="clarification"`), `extract_prior_clarification_context`, and repeat-clarification loop prevention (`should_suppress_repeat_clarification`).
- **Stage 7.1 Gate Verification:**
  - `test_v2_query_planner.py` (`15 passed`), `test_v2_clarification_contract.py` (`6 passed`), `test_rag_pipeline.py` (`8 passed`): **`29 passed in 6.83s`**, `ruff check` clean.

---

## Stage 7.2 — Clarification Transport and Continuation (`P07.S2.T1` – `P07.S2.GATE`)

- **AI Service SSE Producer (`wikime-ai`):**
  - Updated [`services/wikime-ai/app/rag/pipeline.py`](../../../services/wikime-ai/app/rag/pipeline.py) and [`services/wikime-ai/app/main.py`](../../../services/wikime-ai/app/main.py):
    - Keeps baseline `QueryCondenser` behavior intact when `KNOWLEDGE_ACCURACY_V2_ENABLED=False`.
    - When `v2_enabled=True` and `query_planner` is active: runs `QueryPlanner`, surfaces `QueryPlannerProviderError` as `event: error`, emits `event: clarification` `{request_id, question, options?}` followed strictly by `event: done` (`finish_reason="clarification"`) with zero `token` events and zero retrieval/answer calls when clarification is needed, suppresses repeat clarification loops on follow-up turns (`should_suppress_repeat_clarification`), and continues retrieval using `standalone_query`.
    - Extended `HistoryTurn` (`retrieval_metadata`, `interaction_kind`) and `RagStreamRequest` (`request_id`, `conversation_id`), and wired `QueryPlanner(model_provider, model=cfg.resolved_query_model)` in `_build_runtime_components`.
  - Tests: [`services/wikime-ai/tests/test_v2_clarification_sse.py`](../../../services/wikime-ai/tests/test_v2_clarification_sse.py) (`7 passed`).
- **Backend Clarification SSE Forwarding, Persistence & Replay (`wikime-backend`):**
  - Updated [`services/wikime-backend/app/chat/schemas.py`](../../../services/wikime-backend/app/chat/schemas.py), [`services/wikime-backend/app/chat/router.py`](../../../services/wikime-backend/app/chat/router.py), and [`services/wikime-backend/app/ai_client.py`](../../../services/wikime-backend/app/ai_client.py):
    - Forwards `event: clarification` and `done` (`finish_reason="clarification"`, zero `token` frames) for both live SSE and idempotent `client_request_id` replays (`_replay_existing_response_sse`).
    - Persistent mode (`temporary=False`) saves clarification assistant messages in existing `conversation_messages` (`status="completed"` per SQL CHECK constraint, `citations=[]`, `retrieval_metadata={"interaction_kind": "clarification", "clarification": ...}`) and passes authoritative DB history (with clarification marker) on continuation turns while ignoring client `history`.
    - Temporary mode (`temporary=True`) persists zero DB rows while accepting bounded sanitized `history` (`ChatHistoryTurnDTO`) for browser-memory continuation.
  - Tests: [`services/wikime-backend/tests/test_v2_clarification_chat.py`](../../../services/wikime-backend/tests/test_v2_clarification_chat.py) (`3 passed` on PG).
- **Frontend Clarification Card, Options & Continuation (`wikime-web`):**
  - Updated [`dtos.ts`](../../../services/wikime-web/lib/dtos.ts), [`chatStore.ts`](../../../services/wikime-web/stores/chatStore.ts), [`useChatStream.ts`](../../../services/wikime-web/hooks/useChatStream.ts), [`ChatMessage.tsx`](../../../services/wikime-web/components/chat/ChatMessage.tsx), [`ChatMessageList.tsx`](../../../services/wikime-web/components/chat/ChatMessageList.tsx), and [`chat/page.tsx`](../../../services/wikime-web/app/(dashboard)/chat/page.tsx):
    - Added `ClarificationPromptDTO`, `commitClarification`, SSE `clarification` handling, unknown additive SSE event resilience (`default: break`), accessible clarification rendering + keyboard-clickable option buttons (disabled once answered or streaming), persisted reload hydration, and temporary-mode `history` forwarding.
  - Tests: [`services/wikime-web/__tests__/v2-clarification-chat.test.tsx`](../../../services/wikime-web/__tests__/v2-clarification-chat.test.tsx) (`5 passed`).

---

### Full Cross-Service Stage 7.2 Gate Verification
- `wikime-ai`: **`386 passed, 3 xfailed in 36.92s`**
- `wikime-db` (disposable PG 18 `wikime-pg18-p07`, removed afterward): **`129 passed in 66.08s`**
- `wikime-backend` (disposable PG 18 `wikime-pg18-p07`, removed afterward): **`129 passed in 67.37s`**
- `wikime-web`: **`28 test files / 209 tests passed`** (`vitest run`), **`tsc --noEmit`** clean, **`eslint`** clean on all touched files
- `ruff check` + root governance (`diff -u AGENTS.md GEMINI.md`): **All checks passed!**
