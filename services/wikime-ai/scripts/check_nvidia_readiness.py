#!/usr/bin/env python3
"""Readiness probe across all active NVIDIA NIM model roles without exposing secrets."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

# Ensure services/wikime-ai is importable regardless of current working directory
_SERVICE_ROOT = Path(__file__).resolve().parent.parent
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.chunking.tokenizer import PinnedLosslessTokenizer  # noqa: E402
from app.config import Settings  # noqa: E402
from app.nvidia import (  # noqa: E402
    NvidiaModelProvider,
    ProviderReadinessProbeResult,
    RerankResult,
)

_STRUCTURED_PROBE_MAX_TOKENS = 64
_ANSWER_PROBE_MAX_TOKENS = 48
_EMBEDDING_MAX_BATCH_SIZE = 32

_EN_STRUCTURED_PROMPT = (
    "WikiMe readiness check (English): return JSON with ok=true and language='en'."
)
_HI_STRUCTURED_PROMPT = (
    "WikiMe readiness check (Hinglish): Kal subah 10 baje प्रोजेक्ट समीक्षा "
    "meeting hai. Return JSON with ok=true and language='hi-en'."
)
_EN_ANSWER_PROMPT = "Reply concisely in English with the word: ready."
_HI_ANSWER_PROMPT = (
    "Hinglish mein short reply do: WikiMe तैयारी जांच (readiness check) ready hai."
)
_PASSAGE_PROBES = [
    "WikiMe stores personal notes and structured memories.",
    "कल सुबह 10 बजे project review meeting है।",
]
_QUERY_PROBES = [
    "When is the project review meeting?",
    "Project review meeting kab hai और kya agenda hai?",
]
_EN_RERANK_QUERY = "What is WikiMe?"
_EN_RERANK_PASSAGES = [
    "WikiMe is a personal second-brain knowledge base.",
    "Bananas are a tropical fruit.",
]
_HI_RERANK_QUERY = "Project review meeting kab hai?"
_HI_RERANK_PASSAGES = [
    "कल सुबह 10 बजे project review meeting है।",
    "Aaj mausam bahut accha hai aur barish ho rahi hai.",
]
_TOKENIZER_ROUNDTRIP_SAMPLES = [
    "WikiMe stores personal notes.",
    "नमस्ते दुनिया, यह हिंदी परीक्षण है।",
    "Kal meeting 10am pe hai — notes share karo 🚀",
]


class _ChatProbeOutput(BaseModel):
    ok: bool
    language: str


class RoleReadinessProbeResult(ProviderReadinessProbeResult):
    """Per-role readiness outcome with measured capability metadata."""

    capabilities: dict[str, Any] = Field(default_factory=dict)


def resolve_configured_roles(s: Settings) -> list[tuple[str, str]]:
    """Resolve configured model roles without falling back to unapproved defaults."""
    query_model = str(getattr(s, "QUERY_MODEL", "") or "").strip() or s.ANSWER_MODEL
    verify_model = str(getattr(s, "VERIFY_MODEL", "") or "").strip() or s.ANSWER_MODEL
    return [
        ("STRUCTURE_MODEL", s.STRUCTURE_MODEL),
        ("CONFLICT_MODEL", s.CONFLICT_MODEL),
        ("QUERY_MODEL", query_model),
        ("VERIFY_MODEL", verify_model),
        ("ANSWER_MODEL", s.ANSWER_MODEL),
        ("INTENT_CLASSIFIER_MODEL", s.INTENT_CLASSIFIER_MODEL),
        ("EVERYDAY_MODEL", s.EVERYDAY_MODEL),
        ("REASONING_MODEL", s.REASONING_MODEL),
        ("EMBEDDING_MODEL", s.EMBEDDING_MODEL),
        ("RERANK_MODEL", s.RERANK_MODEL),
    ]


def _classify_rerank_score_format(results: Sequence[RerankResult]) -> str:
    """Distinguish raw logits from [0, 1] probability scores."""
    kinds = {getattr(item, "raw_score_kind", None) for item in results}
    if kinds == {"probability"}:
        return "score"
    for item in results:
        if (
            item.raw_score < 0.0
            or item.raw_score > 1.0
            or abs(item.score - item.raw_score) > 1e-6
        ):
            return "logit"
    return "score"


def _evaluate_tokenizer(tokenizer: PinnedLosslessTokenizer) -> dict[str, Any]:
    roundtrip_ok = all(
        "".join(tokenizer.split_text_lossless(sample, 4)) == sample
        for sample in _TOKENIZER_ROUNDTRIP_SAMPLES
    )
    status = tokenizer.asset_status
    return {
        "version": tokenizer.version,
        "backend": tokenizer.backend,
        "using_fallback": tokenizer.using_fallback,
        "cache_verified": status.verified,
        "cache_path": status.cache_path,
        "sha256": status.sha256,
        "expected_sha256": status.expected_sha256,
        "error": status.error,
        "lossless_roundtrip_ok": roundtrip_ok,
    }


async def _probe_structured_role(
    provider: Any,
    *,
    role: str,
    model: str,
    tokenizer: PinnedLosslessTokenizer,
    safe_input_budget: int,
) -> RoleReadinessProbeResult:
    started = time.perf_counter()
    en_messages = [{"role": "user", "content": _EN_STRUCTURED_PROMPT}]
    hi_messages = [{"role": "user", "content": _HI_STRUCTURED_PROMPT}]
    schema_tokens = tokenizer.estimate_schema_tokens(_ChatProbeOutput)
    en_payload_tokens = tokenizer.estimate_payload_tokens(
        en_messages,
        schema_tokens=schema_tokens,
        output_reserve=_STRUCTURED_PROBE_MAX_TOKENS,
    )
    hi_payload_tokens = tokenizer.estimate_payload_tokens(
        hi_messages,
        schema_tokens=schema_tokens,
        output_reserve=_STRUCTURED_PROBE_MAX_TOKENS,
    )
    base_caps: dict[str, Any] = {
        "probe_type": "structured_json",
        "json_schema_supported": False,
        "enable_thinking": False,
        "scripts_tested": ["en", "hi-en"],
        "schema_tokens": schema_tokens,
        "max_output_tokens": _STRUCTURED_PROBE_MAX_TOKENS,
        "measured_payload_tokens": {
            "en": en_payload_tokens,
            "hi-en": hi_payload_tokens,
        },
        "safe_input_token_budget": safe_input_budget,
        "fallback_attempted": False,
        "tokenizer_version": tokenizer.version,
    }
    try:
        en_res = await provider.generate_structured(
            messages=en_messages,
            response_model=_ChatProbeOutput,
            model=model,
            temperature=0.0,
            max_tokens=_STRUCTURED_PROBE_MAX_TOKENS,
        )
        hi_res = await provider.generate_structured(
            messages=hi_messages,
            response_model=_ChatProbeOutput,
            model=model,
            temperature=0.0,
            max_tokens=_STRUCTURED_PROBE_MAX_TOKENS,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        en_ok = bool(en_res.ok)
        hi_ok = bool(hi_res.ok)
        ok = en_ok and hi_ok
        caps = {
            **base_caps,
            "json_schema_supported": ok,
            "english_ok": en_ok,
            "hinglish_ok": hi_ok,
        }
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=ok,
            latency_ms=elapsed_ms,
            detail="structured_json_en_hi_ok" if ok else "structured_json_probe_false",
            error=None if ok else "Structured probe returned ok=False",
            capabilities=caps,
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
            capabilities={**base_caps, "english_ok": False, "hinglish_ok": False},
        )


async def _probe_answer_stream_role(
    provider: Any,
    *,
    role: str,
    model: str,
    tokenizer: PinnedLosslessTokenizer,
    safe_input_budget: int,
) -> RoleReadinessProbeResult:
    started = time.perf_counter()
    en_messages = [{"role": "user", "content": _EN_ANSWER_PROMPT}]
    hi_messages = [{"role": "user", "content": _HI_ANSWER_PROMPT}]
    en_payload_tokens = tokenizer.estimate_payload_tokens(
        en_messages, output_reserve=_ANSWER_PROBE_MAX_TOKENS
    )
    hi_payload_tokens = tokenizer.estimate_payload_tokens(
        hi_messages, output_reserve=_ANSWER_PROBE_MAX_TOKENS
    )
    base_caps: dict[str, Any] = {
        "probe_type": "streaming_chat",
        "streaming": True,
        "enable_thinking": False,
        "scripts_tested": ["en", "hi-en"],
        "max_output_tokens": _ANSWER_PROBE_MAX_TOKENS,
        "measured_payload_tokens": {
            "en": en_payload_tokens,
            "hi-en": hi_payload_tokens,
        },
        "safe_input_token_budget": safe_input_budget,
        "fallback_attempted": False,
        "tokenizer_version": tokenizer.version,
    }
    try:
        en_chunks = [
            tok
            async for tok in provider.stream_chat(
                messages=en_messages,
                model=model,
                temperature=0.0,
                max_tokens=_ANSWER_PROBE_MAX_TOKENS,
                enable_thinking=False,
            )
        ]
        hi_chunks = [
            tok
            async for tok in provider.stream_chat(
                messages=hi_messages,
                model=model,
                temperature=0.0,
                max_tokens=_ANSWER_PROBE_MAX_TOKENS,
                enable_thinking=False,
            )
        ]
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        en_text = "".join(en_chunks).strip()
        hi_text = "".join(hi_chunks).strip()
        en_think_leak = "<think>" in en_text.lower()
        hi_think_leak = "<think>" in hi_text.lower()
        en_ok = bool(en_text) and not en_think_leak
        hi_ok = bool(hi_text) and not hi_think_leak
        ok = en_ok and hi_ok
        caps = {
            **base_caps,
            "thinking_tag_leak": en_think_leak or hi_think_leak,
            "english_ok": en_ok,
            "hinglish_ok": hi_ok,
            "measured_output_tokens": {
                "en": tokenizer.count_tokens(en_text),
                "hi-en": tokenizer.count_tokens(hi_text),
            },
        }
        error = None
        if not ok:
            error = (
                "Thinking block leaked in streamed output"
                if (en_think_leak or hi_think_leak)
                else "Empty stream output"
            )
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=ok,
            latency_ms=elapsed_ms,
            detail=f"stream_chunks_en={len(en_chunks)},hi={len(hi_chunks)}",
            error=error,
            capabilities=caps,
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
            capabilities={**base_caps, "english_ok": False, "hinglish_ok": False},
        )


async def _probe_embedding_role(
    provider: Any,
    *,
    role: str,
    model: str,
    expected_dim: int,
    tokenizer: PinnedLosslessTokenizer,
) -> RoleReadinessProbeResult:
    started = time.perf_counter()
    base_caps: dict[str, Any] = {
        "probe_type": "embedding",
        "expected_dimension": expected_dim,
        "tested_input_types": ["passage", "query"],
        "scripts_tested": ["en", "hi-en"],
        "max_batch_size": _EMBEDDING_MAX_BATCH_SIZE,
        "measured_input_tokens": {
            "passage": [tokenizer.count_tokens(t) for t in _PASSAGE_PROBES],
            "query": [tokenizer.count_tokens(t) for t in _QUERY_PROBES],
        },
        "fallback_attempted": False,
        "tokenizer_version": tokenizer.version,
    }
    try:
        passage_vecs = await provider.embed_texts(
            _PASSAGE_PROBES,
            input_type="passage",
            model=model,
        )
        query_vecs = await provider.embed_texts(
            _QUERY_PROBES,
            input_type="query",
            model=model,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

        passage_dims = [len(v) for v in passage_vecs]
        query_dims = [len(v) for v in query_vecs]
        passage_ok = len(passage_vecs) == len(_PASSAGE_PROBES) and all(
            d == expected_dim for d in passage_dims
        )
        query_ok = len(query_vecs) == len(_QUERY_PROBES) and all(
            d == expected_dim for d in query_dims
        )
        ok = passage_ok and query_ok
        observed_dim = (
            passage_dims[0]
            if passage_dims
            else (query_dims[0] if query_dims else 0)
        )
        caps = {
            **base_caps,
            "observed_dimension": observed_dim,
            "observed_dimensions": {
                "passage": passage_dims,
                "query": query_dims,
            },
            "passage_ok": passage_ok,
            "query_ok": query_ok,
        }
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=ok,
            latency_ms=elapsed_ms,
            detail=f"dimension={observed_dim},input_types=passage+query",
            error=None if ok else f"Embedding mismatch: passage={passage_dims}, query={query_dims}",
            capabilities=caps,
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
            capabilities={**base_caps, "passage_ok": False, "query_ok": False},
        )


async def _probe_rerank_role(
    provider: Any,
    *,
    role: str,
    model: str,
    tokenizer: PinnedLosslessTokenizer,
    max_rerank_candidates: int,
) -> RoleReadinessProbeResult:
    started = time.perf_counter()
    base_caps: dict[str, Any] = {
        "probe_type": "rerank",
        "scripts_tested": ["en", "hi-en"],
        "max_rerank_candidates": max_rerank_candidates,
        "measured_input_tokens": {
            "en": tokenizer.count_tokens(_EN_RERANK_QUERY)
            + sum(tokenizer.count_tokens(p) for p in _EN_RERANK_PASSAGES),
            "hi-en": tokenizer.count_tokens(_HI_RERANK_QUERY)
            + sum(tokenizer.count_tokens(p) for p in _HI_RERANK_PASSAGES),
        },
        "fallback_attempted": False,
        "tokenizer_version": tokenizer.version,
    }
    try:
        en_ranked = await provider.rerank_passages(
            _EN_RERANK_QUERY,
            _EN_RERANK_PASSAGES,
            model=model,
        )
        hi_ranked = await provider.rerank_passages(
            _HI_RERANK_QUERY,
            _HI_RERANK_PASSAGES,
            model=model,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

        en_ok = (
            len(en_ranked) == len(_EN_RERANK_PASSAGES)
            and en_ranked[0].index == 0
            and 0.0 <= en_ranked[0].score <= 1.0
        )
        hi_ok = (
            len(hi_ranked) == len(_HI_RERANK_PASSAGES)
            and hi_ranked[0].index == 0
            and 0.0 <= hi_ranked[0].score <= 1.0
        )
        ok = en_ok and hi_ok
        score_format = _classify_rerank_score_format([*en_ranked, *hi_ranked])
        caps = {
            **base_caps,
            "score_format": score_format,
            "english_ok": en_ok,
            "hinglish_ok": hi_ok,
            "english_top": (
                {
                    "index": en_ranked[0].index,
                    "raw_score": round(en_ranked[0].raw_score, 6),
                    "score": round(en_ranked[0].score, 6),
                }
                if en_ranked
                else None
            ),
            "hinglish_top": (
                {
                    "index": hi_ranked[0].index,
                    "raw_score": round(hi_ranked[0].raw_score, 6),
                    "score": round(hi_ranked[0].score, 6),
                }
                if hi_ranked
                else None
            ),
        }
        top_score = round(en_ranked[0].score, 4) if en_ranked else None
        top_raw = round(en_ranked[0].raw_score, 4) if en_ranked else None
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=ok,
            latency_ms=elapsed_ms,
            detail=(
                f"score_format={score_format},"
                f"en_top={en_ranked[0].index if en_ranked else None},"
                f"hi_top={hi_ranked[0].index if hi_ranked else None},"
                f"score={top_score},raw={top_raw}"
            ),
            error=None if ok else "Unexpected rerank ordering or score range",
            capabilities=caps,
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return RoleReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
            capabilities={**base_caps, "english_ok": False, "hinglish_ok": False},
        )


async def _run_probes_against_provider(
    provider: Any,
    s: Settings,
    roles_map: dict[str, str],
    tokenizer: PinnedLosslessTokenizer,
) -> list[RoleReadinessProbeResult]:
    return list(
        await asyncio.gather(
            _probe_structured_role(
                provider,
                role="STRUCTURE_MODEL",
                model=roles_map["STRUCTURE_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_structured_role(
                provider,
                role="CONFLICT_MODEL",
                model=roles_map["CONFLICT_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_structured_role(
                provider,
                role="QUERY_MODEL",
                model=roles_map["QUERY_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_structured_role(
                provider,
                role="VERIFY_MODEL",
                model=roles_map["VERIFY_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_answer_stream_role(
                provider,
                role="ANSWER_MODEL",
                model=roles_map["ANSWER_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_structured_role(
                provider,
                role="INTENT_CLASSIFIER_MODEL",
                model=roles_map["INTENT_CLASSIFIER_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_answer_stream_role(
                provider,
                role="EVERYDAY_MODEL",
                model=roles_map["EVERYDAY_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_answer_stream_role(
                provider,
                role="REASONING_MODEL",
                model=roles_map["REASONING_MODEL"],
                tokenizer=tokenizer,
                safe_input_budget=s.MAX_EVIDENCE_TOKENS,
            ),
            _probe_embedding_role(
                provider,
                role="EMBEDDING_MODEL",
                model=roles_map["EMBEDDING_MODEL"],
                expected_dim=s.EMBEDDING_DIMENSION,
                tokenizer=tokenizer,
            ),
            _probe_rerank_role(
                provider,
                role="RERANK_MODEL",
                model=roles_map["RERANK_MODEL"],
                tokenizer=tokenizer,
                max_rerank_candidates=s.MAX_RERANK_CANDIDATES,
            ),
        )
    )


def _compute_max_measured_payload_tokens(
    results: Sequence[RoleReadinessProbeResult],
) -> int:
    max_tokens = 0
    for item in results:
        payload_map = item.capabilities.get("measured_payload_tokens")
        if isinstance(payload_map, dict):
            for value in payload_map.values():
                if isinstance(value, int):
                    max_tokens = max(max_tokens, value)
        input_map = item.capabilities.get("measured_input_tokens")
        if isinstance(input_map, dict):
            for value in input_map.values():
                if isinstance(value, int):
                    max_tokens = max(max_tokens, value)
                elif isinstance(value, list):
                    for sub in value:
                        if isinstance(sub, int):
                            max_tokens = max(max_tokens, sub)
    return max_tokens


async def run_readiness_probe(
    cfg: Settings | None = None,
    *,
    provider: Any | None = None,
    tokenizer: PinnedLosslessTokenizer | None = None,
) -> dict[str, Any]:
    """Probe all configured NVIDIA model roles and return structured readiness metrics."""
    s = cfg or Settings()
    tok = tokenizer or PinnedLosslessTokenizer()
    tokenizer_report = _evaluate_tokenizer(tok)
    roles_list = resolve_configured_roles(s)
    roles_map = dict(roles_list)
    has_key = bool(s.NVIDIA_API_KEY.strip() or os.environ.get("NVIDIA_API_KEY", "").strip())

    limits_base: dict[str, Any] = {
        "max_source_chars": s.MAX_SOURCE_CHARS,
        "chunk_target_tokens": s.CHUNK_TARGET_TOKENS,
        "chunk_hard_max_tokens": s.CHUNK_HARD_MAX_TOKENS,
        "max_evidence_tokens": s.MAX_EVIDENCE_TOKENS,
        "max_rerank_candidates": s.MAX_RERANK_CANDIDATES,
        "probe_structured_max_tokens": _STRUCTURED_PROBE_MAX_TOKENS,
        "probe_answer_max_tokens": _ANSWER_PROBE_MAX_TOKENS,
        "embedding_batch_size": _EMBEDDING_MAX_BATCH_SIZE,
    }

    if not has_key and provider is None:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "configured": False,
            "skipped": True,
            "all_ok": False,
            "reason": "NVIDIA_API_KEY is not set; live probes skipped.",
            "embedding_dimension": s.EMBEDDING_DIMENSION,
            "tokenizer": tokenizer_report,
            "limits": {**limits_base, "measured_max_probe_payload_tokens": 0},
            "roles": [
                {
                    "role": role,
                    "model": model,
                    "ok": False,
                    "latency_ms": 0.0,
                    "detail": "skipped",
                    "error": None,
                    "capabilities": {"fallback_attempted": False},
                }
                for role, model in roles_list
            ],
        }

    if provider is not None:
        results = await _run_probes_against_provider(provider, s, roles_map, tok)
    else:
        async with NvidiaModelProvider.from_settings(s) as live_provider:
            results = await _run_probes_against_provider(live_provider, s, roles_map, tok)

    all_ok = all(item.ok for item in results) and bool(tokenizer_report["lossless_roundtrip_ok"])
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "configured": True,
        "skipped": False,
        "all_ok": all_ok,
        "embedding_dimension": s.EMBEDDING_DIMENSION,
        "tokenizer": tokenizer_report,
        "limits": {
            **limits_base,
            "measured_max_probe_payload_tokens": _compute_max_measured_payload_tokens(results),
        },
        "roles": [item.model_dump() for item in results],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Probe NVIDIA NIM readiness across all 7 model roles."
    )
    parser.add_argument(
        "--require-key",
        action="store_true",
        help="Exit non-zero if NVIDIA_API_KEY is unset.",
    )
    args = parser.parse_args(argv)

    report = asyncio.run(run_readiness_probe())
    print(json.dumps(report, indent=2))

    if report["skipped"]:
        return 1 if args.require_key else 0
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
