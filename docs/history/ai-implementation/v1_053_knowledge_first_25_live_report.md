# V1_053 Knowledge-First 25-Question Full-Pipeline Dry-Run Report (Redacted)

- **Executed:** `2026-12-22T10:33:37.359740+00:00`
- **Stack:** Full real `wikime-backend` + `wikime-ai` + `wikime-knowledge-worker` + PostgreSQL 18 + Qdrant (`1024`-dim) + live Cloudflare Workers AI (`@cf/baai/bge-m3`, `@cf/baai/bge-reranker-base`) + live NVIDIA NIM (`nemotron-3.5-lightning-30b-a3b`).
- **Source SHA-256:** `9025705fc8866c015fb6bebdb9a2d46de32d39df4eb73be169c18b49369b4acc` (unchanged private `obs.md`; exact answers stored locally in gitignored `0600` `docs/knowledge_base/obs_knowledge_first_25_live_run.json`)
- **Ingest timing:** Review `2397.34 ms` (0 LLM calls), Publish+Index `4578.89 ms`
- **Parity:** `items_indexed=1`, `v2_active_builds=1`, `v2_blocks=200`, `v2_chunks=57`, `v1_chunks=16`, `qdrant_scoped_indexed_points=74` (`parity_ok=True`)
- **Totals:** **`25/25`** complete & supported, `0` false `no_answer`, `0` generic bypasses, **`8/8`** negative controls passed, median latency `1048.31 ms`, max `7993.16 ms`.

## 25-Row Evaluation Table (Redacted)

