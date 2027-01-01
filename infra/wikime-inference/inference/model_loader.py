"""Model bundle loading, metadata lookup, VRAM helpers, and lazy init holder."""

from __future__ import annotations

import json
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Generic, TypeVar

if TYPE_CHECKING:
    from config import InferenceSettings

T = TypeVar("T")

QWEN3_RERANK_PREFIX = (
    "<|im_start|>system\n"
    "Judge whether the Document meets the requirements based on the Query and the "
    'Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n'
    "<|im_start|>user\n"
)
QWEN3_RERANK_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"


@dataclass
class EmbeddingModelBundle:
    tokenizer: Any
    model: Any
    model_id: str
    model_version: str
    device: str
    dtype: str


@dataclass
class RerankModelBundle:
    tokenizer: Any
    model: Any
    model_id: str
    model_version: str
    device: str
    dtype: str
    token_yes_id: int
    token_no_id: int
    prefix_tokens: list[int]
    suffix_tokens: list[int]


class LazyBundleHolder(Generic[T]):
    """Thread-safe holder that lazily initializes a model bundle exactly once."""

    def __init__(
        self,
        loader: Callable[[], T] | None = None,
        initial_bundle: T | None = None,
    ) -> None:
        self._loader = loader
        self._bundle = initial_bundle
        self._lock = threading.Lock()

    @property
    def is_loaded(self) -> bool:
        return self._bundle is not None

    def peek(self) -> T | None:
        return self._bundle

    def get_or_load(self) -> T:
        if self._bundle is not None:
            return self._bundle
        with self._lock:
            if self._bundle is not None:
                return self._bundle
            if self._loader is None:
                raise RuntimeError("Model bundle is not loaded and no loader was configured.")
            bundle = self._loader()
            self._bundle = bundle
            return bundle


def read_model_version(
    model_dir: str | Path,
    meta_filename: str = "download_meta.json",
    *,
    model_key: str | None = None,
) -> str:
    """Read pinned Hugging Face revision from download_meta.json, else 'unknown'."""
    base = Path(model_dir)
    candidates = [base / meta_filename, base.parent / meta_filename]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if model_key and isinstance(payload.get(model_key), dict):
            rev = payload[model_key].get("revision")
            if isinstance(rev, str) and rev.strip():
                return rev.strip()
        rev = payload.get("revision")
        if isinstance(rev, str) and rev.strip():
            return rev.strip()
    return "unknown"


def _resolve_torch_dtype(torch_mod: Any, dtype_name: str) -> Any:
    mapping = {
        "bfloat16": torch_mod.bfloat16,
        "float16": torch_mod.float16,
        "float32": torch_mod.float32,
    }
    normalized = dtype_name.strip().lower()
    if normalized not in mapping:
        raise ValueError(f"Unsupported dtype: {dtype_name}")
    return mapping[normalized]


def get_vram_allocated_mb() -> float:
    """Return currently allocated CUDA memory in MiB, or 0.0 if unavailable."""
    torch_mod = sys.modules.get("torch")
    if torch_mod is None or not torch_mod.cuda.is_available():
        return 0.0
    return round(float(torch_mod.cuda.memory_allocated()) / (1024.0 * 1024.0), 2)


def get_peak_vram_mb() -> float:
    """Return peak allocated CUDA memory in MiB, or 0.0 if unavailable."""
    torch_mod = sys.modules.get("torch")
    if torch_mod is None or not torch_mod.cuda.is_available():
        return 0.0
    return round(float(torch_mod.cuda.max_memory_allocated()) / (1024.0 * 1024.0), 2)


def reset_peak_vram_stats() -> None:
    """Reset CUDA peak memory tracker when CUDA is available."""
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None and torch_mod.cuda.is_available():
        torch_mod.cuda.reset_peak_memory_stats()


def clear_cuda_cache() -> None:
    """Release cached CUDA memory blocks when CUDA is available."""
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None and torch_mod.cuda.is_available():
        torch_mod.cuda.empty_cache()


def is_oom_error(exc: BaseException) -> bool:
    """Detect CUDA out-of-memory failures without requiring torch at import time."""
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None:
        oom_cls = getattr(getattr(torch_mod, "cuda", None), "OutOfMemoryError", None)
        if oom_cls is not None and isinstance(exc, oom_cls):
            return True
    return isinstance(exc, RuntimeError) and "out of memory" in str(exc).lower()


