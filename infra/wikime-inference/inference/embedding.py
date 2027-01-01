"""Qwen3-Embedding formatting, pooling, MRL truncation, and micro-batched inference."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Sequence

from inference.model_loader import (
    EmbeddingModelBundle,
    get_peak_vram_mb,
    reset_peak_vram_stats,
)

if TYPE_CHECKING:
    from config import InferenceSettings


@dataclass
class EmbeddingOutput:
    embeddings: list[list[float]]
    prompt_tokens: int
    peak_vram_mb: float


def format_embedding_input(
    text: str,
    input_type: str,
    instruction: str | None,
    default_instruction: str,
) -> str:
    """Apply Qwen3-Embedding instruction prefix for queries; leave passages raw."""
    if input_type == "query":
        task = (instruction or "").strip() or default_instruction
        return f"Instruct: {task}\nQuery:{text}"
    if input_type == "passage":
        return text
    raise ValueError(f"Unsupported input_type: {input_type}")


def sort_indices_by_length(lengths: Sequence[int]) -> list[int]:
    """Sort indices by descending length so long inputs micro-batch together."""
    return sorted(range(len(lengths)), key=lambda idx: (-lengths[idx], idx))


def last_token_pool(last_hidden_states: Any, attention_mask: Any) -> Any:
    """Pool final non-padding token embedding (fast path for left-padded batches)."""
    left_padding = bool((attention_mask[:, -1].sum() == attention_mask.shape[0]).item())
    if left_padding:
        return last_hidden_states[:, -1]
    sequence_lengths = attention_mask.sum(dim=1) - 1
    batch_size = last_hidden_states.shape[0]
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None and hasattr(last_hidden_states, "device"):
        row_indices = torch_mod.arange(batch_size, device=last_hidden_states.device)
    else:
        row_indices = list(range(batch_size))
    return last_hidden_states[row_indices, sequence_lengths]


def truncate_and_l2_normalize(
    vectors: Sequence[Sequence[float]],
    dimensions: int,
) -> list[list[float]]:
    """Slice embeddings to MRL dimensions and apply post-truncation L2 normalization."""
    if dimensions <= 0:
        raise ValueError("dimensions must be greater than zero.")
    normalized_vectors: list[list[float]] = []
    for row_idx, vec in enumerate(vectors):
        if len(vec) < dimensions:
            raise ValueError(
                f"Vector at index {row_idx} has length {len(vec)}, smaller than requested {dimensions}."
            )
        sliced = [float(v) for v in vec[:dimensions]]
        if not all(math.isfinite(v) for v in sliced):
            raise ValueError(f"Non-finite value detected in embedding at index {row_idx}.")
        norm_sq = sum(v * v for v in sliced)
        if not math.isfinite(norm_sq) or norm_sq <= 0.0:
            raise ValueError(f"Zero-norm embedding detected at index {row_idx}.")
        norm = math.sqrt(norm_sq)
        normalized_vectors.append([v / norm for v in sliced])
    return normalized_vectors


def validate_vectors(vectors: Sequence[Sequence[float]], expected_dim: int) -> None:
    """Verify embeddings are non-empty, right-sized, finite, and non-zero."""
    if not vectors:
        raise ValueError("Embedding output must not be empty.")
    for row_idx, vec in enumerate(vectors):
        if len(vec) != expected_dim:
            raise ValueError(
                f"Embedding at index {row_idx} has dimension {len(vec)}, expected {expected_dim}."
            )
        if not all(math.isfinite(v) for v in vec):
            raise ValueError(f"Non-finite value detected in embedding at index {row_idx}.")
        if sum(v * v for v in vec) <= 0.0:
            raise ValueError(f"All-zero embedding detected at index {row_idx}.")


def run_embedding_inference(
    bundle: EmbeddingModelBundle,
    texts: Sequence[str],
    *,
    input_type: str,
    instruction: str | None,
    dimensions: int,
    truncate: bool,
    cfg: InferenceSettings,
) -> EmbeddingOutput:
    """Run length-sorted micro-batched embedding inference and restore input order."""
    import torch

    formatted = [
        format_embedding_input(t, input_type, instruction, cfg.DEFAULT_EMBED_INSTRUCTION)
        for t in texts
    ]

    lengths: list[int] = []
    for idx, item in enumerate(formatted):
        token_ids = bundle.tokenizer.encode(item, add_special_tokens=True)
        length = len(token_ids)
        if not truncate and length > cfg.MAX_INPUT_LENGTH_TOKENS:
            raise ValueError(
                f"Input at index {idx} exceeds max token length of {cfg.MAX_INPUT_LENGTH_TOKENS}."
            )
        lengths.append(length)

    sorted_indices = sort_indices_by_length(lengths)
    results: list[list[float] | None] = [None] * len(formatted)
    prompt_tokens = 0
    micro_batch = max(1, cfg.EMBED_MICRO_BATCH_SIZE)

    reset_peak_vram_stats()
    with torch.inference_mode():
        for start in range(0, len(sorted_indices), micro_batch):
            batch_indices = sorted_indices[start : start + micro_batch]
            batch_texts = [formatted[i] for i in batch_indices]

            inputs = bundle.tokenizer(
                batch_texts,
                padding=True,
                truncation=True,
                max_length=cfg.MAX_INPUT_LENGTH_TOKENS,
                return_tensors="pt",
            )
            inputs = {k: v.to(bundle.device) for k, v in inputs.items()}
            prompt_tokens += int(inputs["attention_mask"].sum().item())

            outputs = bundle.model(**inputs)
            pooled = last_token_pool(outputs.last_hidden_state, inputs["attention_mask"])
            raw_vectors = pooled.float().cpu().tolist()
            del inputs, outputs, pooled

            processed = truncate_and_l2_normalize(raw_vectors, dimensions)
            validate_vectors(processed, dimensions)
            for orig_idx, vec in zip(batch_indices, processed):
                results[orig_idx] = vec

    final_vectors: list[list[float]] = []
    for idx, vec in enumerate(results):
        if vec is None:
            raise RuntimeError(f"Missing embedding result for index {idx}.")
        final_vectors.append(vec)

    return EmbeddingOutput(
        embeddings=final_vectors,
        prompt_tokens=prompt_tokens,
        peak_vram_mb=get_peak_vram_mb(),
    )
