# WikiMe Modal Inference (`wikime-inference`)

Hosts two independent scale-to-zero GPU workers on Modal (1.0+ API, `gpu=["A10G", "L4"]`):

- **`EmbedWorker`**: `Qwen/Qwen3-Embedding-8B` (BF16, 4 vCPU, 24 GiB RAM, `max_inputs=1`, `scaledown_window=5s`, `timeout=180s`, secret `wikime-embed-api`). Returns MRL-truncated (default `1024`, bounds `32..4096`) post-truncation L2-normalized vectors.
- **`RerankWorker`**: `Qwen/Qwen3-Reranker-4B` (BF16, 2 vCPU, 16 GiB RAM, `max_inputs=1`, `scaledown_window=5s`, `timeout=180s`, secret `wikime-rerank-api`). Uses the ChatML `yes`/`no` logit-difference template (`yes_no_logit_diff_v1`), returns both `raw_score` and `probability`, caps candidates at `50`, and exposes authenticated `POST /warm` to initialize the model without dummy reranking.

Both workers mount the shared Modal Volume v2 `wikime-model-cache` read-only at runtime after a CPU-only download job pins exact Hugging Face commit SHAs into `download_meta.json`.

### Verified Live Deployment Facts

| Item | Verified Value |
| --- | --- |
| `EmbedWorker.serve` URL | `https://siddhantdeshwalwork--wikime-inference-embedworker-serve.us-east.modal.run` |
| `RerankWorker.serve` URL | `https://siddhantdeshwalwork--wikime-inference-rerankworker-serve.us-east.modal.run` |
| Pinned `Qwen/Qwen3-Embedding-8B` SHA | `1d8ad4ca9b3dd8059ad90a75d4983776a23d44af` |
| Pinned `Qwen/Qwen3-Reranker-4B` SHA | `22e683669bc0f0bd69640a1354a6d0aebcfeede5` |
| GPU scheduling | `gpu=["A10G", "L4"]` (`L4`/`T4` timed out in scheduling; `A10G` booted in `<5s`) |
| Measured VRAM | `14,442.3 MiB` embed / `7,733.5 MiB` rerank |
| Measured cold start | `25.5s` embed `/healthz` |
| Builder version pin | `MODAL_IMAGE_BUILDER_VERSION=2025.06` (required with Modal `1.2.6` / Python `3.9` on laptop) |

---

## Operator Laptop Setup (Arch Linux)

Run all Modal commands from your operator laptop (never on `alpha-home-01`).

### 1. Create an isolated venv and install Modal

```bash
cd infra/wikime-inference
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install modal fastapi pydantic pydantic-settings httpx pytest
```

### 2. Authenticate Modal CLI

```bash
modal setup
```

### 3. Create Volume v2 `wikime-model-cache`

```bash
modal volume create wikime-model-cache --version 2
```

*(Note: `modal_app.py` also specifies `create_if_missing=True, version=2`.)*

### 4. Create separate Modal Secrets (no plaintext in shell history or git)

Generate two distinct high-entropy keys (`>=32` characters) and pass them directly to Modal via environment variables in a subshell:

```bash
(
  set +x
  EMBED_KEY="$(openssl rand -hex 32)"
  RERANK_KEY="$(openssl rand -hex 32)"
  modal secret create wikime-embed-api EMBEDDING_API_KEY="$EMBED_KEY"
  modal secret create wikime-rerank-api RERANK_API_KEY="$RERANK_KEY"
  echo "Store these same values in OCI Vault alpha-vault-01 per docs/authentication/runbooks/add-secret.md."
  unset EMBED_KEY RERANK_KEY
)
```

Never commit, log, or paste those values into Markdown or chat.

### 5. Download and pin models on CPU only

Run the lightweight CPU-only downloader (`cpu=2, memory=4096`, no GPU billed):

```bash
cd infra/wikime-inference
modal run modal_app.py::download_models
```

Optional: pin explicit Hugging Face commit SHAs:

```bash
modal run modal_app.py::download_models \
  --embed-revision <commit-sha> \
  --rerank-revision <commit-sha>
```

Confirm the cached weights and commit SHAs:

```bash
modal volume ls wikime-model-cache /models
modal volume get wikime-model-cache /models/download_meta.json -
```

### 6. Deploy `wikime-inference`

```bash
cd infra/wikime-inference
modal deploy modal_app.py
```

Record the two generated HTTPS base URLs printed by Modal:

- `EmbedWorker.serve`: `https://<workspace>--wikime-inference-embedworker-serve.modal.run`
- `RerankWorker.serve`: `https://<workspace>--wikime-inference-rerankworker-serve.modal.run`

### 7. Run local contract unit tests

```bash
cd infra/wikime-inference
python -m unittest discover -s tests -p "test_api_contracts.py" -v
```

### 8. Run live smoke validation

Read secrets interactively without echoing them or putting them in CLI arguments:

```bash
export EMBED_URL="https://<workspace>--wikime-inference-embedworker-serve.modal.run"
export RERANK_URL="https://<workspace>--wikime-inference-rerankworker-serve.modal.run"
read -rs -p "EMBEDDING_API_KEY: " EMBEDDING_API_KEY; echo
read -rs -p "RERANK_API_KEY: " RERANK_API_KEY; echo
export EMBEDDING_API_KEY RERANK_API_KEY

# Full check including post-idle cold-start determinism
CHECK_POST_IDLE=1 IDLE_WAIT_SECONDS=15 python3 tests/test_smoke_modal.py

unset EMBEDDING_API_KEY RERANK_API_KEY
```

---

## Monitoring Cold/Warm Latency, VRAM & Billing

- **App logs & structured metrics** (no prompt text or auth headers are ever logged):
  ```bash
  modal app logs wikime-inference
  ```
  Each request emits JSON containing `request_id`, `endpoint`, `batch_size`, `token_count`, `latency_ms`, `peak_vram_mb`, and `status`.
- **Container scale-to-zero check**:
  ```bash
  modal container list
  ```
  With `min_containers=0` and `scaledown_window=5`, idle workers should drop back to `0` containers shortly after requests finish.
- **Billing & GPU usage**:
  Open the Modal web dashboard -> **Usage / Billing** and filter by app `wikime-inference` to verify:
  - `download_models` ran on CPU only.
  - `EmbedWorker` and `RerankWorker` bill `A10G`/`L4` GPU seconds strictly during cold start + request handling + 5s scaledown window.
  - No stray idle containers remain running.