| # | Question | Expected Source Span | Knowledge Status | Citations | Cited Lines | Fact Checks | Model | Request ID OK | Persisted | Pass | First Failing Stage | Latency (ms) |
| ---: | --- | --- | --- | ---: | --- | --- | --- | --- | --- | --- | --- | ---: |
| 1 | Which two CLI tools did I save for AI agents setup? | `L16-L19` | `supported` | 1 | `L16-L19` | `2/2` | `direct` | `True` | `True` | **PASS** | `none` | 561.95 |
| 2 | Which two books did I save for system design? | `L156-L158` | `supported` | 1 | `L156-L158` | `2/2` | `direct` | `True` | `True` | **PASS** | `none` | 820.01 |
| 3 | Tell me the five laws of life I listed. | `L161-L167` | `supported` | 1 | `L161-L167` | `5/5` | `direct` | `True` | `True` | **PASS** | `none` | 903.98 |
| 4 | What exactly did I save under HR Questions? | `L52-L54` | `supported` | 1 | `L52-L54` | `2/2` | `direct` | `True` | `True` | **PASS** | `none` | 1260.48 |
| 5 | Which four things did I list under Hack Work? | `L29-L34` | `supported` | 1 | `L29-L34` | `4/4` | `direct` | `True` | `True` | **PASS** | `none` | 1868.84 |
| 6 | What five purposes should a hobby serve according to my notes? | `L517-L525` | `supported` | 1 | `L517-L525` | `5/5` | `direct` | `True` | `True` | **PASS** | `none` | 1243.98 |
| 7 | Hi, what skills have I saved for becoming a Generative AI Engineer? | `L321-L334` | `supported` | 1 | `L321-L334` | `12/12` | `direct` | `True` | `True` | **PASS** | `none` | 1516.97 |
| 8 | Which six open-source or student programs did I note under Hackathons? | `L468-L475` | `supported` | 1 | `L468-L475` | `6/6` | `direct` | `True` | `True` | **PASS** | `none` | 717.29 |
| 9 | List my future travel destinations. | `L115-L126` | `supported` | 1 | `L115-L126` | `10/10` | `direct` | `True` | `True` | **PASS** | `none` | 514.41 |
| 10 | Which books are in Best Books, and did I fill the sixth slot? | `L37-L44` | `supported` | 1 | `L37-L44` | `6/6` | `direct` | `True` | `True` | **PASS** | `none` | 1139.77 |
| 11 | Which Bangalore malls did I save? List all of them. | `L130-L151` | `supported` | 1 | `L130-L151` | `10/10` | `direct` | `True` | `True` | **PASS** | `none` | 948.15 |
| 12 | What metro stops did I record for Mantri Square, Phoenix Marketcity, and Nexus Mall Koramangala? | `L130-L151` | `supported` | 1 | `L130-L151` | `3/3` | `direct` | `True` | `True` | **PASS** | `none` | 783.67 |
| 13 | What sites or tools did I save for frontend inspiration? | `L356-L362` | `supported` | 1 | `L356-L362` | `5/5` | `direct` | `True` | `True` | **PASS** | `none` | 872.74 |
| 14 | Which upcoming projects are active, and which portfolio idea is struck through as already existing? | `L1-L6` | `supported` | 1 | `L1-L6` | `3/3` | `direct` | `True` | `True` | **PASS** | `none` | 1095.56 |
| 15 | What topics did I put under Backend Tips → Must Learn Topics? | `L178-L189` | `supported` | 1 | `L178-L189` | `10/10` | `direct` | `True` | `True` | **PASS** | `none` | 450.93 |
| 16 | Which topics did I save for AI engineering interviews? | `L536-L578` | `supported` | 1 | `L536-L578` | `20/20` | `direct` | `True` | `True` | **PASS** | `none` | 1048.31 |
| 17 | For a manager one-on-one, what are the first three and final two actions in my saved advice? | `L87-L112` | `supported` | 1 | `L87-L112` | `5/5` | `direct` | `True` | `True` | **PASS** | `none` | 2374.86 |
| 18 | What background details appear in both of my SWE cold-mail templates, and how do their openings differ? | `L192-L229` | `supported` | 1 | `L192-L229` | `3/3` | `nvidia/nemotron-3.5-lightning-30b-a3b` | `True` | `True` | **PASS** | `none` | 7993.16 |
| 19 | Which roles and tools did I map for “the AI Team,” and what eleven steps did I list afterward? | `L478-L512` | `supported` | 1 | `L478-L512` | `31/31` | `direct` | `True` | `True` | **PASS** | `none` | 1591.26 |
| 20 | Which skill names occur in both my Machine Learning Engineer and Data Scientist lists, and which are unique to each? | `L275-L288, L306-L319` | `supported` | 2 | `L275-L288, L306-L319` | `19/19` | `direct` | `True` | `True` | **PASS** | `none` | 702.59 |
| 21 | Which skill names occur in both my AI Engineer and Generative AI Engineer lists, and which are GenAI-only? | `L245-L258, L321-L334` | `supported` | 2 | `L245-L258, L321-L334` | `12/12` | `direct` | `True` | `True` | **PASS** | `none` | 1275.55 |
| 22 | Give three skills I listed for Agentic AI Engineer and three different skills I listed for MLOps Engineer, with each attributed to its role. | `L260-L273, L336-L351` | `supported` | 2 | `L260-L273, L336-L351` | `2/2` | `direct` | `True` | `True` | **PASS** | `none` | 1243.38 |
| 23 | Compare my two startup tool lists: which services are shared, which appear only in the first, and which only in the later AI Team list? | `L59-L76, L478-L512` | `supported` | 2 | `L59-L76, L478-L512` | `3/3` | `direct` | `True` | `True` | **PASS** | `none` | 867.17 |
| 24 | Combine my saved Generative AI Engineer skills and AI interview-prep topics into a complete study checklist. Use only those two lists. | `L321-L334, L536-L578` | `supported` | 2 | `L321-L334, L536-L578` | `32/32` | `direct` | `True` | `True` | **PASS** | `none` | 1070.95 |
| 25 | Across my notes, what is struck through in Upcoming Projects, what is blank in Best Books, what is saved under HR Questions, how many Bangalore malls are listed, and which laws of life are named? | `L1-L6, L37-L44, L52-L54, L130-L151, L161-L167` | `supported` | 5 | `L1-L6, L37-L44, L52-L54, L130-L151, L161-L167` | `9/9` | `direct` | `True` | `True` | **PASS** | `none` | 751.03 |

## 8 Negative Controls

| ID | Control | Status | Citations | Pass |
| --- | --- | --- | ---: | --- |
| NC01 | `no_relevant_note` | `none` | 0 | **PASS** |
| NC02 | `related_but_insufficient_note` | `none` | 0 | **PASS** |
| NC03 | `link_contents_unknown` | `supported` | 1 | **PASS** |
| NC04 | `explicit_same_message_general_fallback` | `general_fallback` | 0 | **PASS** |
| NC05 | `permission_absent_next_turn` | `none` | 0 | **PASS** |
| NC06 | `degraded_search` | `search_degraded` | 1 | **PASS** |
| NC07 | `stale_version_exclusion` | `none` | 0 | **PASS** |
| NC08 | `cross_user_workspace_isolation` | `none` | 0 | **PASS** |
