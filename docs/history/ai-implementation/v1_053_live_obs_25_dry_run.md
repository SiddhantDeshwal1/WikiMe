# V1_053 live `obs.md` backend dry run — 2026-12-20

## Scope and private evidence

The run used the unchanged 25 questions in `services/wikime-ai/tests/eval/obs_indirect_25.json`, one fresh authenticated `POST https://wikime.dev/api/v1/chat` conversation per question. It exercised the deployed Caddy, backend, AI dispatcher, v1 retrieval, Cloudflare embedding/reranking, NVIDIA chat, Neon persistence, and Qdrant Cloud. No browser UI was exercised. The exact streamed responses, expected summaries, citations, SSE metadata, and first failing stage for every row are in the local, `0600`, gitignored `docs/knowledge_base/obs_live_25_results.json`. The source remains in the gitignored `docs/knowledge_base/obs.md`. Do not commit or paste either private file into public logs.

## Reusable test identity

- API-only account: `v1-053-obs-eval-20261220@wikime.invalid`, user `dbc594ce-8c57-4226-bbf1-318a62be8f5e`, workspace `0317cd28-1737-4752-a5d0-32eb116aed1f`.
- The account has no password credential or mailbox and `share_testing_data=false`. A host operator can mint a short-lived access token in process with the deployed backend's `create_access_token` and runtime settings, then call the authenticated APIs. Never save or log the token. The account cannot sign in through the browser's password/OTP flow.
- This account now contains one indexed source and 25 conversations. For a clean rerun, use a new isolated account/workspace or remove this account's test content through the product's deletion flow. The source publication is draft `3bb9d739-ea3e-4df9-96bf-ec86b4af7b43`, item `8efc3934-f4f0-48a0-af57-921c49b8d799`, version `6e9b807e-6493-469a-a91b-34f648e25860`.
- Separate empty negative-control account: `v1-053-obs-negative-20261220@wikime.invalid`, user `6efb319a-8197-431e-aa77-f4142bb35e97`, workspace `3540c742-5813-4576-91ee-a47194307a24`. It received 404 for the test memory and conversation, and zero memory-search results.

## Dependency and publication checks

- Public backend `/healthz`, backend `/readyz` (`database=ok`), web `/api/healthz`, and AI `/readyz` (`postgres=ok`, `qdrant=ok`) passed. Redis returned `PONG`.
- Runtime settings: Neon, Qdrant Cloud collection `wikime_memories_cf_bge_m3_1024`, Cloudflare `@cf/baai/bge-m3` embedding and `@cf/baai/bge-reranker-base` reranking, v2 disabled. Synthetic live inference returned one 1024-dimensional embedding and two rerank scores; NVIDIA everyday chat returned HTTP 200 with one choice.
- Product API upload returned 202, reached `AWAITING_REVIEW` with one source and zero conflicts, was confirmed, and reached `INDEXED`. Scoped Neon checks found the indexed version and 58 chunks with point IDs; Qdrant returned all 58 matching user/workspace points.
- All 25 chat requests returned HTTP 200, emitted terminal `done`, and persisted exactly one assistant message matching the streamed answer or `no_answer` state, including citation counts. No transport errors occurred. Median end-to-end request time was 7.37 seconds; maximum was 35.07 seconds. The run emitted 20 citation events.

## Results

The table gives the expected source behavior in brief. Exact visible answers are in the ignored private result file. `Uncited general` means the model may have given useful general advice, but this source-based benchmark did not retrieve the saved note. Several prompts are ambiguous in isolation, so this category is a benchmark failure, not automatically a routing defect.

| ID | Expected source behavior | Route | Citations | Result / first failing stage |
| --- | --- | --- | ---: | --- |
| OBS01 | Two active projects; crossed-out entry marked existing | memory | 1 | Supported |
| OBS02 | Saved personalized internship template | general | 0 | Uncited general; intent routing for this benchmark |
| OBS03 | Saved AI team roles and tools | memory | 4 | Supported |
| OBS04 | Five saved hobby purposes | conversation | 0 | Uncited general; ambiguous prompt routed conversationally |
| OBS05 | AI Engineer skills | memory | 1 | Supported |
| OBS06 | AI vs Agentic AI Engineer lists | memory | 3 | Supported |
| OBS07 | Saved outreach background details | memory | 1 | Supported |
| OBS08 | Five named books | memory | 1 | Partial; answer composition omitted one retrieved book |
| OBS09 | Saved system-design books | general | 0 | Uncited general; intent routing for this benchmark |
| OBS10 | Ten saved one-on-one practices | general | 0 | Uncited general; intent routing for this benchmark |
| OBS11 | Saved backend topics | general | 0 | Uncited general; intent routing for this benchmark |
| OBS12 | Distinct ML Engineer skill list | memory | 1 | Incorrect; reranking selected AI Engineer passages instead |
| OBS13 | Data Engineer skills | memory | 3 | Supported |
| OBS14 | Data Scientist skills | memory | 1 | Supported |
| OBS15 | Generative AI Engineer skills | memory | 1 | Supported |
| OBS16 | MLOps Engineer skills | memory | 1 | Supported |
| OBS17 | Saved AI interview topics | general | 0 | Uncited general; intent routing for this benchmark |
| OBS18 | Eleven saved assistant/business steps | memory | 1 | Supported |
| OBS19 | Complete low-cost startup tool list | memory | 1 | Partial; retrieval selected only the later shorter list |
| OBS20 | Five saved frontend inspiration tools | general | 0 | Uncited general; intent routing for this benchmark |
| OBS21 | Ten saved travel destinations | memory | 0 | False `no_answer`; reranker threshold removed all candidates |
| OBS22 | No match for fixture's synthetic city | memory | 0 | Correct `no_answer`; fixture/source name mismatch |
| OBS23 | Saved website launch checklist | general | 0 | Uncited general; intent routing for this benchmark |
| OBS24 | Six saved open-source/student programs | general | 0 | Uncited general; intent routing for this benchmark |
| OBS25 | No due date for fixture's synthetic project name | memory | 0 | Correct `no_answer`; fixture/source name mismatch |

**Totals:** 10 supported, 2 partial, 1 incorrect, 1 false `no_answer`, 9 uncited general/conversational, and 2 correct `no_answer` caused by synthetic fixture names. Sixteen questions took the memory route, eight general, and one conversation. The exact source supplied for this run names a different city and project from the privacy-scrubbed fixture in OBS22 and OBS25, so these two rows do not measure recall of the real names.

## Stage diagnosis and limits

- A same-query live retriever replay of all 16 memory routes found 20 dense candidates each. Only OBS18 had a lexical hit. OBS12 verified 20 candidates but selected passages 27–29 around the AI Engineer section; the relevant ML Engineer heading is at chunk 31. OBS21 verified 19 candidates and selected zero passages at the configured `0.02` rerank threshold. OBS08's replay included the Best Books passage, so its omission arose during answer composition. OBS19 selected only the later startup-tool list.
- Representative prompt reconstruction using the running AI code showed two messages for OBS02's general route with no evidence, and two for OBS12's grounded route with passages 27–29. The private reconstruction is at `/tmp/v1_053_prompt_trace.json` on the host. It is a replay, not a capture of the original model request.
- The SSE `conversation` event returned `request_id=null` despite a supplied `client_request_id`; the run was correlated by returned conversation ID and persisted messages. Original-request per-stage candidate counts and full model prompt capture are unavailable from current production telemetry. The counts above are a same-query replay, so they must not be presented as the original request's exact counts. Browser rendering remains untested because this API-only account has no browser login.
