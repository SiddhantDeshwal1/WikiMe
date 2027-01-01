"""Modal 1.0+ deployment for WikiMe Qwen3 embedding and reranking workers."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import modal

_BASE_DIR = Path(__file__).resolve().parent
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

app = modal.App("wikime-inference")
model_cache = modal.Volume.from_name("wikime-model-cache", create_if_missing=True, version=2)
embed_secret = modal.Secret.from_name("wikime-embed-api")
rerank_secret = modal.Secret.from_name("wikime-rerank-api")

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install_from_requirements(str(_BASE_DIR / "requirements.txt"))
    .add_local_python_source("config", "api", "inference")
)


@app.function(
    image=image,
    cpu=2,
    memory=4096,
    timeout=1800,
    volumes={"/cache": model_cache},
)
def download_models(
    embed_revision: Optional[str] = None,
    rerank_revision: Optional[str] = None,
) -> dict[str, dict[str, str]]:
    """CPU-only downloader that pins exact Hugging Face commit SHAs into Volume v2."""
    from huggingface_hub import HfApi, snapshot_download

    from config import InferenceSettings

    cfg = InferenceSettings()
    api = HfApi()
    downloaded_at = datetime.now(timezone.utc).isoformat()
    targets = [
        ("embed", cfg.EMBED_MODEL_ID, cfg.EMBED_MODEL_DIR, embed_revision),
        ("rerank", cfg.RERANK_MODEL_ID, cfg.RERANK_MODEL_DIR, rerank_revision),
    ]

    summary: dict[str, dict[str, str]] = {}
    for key, repo_id, local_dir_str, requested_rev in targets:
        local_dir = Path(local_dir_str)
        local_dir.mkdir(parents=True, exist_ok=True)
        info = api.model_info(repo_id, revision=requested_rev)
        pinned_sha = info.sha
        if not pinned_sha:
            raise RuntimeError(f"Failed to resolve commit SHA for {repo_id}.")

        snapshot_download(
            repo_id=repo_id,
            revision=pinned_sha,
            local_dir=str(local_dir),
            ignore_patterns=["*.msgpack", "*.h5", "*.ot"],
        )

        record = {
            "model_id": repo_id,
            "revision": pinned_sha,
            "downloaded_at": downloaded_at,
        }
        (local_dir / cfg.DOWNLOAD_META_FILENAME).write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        summary[key] = record

    root_meta = Path(cfg.MODEL_CACHE_ROOT) / cfg.DOWNLOAD_META_FILENAME
    root_meta.parent.mkdir(parents=True, exist_ok=True)
    root_meta.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    model_cache.commit()
    return summary


@app.cls(
    image=image,
    gpu=["A10G", "L4"],
    cpu=4.0,
    memory=24576,
    min_containers=0,
    max_containers=1,
    scaledown_window=5,
    timeout=180,
    volumes={"/cache": model_cache},
    secrets=[embed_secret],
)
@modal.concurrent(max_inputs=1)
class EmbedWorker:
    """Dedicated L4 worker serving Qwen3-Embedding-8B in BF16."""

    @modal.enter()
    def load(self) -> None:
        from config import InferenceSettings
        from inference.model_loader import LazyBundleHolder, load_embedding_bundle

        model_cache.reload()
        self._cfg = InferenceSettings()
        self._holder = LazyBundleHolder(loader=lambda: load_embedding_bundle(self._cfg))
        self._holder.get_or_load()

    @modal.asgi_app()
    def serve(self):
        from api.embed_routes import create_embed_app

        return create_embed_app(self._cfg, self._holder)


@app.cls(
    image=image,
    gpu=["A10G", "L4"],
    cpu=2.0,
    memory=16384,
    min_containers=0,
    max_containers=1,
    scaledown_window=5,
    timeout=180,
    volumes={"/cache": model_cache},
    secrets=[rerank_secret],
)
@modal.concurrent(max_inputs=1)
class RerankWorker:
    """Dedicated L4 worker serving Qwen3-Reranker-4B in BF16."""

    @modal.enter()
    def load(self) -> None:
        from config import InferenceSettings
        from inference.model_loader import LazyBundleHolder, load_rerank_bundle

        model_cache.reload()
        self._cfg = InferenceSettings()
        self._holder = LazyBundleHolder(loader=lambda: load_rerank_bundle(self._cfg))
        self._holder.get_or_load()

    @modal.asgi_app()
    def serve(self):
        from api.rerank_routes import create_rerank_app

        return create_rerank_app(self._cfg, self._holder)
