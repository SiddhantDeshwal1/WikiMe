# V1_053 Knowledge-First 25-Question Pre-Fix Baseline (2026-12-22)

Pre-fix deterministic stage baseline captured against the unmodified codebase and the frozen 25-question `obs.md` suite (`docs/knowledge_base/obs_knowledge_first_25_frozen.json`, `0600`, gitignored) before any retrieval, parser, or routing changes.

## Aggregate Pre-Fix Findings

- **Source SHA-256:** `9025705fc8866c015fb6bebdb9a2d46de32d39df4eb73be169c18b49369b4acc` (`21680` bytes, `712` lines)
- **Current v1 chunk count:** `58` (`TokenAwareChunker`, single `section_heading` only)
- **Current v2 lossless block count:** `202` (`blank_slot_preserved_in_list_block=False`)
- **Questions hitting pre-answer LLM classifier:** `25/25` (100%)
- **v1 strict `websearch_to_tsquery` FTS hits (any chunk):** `0/25`
- **v1 strict FTS hits overlapping expected span:** `0/25`
- **Multi-section questions requiring cross-section retrieval:** `6/25`
- **Confirmed contract defects:** v1 `_resolve_citations` fallback attaches uncited passages; v1 streams before claim checking; backend SSE `conversation.request_id` is `null` when `X-Request-Id` header is omitted; `allow_general_knowledge` & `knowledge_status` are absent.

## Per-Question Pre-Fix Stage Trace (Redacted)

| ID | Category | LLM Router | v1 Strict FTS Hits | Expected Span Hit | Spans | Primary Failure / Gap |
| --- | --- | --- | ---: | --- | ---: | --- |
| Q01 | `simple_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, v1_unbuffered_stream_with_citation_fallback` |
| Q02 | `simple_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, v1_unbuffered_stream_with_citation_fallback` |
| Q03 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q04 | `link_only` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_link_only_guard` |
| Q05 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q06 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q07 | `greeting_prefixed_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, v1_unbuffered_stream_with_citation_fallback` |
| Q08 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q09 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q10 | `empty_slot` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, lossless_parser_drops_blank_list_slot` |
| Q11 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q12 | `paired_lookup` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, v1_unbuffered_stream_with_citation_fallback` |
| Q13 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q14 | `status_check` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_strikethrough_status_metadata` |
| Q15 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q16 | `exhaustive_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q17 | `ordinal_slice` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, v1_unbuffered_stream_with_citation_fallback` |
| Q18 | `prose_comparison` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, v1_unbuffered_stream_with_citation_fallback` |
| Q19 | `adjacent_multi_list` | `yes` | 0 | `no` | 1 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q20 | `set_comparison` | `yes` | 0 | `no` | 2 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q21 | `set_comparison` | `yes` | 0 | `no` | 2 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q22 | `role_attributed_subset` | `yes` | 0 | `no` | 2 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, v1_unbuffered_stream_with_citation_fallback` |
| Q23 | `set_comparison` | `yes` | 0 | `no` | 2 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q24 | `combine_lists` | `yes` | 0 | `no` | 2 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
| Q25 | `multi_section_composite` | `yes` | 0 | `no` | 5 | `pre_answer_llm_router` + `v1_strict_fts_zero_hits, no_complete_section_scan` |
