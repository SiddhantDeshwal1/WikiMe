"""Qwen3-Reranker ChatML prompt formatting, yes/no logit scoring, and batching."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

from inference.model_loader import (
    RerankModelBundle,
    get_peak_vram_mb,
    reset_peak_vram_stats,
)

if TYPE_CHECKING:
    from config import InferenceSettings


@dataclass
class RerankScoredItem:
    index: int
    document_id: str | None
    raw_score: float
    probability: float


@dataclass
class RerankOutput:
    results: list[RerankScoredItem]
    prompt_tokens: int
    peak_vram_mb: float


def sigmoid_clamped(score: float, *, limit: float = 60.0) -> float:
    """Numerically stable sigmoid clamped to [-limit, limit]."""
    if not math.isfinite(score):
        raise ValueError("Score must be finite.")
    clamped = max(-limit, min(limit, float(score)))
    if clamped >= 0.0:
        return 1.0 / (1.0 + math.exp(-clamped))
    exp_val = math.exp(clamped)
    return exp_val / (1.0 + exp_val)


def format_rerank_prompt(
    query: str,
    document: str,
    instruction: str | None,
    default_instruction: str,
) -> str:
    """Build the Qwen3-Reranker user block placed between ChatML prefix and suffix."""
    task = (instruction or "").strip() or default_instruction
    return f"<Instruct>: {task}\n<Query>: {query}\n<Document>: {document}"


def compute_rerank_scores(
    logits_yes: Sequence[float],
    logits_no: Sequence[float],
) -> list[tuple[float, float]]:
    """Compute (raw_score = z_yes - z_no, probability = sigmoid(raw_score))."""
    if len(logits_yes) != len(logits_no):
        raise ValueError("logits_yes and logits_no must have the same length.")
    scored: list[tuple[float, float]] = []
    for zy, zn in zip(logits_yes, logits_no):
        zy_f = float(zy)
        zn_f = float(zn)
        if not (math.isfinite(zy_f) and math.isfinite(zn_f)):
            raise ValueError("Non-finite logit encountered during reranking.")
        raw_score = zy_f - zn_f
        probability = sigmoid_clamped(raw_score)
        scored.append((raw_score, probability))
    return scored


def sort_rerank_results(
    items: Sequence[RerankScoredItem],
    top_n: int | None = None,
) -> list[RerankScoredItem]:
    """Sort candidates by raw_score descending, breaking ties by ascending index."""
    ordered = sorted(items, key=lambda item: (-item.raw_score, item.index))
    if top_n is not None:
        return ordered[:top_n]
    return ordered


def _left_pad_batch(
    sequences: Sequence[list[int]],
    pad_token_id: int,
) -> tuple[list[list[int]], list[list[int]]]:
    max_len = max(len(seq) for seq in sequences)
    padded_ids: list[list[int]] = []
    attention_masks: list[list[int]] = []
    for seq in sequences:
        pad_len = max_len - len(seq)
        padded_ids.append(([pad_token_id] * pad_len) + seq)
        attention_masks.append(([0] * pad_len) + ([1] * len(seq)))
    return padded_ids, attention_masks


def run_rerank_inference(
    bundle: RerankModelBundle,
    query: str,
    documents: Sequence[tuple[str | None, str]],
    *,
    instruction: str | None,
    top_n: int | None,
    truncate: bool,
    cfg: InferenceSettings,
) -> RerankOutput:
    """Run length-sorted micro-batched Qwen3-Reranker yes/no logit-diff scoring."""
    import torch

    max_content_len = (
        cfg.MAX_INPUT_LENGTH_TOKENS - len(bundle.prefix_tokens) - len(bundle.suffix_tokens)
    )
    if max_content_len <= 0:
        raise RuntimeError("MAX_INPUT_LENGTH_TOKENS is too small for the rerank prompt template.")

    tokenized_seqs: list[list[int]] = []
    for idx, (_, doc_text) in enumerate(documents):
        content = format_rerank_prompt(query, doc_text, instruction, cfg.DEFAULT_RERANK_INSTRUCTION)
        content_ids = bundle.tokenizer.encode(content, add_special_tokens=False)
        if not truncate and len(content_ids) > max_content_len:
            raise ValueError(
                f"Query+document at index {idx} exceeds max token length of "
                f"{cfg.MAX_INPUT_LENGTH_TOKENS}."
            )
        content_ids = content_ids[:max_content_len]
        tokenized_seqs.append(bundle.prefix_tokens + content_ids + bundle.suffix_tokens)

    sorted_indices = sorted(
        range(len(tokenized_seqs)),
        key=lambda idx: (-len(tokenized_seqs[idx]), idx),
    )

    pad_token_id = bundle.tokenizer.pad_token_id
    if pad_token_id is None:
        pad_token_id = bundle.tokenizer.eos_token_id if bundle.tokenizer.eos_token_id is not None else 0

    scored_items: list[RerankScoredItem] = []
    prompt_tokens = 0
    micro_batch = max(1, cfg.RERANK_MICRO_BATCH_SIZE)

    reset_peak_vram_stats()
    with torch.inference_mode():
        for start in range(0, len(sorted_indices), micro_batch):
            batch_indices = sorted_indices[start : start + micro_batch]
            batch_seqs = [tokenized_seqs[i] for i in batch_indices]
            prompt_tokens += sum(len(seq) for seq in batch_seqs)

            padded_ids, attention_masks = _left_pad_batch(batch_seqs, int(pad_token_id))
            input_ids = torch.tensor(padded_ids, dtype=torch.long, device=bundle.device)
            attention_mask = torch.tensor(attention_masks, dtype=torch.long, device=bundle.device)

            outputs = bundle.model(input_ids=input_ids, attention_mask=attention_mask)
            last_logits = outputs.logits[:, -1, :]
            yes_logits = last_logits[:, bundle.token_yes_id].float().cpu().tolist()
            no_logits = last_logits[:, bundle.token_no_id].float().cpu().tolist()
            del input_ids, attention_mask, outputs, last_logits

            scores = compute_rerank_scores(yes_logits, no_logits)
            for orig_idx, (raw_score, probability) in zip(batch_indices, scores):
                doc_id, _ = documents[orig_idx]
                scored_items.append(
                    RerankScoredItem(
                        index=orig_idx,
                        document_id=doc_id,
                        raw_score=raw_score,
                        probability=probability,
                    )
                )

    ordered = sort_rerank_results(scored_items, top_n=top_n)
    return RerankOutput(
        results=ordered,
        prompt_tokens=prompt_tokens,
        peak_vram_mb=get_peak_vram_mb(),
    )