def load_embedding_bundle(cfg: InferenceSettings) -> EmbeddingModelBundle:
    """Load Qwen3-Embedding-8B from local volume cache onto CUDA in BF16."""
    import torch
    from transformers import AutoModel, AutoTokenizer

    torch_dtype = _resolve_torch_dtype(torch, cfg.DTYPE)
    device = "cuda" if torch.cuda.is_available() else "cpu"

    tokenizer = AutoTokenizer.from_pretrained(
        cfg.EMBED_MODEL_DIR,
        local_files_only=True,
        padding_side="left",
    )
    if tokenizer.pad_token_id is None and tokenizer.eos_token is not None:
        tokenizer.pad_token = tokenizer.eos_token

    model = AutoModel.from_pretrained(
        cfg.EMBED_MODEL_DIR,
        local_files_only=True,
        torch_dtype=torch_dtype,
        low_cpu_mem_usage=True,
        attn_implementation="sdpa",
    )
    model = model.to(device).eval()

    # Single-token warmup pass so CUDA kernels are initialized before serving traffic.
    with torch.inference_mode():
        warmup_inputs = tokenizer(
            ["warmup"],
            padding=True,
            truncation=True,
            max_length=8,
            return_tensors="pt",
        )
        warmup_inputs = {k: v.to(device) for k, v in warmup_inputs.items()}
        _ = model(**warmup_inputs)
        del warmup_inputs

    model_version = read_model_version(
        cfg.EMBED_MODEL_DIR,
        cfg.DOWNLOAD_META_FILENAME,
        model_key="embed",
    )
    return EmbeddingModelBundle(
        tokenizer=tokenizer,
        model=model,
        model_id=cfg.EMBED_MODEL_ID,
        model_version=model_version,
        device=device,
        dtype=cfg.DTYPE,
    )


def load_rerank_bundle(cfg: InferenceSettings) -> RerankModelBundle:
    """Load Qwen3-Reranker-4B from local volume cache onto CUDA in BF16."""
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    torch_dtype = _resolve_torch_dtype(torch, cfg.DTYPE)
    device = "cuda" if torch.cuda.is_available() else "cpu"

    tokenizer = AutoTokenizer.from_pretrained(
        cfg.RERANK_MODEL_DIR,
        local_files_only=True,
        padding_side="left",
    )
    if tokenizer.pad_token_id is None and tokenizer.eos_token is not None:
        tokenizer.pad_token = tokenizer.eos_token

    model = AutoModelForCausalLM.from_pretrained(
        cfg.RERANK_MODEL_DIR,
        local_files_only=True,
        torch_dtype=torch_dtype,
        low_cpu_mem_usage=True,
        attn_implementation="sdpa",
    )
    model = model.to(device).eval()

    token_yes_id = tokenizer.convert_tokens_to_ids("yes")
    token_no_id = tokenizer.convert_tokens_to_ids("no")
    if not isinstance(token_yes_id, int) or token_yes_id < 0:
        raise RuntimeError("Failed to resolve 'yes' token ID from reranker tokenizer.")
    if not isinstance(token_no_id, int) or token_no_id < 0:
        raise RuntimeError("Failed to resolve 'no' token ID from reranker tokenizer.")
    unk_id = getattr(tokenizer, "unk_token_id", None)
    if unk_id is not None and (token_yes_id == unk_id or token_no_id == unk_id):
        raise RuntimeError("Reranker tokenizer mapped 'yes' or 'no' to unk_token_id.")

    prefix_tokens = tokenizer.encode(QWEN3_RERANK_PREFIX, add_special_tokens=False)
    suffix_tokens = tokenizer.encode(QWEN3_RERANK_SUFFIX, add_special_tokens=False)

    model_version = read_model_version(
        cfg.RERANK_MODEL_DIR,
        cfg.DOWNLOAD_META_FILENAME,
        model_key="rerank",
    )
    return RerankModelBundle(
        tokenizer=tokenizer,
        model=model,
        model_id=cfg.RERANK_MODEL_ID,
        model_version=model_version,
        device=device,
        dtype=cfg.DTYPE,
        token_yes_id=token_yes_id,
        token_no_id=token_no_id,
        prefix_tokens=list(prefix_tokens),
        suffix_tokens=list(suffix_tokens),
    )
