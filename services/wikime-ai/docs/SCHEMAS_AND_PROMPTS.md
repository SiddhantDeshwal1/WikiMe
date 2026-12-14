# WikiMe AI: Schemas and System Prompts Specification

## Approved replacement prompt specification

The [target prompt catalog](../../../docs/architecture/text-knowledge-prompts.md) defines shared evidence rules and nine specialized roles: structurer, assertion verifier, contextualizer, comparator, merge composer, query planner, evidence assessor, answer composer, and answer verifier. Each includes inputs, outputs, and code-enforced boundaries. The [design](../../../docs/architecture/text-knowledge-design.md) owns budgets, lifecycle, evaluation, and migration. Under `V1_044` Phases 3–5, `app/chunking/contextualizer.py` installs `chunk_contextualizer_v1`, `app/extraction/*` installs `shared_system_v1`, `structurer_v1`, `section_structurer_v1`, `assertion_verifier_v1`, and `faithful_summary_v1`, and `app/conflicts/{v2_comparator,v2_merge_composer}.py` installs `assertion_comparator_v1` (`V2AssertionConflictEvaluator`, `INCOMPLETE_CONFLICT_ANALYSIS`) and `merge_composer_v1` (`V2MergeComposer`, `V2MergedPresentationDraft`) behind `KNOWLEDGE_ACCURACY_V2_ENABLED=false`; retrieval/answering target roles (`query_planner`, `evidence_assessor`, `answer_composer`, `answer_verifier`) remain pending. Valid JSON and prompting alone do not establish factual support.

This document defines the model roles, system prompts, structured JSON validation contracts (Pydantic v2), and internal HTTP/SSE schemas for **`wikime-ai`**.

---

## 1. Model Roles & Prompt Invariants

All structured extraction, claim comparison, and merge calls invoke `nvidia/nemotron-3.5-super-vl-120b-a12b` (configurable via `STRUCTURE_MODEL`, `CONFLICT_MODEL`, `ANSWER_MODEL`) with `enable_thinking=False`, strict JSON validation via Pydantic v2, and at most **1 JSON repair retry** if malformed JSON is returned. *(Ultra 253B is deprecated.)*

### 1.1 Structurer System Prompt (`STRUCTURE_MODEL`)

Normalizes extracted text (`.txt`, `.md`, `.pdf`, `.docx`, or pasted text, up to 200k characters via map-reduce when needed) into `StructuredExtractionJSON`.

- **Model Env**: `STRUCTURE_MODEL` (default `nvidia/nemotron-3.5-super-vl-120b-a12b`)
- **Inference Settings**: `enable_thinking=False`, `temperature=0.0`, JSON output

```plaintext
You are the WikiMe Knowledge Structurer.
Extract a concise title, comprehensive factual summary, topics, named entities, and atomic factual claims from the provided document text.
Return strictly valid JSON matching the StructuredExtractionJSON schema with no markdown code fences or extra commentary.
Do not invent facts not present in the provided text.
```

### 1.2 Conflict Claim Comparator Prompt (`CONFLICT_MODEL`)

Invoked only when `OverlapRuleEngine` detects embedding cosine similarity `>= 0.90` against an existing indexed memory (or during pre-publish recheck).

- **Model Env**: `CONFLICT_MODEL` (default `nvidia/nemotron-3.5-super-vl-120b-a12b`)
- **Inference Settings**: `enable_thinking=False`, `temperature=0.0`, JSON output

```plaintext
You are the WikiMe Knowledge Conflict Comparator.
Compare the incoming draft claims and summary against the existing indexed memory.
Identify:
1. Overlapping or redundant claims
2. Contradictory or updated factual claims
3. Complementary details unique to the incoming draft
Return strictly valid JSON matching ConflictComparisonJSON.
```

### 1.3 Grounded RAG Answer Prompt (`ANSWER_MODEL`)

Synthesizes answers exclusively from authoritative PostgreSQL-verified passages (up to 8 passages / 8,000-token budget) and streams tokens via SSE.

