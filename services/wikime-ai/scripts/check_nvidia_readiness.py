#!/usr/bin/env python3
"""Readiness probe across all 5 NVIDIA NIM model roles without exposing secrets."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel

# Ensure services/wikime-ai is importable regardless of current working directory
_SERVICE_ROOT = Path(__file__).resolve().parent.parent
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.config import Settings  # noqa: E402
from app.nvidia import NvidiaModelProvider, ProviderReadinessProbeResult  # noqa: E402


class _ChatProbeOutput(BaseModel):
    ok: bool


async def _probe_structured_role(
    provider: NvidiaModelProvider,
    *,
    role: str,
    model: str,
) -> ProviderReadinessProbeResult:
    started = time.perf_counter()
    try:
        res = await provider.generate_structured(
            messages=[{"role": "user", "content": "Return JSON with ok=true."}],
            response_model=_ChatProbeOutput,
            model=model,
            temperature=0.0,
            max_tokens=32,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=bool(res.ok),
            latency_ms=elapsed_ms,
            detail="structured_json_ok",
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


async def _probe_answer_stream_role(
    provider: NvidiaModelProvider,
    *,
    role: str,
    model: str,
) -> ProviderReadinessProbeResult:
    started = time.perf_counter()
    try:
        chunks: list[str] = []
        async for token in provider.stream_chat(
            messages=[{"role": "user", "content": "Reply with one word: ready."}],
            model=model,
            temperature=0.0,
            max_tokens=16,
            enable_thinking=False,
        ):
            chunks.append(token)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        combined = "".join(chunks).strip()
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=len(combined) > 0,
            latency_ms=elapsed_ms,
            detail=f"stream_chunks={len(chunks)}",
            error=None if combined else "Empty stream output",
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


async def _probe_embedding_role(
    provider: NvidiaModelProvider,
    *,
    role: str,
    model: str,
    expected_dim: int,
) -> ProviderReadinessProbeResult:
    started = time.perf_counter()
    try:
        vectors = await provider.embed_texts(
            ["WikiMe NVIDIA embedding readiness probe"],
            input_type="query",
            model=model,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        dim = len(vectors[0]) if vectors else 0
        ok = len(vectors) == 1 and dim == expected_dim
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=ok,
            latency_ms=elapsed_ms,
            detail=f"dimension={dim}",
            error=None if ok else f"Unexpected embedding dimension {dim}",
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


async def _probe_rerank_role(
    provider: NvidiaModelProvider,
    *,
    role: str,
    model: str,
) -> ProviderReadinessProbeResult:
    started = time.perf_counter()
    try:
        ranked = await provider.rerank_passages(
            "What is WikiMe?",
            [
                "WikiMe is a personal second-brain knowledge base.",
                "Bananas are a tropical fruit.",
            ],
            model=model,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        ok = (
            len(ranked) == 2
            and ranked[0].index == 0
            and 0.0 <= ranked[0].score <= 1.0
        )
        top_score = round(ranked[0].score, 4) if ranked else None
        top_logit = round(ranked[0].raw_score, 4) if ranked else None
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=ok,
            latency_ms=elapsed_ms,
            detail=f"top_index={ranked[0].index if ranked else None},score={top_score},logit={top_logit}",
            error=None if ok else "Unexpected rerank ordering or score range",
        )
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return ProviderReadinessProbeResult(
            role=role,
            model=model,
            ok=False,
            latency_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


async def run_readiness_probe(cfg: Settings | None = None) -> dict[str, Any]:
    """Probe all 5 configured NVIDIA model roles and return structured readiness metrics."""
    s = cfg or Settings()
    has_key = bool(s.NVIDIA_API_KEY.strip() or os.environ.get("NVIDIA_API_KEY", "").strip())

    roles_list = [
        ("STRUCTURE_MODEL", s.STRUCTURE_MODEL),
        ("CONFLICT_MODEL", s.CONFLICT_MODEL),
        ("ANSWER_MODEL", s.ANSWER_MODEL),
        ("EMBEDDING_MODEL", s.EMBEDDING_MODEL),
        ("RERANK_MODEL", s.RERANK_MODEL),
    ]

    if not has_key:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "configured": False,
            "skipped": True,
            "all_ok": False,
            "reason": "NVIDIA_API_KEY is not set; live probes skipped.",
            "embedding_dimension": s.EMBEDDING_DIMENSION,
            "roles": [
                {
                    "role": role,
                    "model": model,
                    "ok": False,
                    "latency_ms": 0.0,
                    "detail": "skipped",
                    "error": None,
                }
                for role, model in roles_list
            ],
        }

    async with NvidiaModelProvider.from_settings(s) as provider:
        results = await asyncio.gather(
            _probe_structured_role(provider, role="STRUCTURE_MODEL", model=s.STRUCTURE_MODEL),
            _probe_structured_role(provider, role="CONFLICT_MODEL", model=s.CONFLICT_MODEL),
            _probe_answer_stream_role(provider, role="ANSWER_MODEL", model=s.ANSWER_MODEL),
            _probe_embedding_role(
                provider,
                role="EMBEDDING_MODEL",
                model=s.EMBEDDING_MODEL,
                expected_dim=s.EMBEDDING_DIMENSION,
            ),
            _probe_rerank_role(provider, role="RERANK_MODEL", model=s.RERANK_MODEL),
        )

    all_ok = all(item.ok for item in results)
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "configured": True,
        "skipped": False,
        "all_ok": all_ok,
        "embedding_dimension": s.EMBEDDING_DIMENSION,
        "roles": [item.model_dump() for item in results],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe NVIDIA NIM readiness across 5 model roles.")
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
