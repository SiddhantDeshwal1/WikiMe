# V1_053 — Live Model Selection Matrix (2026-12-20)

Probed every chat/reasoning/embedding candidate from the updated NVIDIA Build catalog against `/v1/models` and real `/v1/chat/completions` or `/v1/embeddings` inference requests (no secrets logged).

## Selected Top 3 working models (already aligned with `config.py` & `infra/ansible/group_vars/all/main.yml`)

| Rank / Role | Model ID | Live status | Latency | Reason selected |
| --- | --- | --- | ---: | --- |
| **1. High-tier Reasoning / Thinking / Structure / Conflict / Answer / Verify** | `nvidia/nemotron-3.5-super-vl-120b-a12b` | **HTTP 200** | `464–483 ms` (`760 ms` w/ thinking) | Strongest healthy model on account; clean JSON with `enable_thinking=False` and real thinking mode with `enable_thinking=True`. |
| **2. Fast Intent Routing / Everyday Chat** | `nvidia/nemotron-3.5-lightning-30b-a3b` | **HTTP 200** | **`393 ms`** | Fastest healthy model; clean JSON; already validated at **`28/29 = 96.55%`** live routing accuracy (`v1_053_phase2_routing.json`). |
| **3. Omni-modal Voice / ASR** | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | **HTTP 200** | `557 ms` | Healthy audio-capable model supporting `POST /internal/v1/audio/transcribe`. |

*Verified healthy backup:* `poolside/laguna-xs-2.1` (HTTP `200`, `439–488 ms`, clean JSON without thinking overhead). Not substituted because `nemotron-3.5-lightning-30b-a3b` is faster (`393 ms`) and already benchmarked on WikiMe's intent corpus.

## Rejected / unavailable catalog models

| Model ID | Probe result | Latency | Reason rejected |
| --- | --- | ---: | --- |
| `nvidia/nemotron-3-ultra-550b-a55b` | HTTP `400 DEGRADED function cannot be invoked` | `41–98 ms` | Down upstream (`948fe171-ce7a-4332-8bc0-5e14e90259f9`), both `enable_thinking=True/False`. |
| `moonshotai/kimi-k3.1-pro` | `ReadTimeout` | `18,019 ms` | Timed out at 18s. |
| `stepfun-ai/step-5-preview` | `ReadTimeout` | `18,067 ms` | Timed out at 18s. |
| `minimaxai/minimax-m3.1-flash` | `ReadTimeout` | `18,019 ms` | Timed out at 18s. |
| `z-ai/glm-5.3-flash` | `ReadTimeout` | `18,075 ms` | Timed out at 18s (`z-ai/glm-5-3-flash` returned HTTP `404`). |
| `thinkingmachines/inkling-2-mini` | `ReadTimeout` | `18,019 ms` | Timed out at 18s. |
| `thinkingmachines/inkling-2-small` | HTTP `200` (`content=None`, reasoning) | `6,458 ms` | ~14× slower than `super-vl-120b-a12b`. |
| `nvidia/nemotron-3.5-bolt-e4b` | `ReadTimeout` | `15,016 ms` | Timed out at 15s. |
| `nvidia/nemotron-3.5-decision-8b` | HTTP `404` on `/chat/completions` | `186 ms` | Not a chat completions endpoint. |

## Embedding & reranking gap (unchanged by catalog)

The updated catalog contains **no embedding models and no rerank models**. Keeping `EMBEDDING_MODEL=nvidia/nemotron-3.5-embed-1b` (`2048`-dim) and `RERANK_MODEL=nvidia/nemotron-3.5-rerank-1b` intact prevents corrupting `wikime_memories_v1_2048` (`61` points on Qdrant Cloud). Until retrieval endpoints recover or a replacement embedding/rerank provider is selected, the Recovery P2 FTS-only safe fallback handles outages without timing out.

## Note on `alpha-home-01` host env drift

On `alpha-home-01`, `INTENT_CLASSIFIER_MODEL`, `EVERYDAY_MODEL`, and `REASONING_MODEL` printed `UNSET` inside `wikime-ai` (falling back safely to `config.py` defaults). Re-rendering `/opt/wikime/env/prod.env` from `infra/ansible/playbooks/templates/prod.env.j2` will explicitly pin all 3 models on the host.