- **Model Env**: `ANSWER_MODEL` (default `nvidia/nemotron-3.5-super-vl-120b-a12b`)
- **Inference Settings**: `temperature=0.2` (or `think_mode=True` when requested by user), SSE streaming

```plaintext
You are WikiMe, a strictly grounded personal knowledge assistant.
- Answer ONLY using the verified context passages provided below.
- Do NOT use external world knowledge or extrapolate unsupported claims.
- If the provided passages do not contain enough evidence to answer, respond with: "Nothing found in your saved knowledge."
- If the passages only partially answer the question, state what is supported and explicitly note what is missing from your saved knowledge.
- Cite passages inline using [1], [2], etc. matching the provided passage indices.
```

---

## 2. Structured Pydantic & JSON Contracts

### 2.1 `StructuredExtractionJSON`

```python
from pydantic import BaseModel, Field

class StructuredExtractionJSON(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    summary: str = Field(..., min_length=1)
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    claims: list[str] = Field(default_factory=list)
```

### 2.2 `OverlapRuleEngine` Thresholds & `ConflictComparisonJSON`

Deterministic similarity thresholds evaluated prior to LLM claim comparison:
- `normalized_content_hash` identical -> `EXACT_HASH_DUPLICATE` (`requires_resolution=True`)
- `similarity_score < 0.80` -> `NONE` (no warning, no conflict)
- `0.80 <= similarity_score < 0.90` -> `SIMILARITY_WARNING` (non-blocking warning surfaced with `similarity_score`)
- `similarity_score >= 0.90` -> `MANDATORY_CONFLICT` (`requires_resolution=True`, invokes `CONFLICT_MODEL`)

*(v1 limitation: semantic contradictions whose embedding cosine similarity is `< 0.90` may be missed.)*

```python
from typing import Literal
from pydantic import BaseModel, Field

ConflictAction = Literal["KEEP_BOTH", "REPLACE_EXISTING", "MERGE", "DISCARD_NEW"]

class ConflictComparisonJSON(BaseModel):
    summary_comparison: str
    overlapping_claims: list[str] = Field(default_factory=list)
    contradicting_claims: list[dict[str, str]] = Field(default_factory=list)
    complementary_claims: list[str] = Field(default_factory=list)
    recommended_action: ConflictAction = "KEEP_BOTH"
```

### 2.3 `MergeDraftJSON` (`/internal/v1/conflicts/merge-draft`)

Returned when a user chooses `MERGE`, staging a revised draft in `AWAITING_REVIEW` so the user can verify before publishing:

```python
class MergeDraftJSON(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    summary: str = Field(..., min_length=1)
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    claims: list[str] = Field(default_factory=list)
    merged_text: str = Field(..., min_length=1)
```

---

## 3. Internal HTTP Endpoint Schemas (`/internal/v1/*`)

All `/internal/v1/*` requests require header `X-Internal-Service-Token: <AI_INTERNAL_TOKEN>`:

| Endpoint | Request Summary | Response |
| :--- | :--- | :--- |
| `GET /healthz` | — | `200 OK` `{"status": "ok"}` |
| `POST /internal/v1/rag/stream` | `{ workspace_id, user_id, query, history[], think_mode?, request_id?, conversation_id? }` | `text/event-stream` (`status`, `clarification` `{request_id, question, options?}` -> `done` `finish_reason="clarification"`, `token`, `citation`, `no_answer`, `error`, `done`) |
| `POST /internal/v1/ingest/recheck` | `{ workspace_id, user_id, ingest_id, title, summary, normalized_content_hash, analyzed_at }` | `200 OK` `{ warnings[], conflicts[], summary_embedding[] }` |
| `POST /internal/v1/conflicts/merge-draft` | `{ existing_version, incoming_draft }` | `200 OK` `MergeDraftJSON` |
| `POST /internal/v1/search/semantic` | `{ workspace_id, user_id, query, limit }` | `200 OK` `{ hits: [{ item_id, chunk_id, score }] }` |

---

## 4. Deferred Schemas

`HydeGenerationJSON`, `IntentClassificationResultJSON`, Redis `idx:semantic_cache`, and `delete_memory` tool-calling schemas are **deferred for later evaluation** and are not active in v1.
