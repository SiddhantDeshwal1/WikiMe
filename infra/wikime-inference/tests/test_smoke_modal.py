#!/usr/bin/env python3
"""Standalone smoke test for live deployed Modal wikime-inference endpoints.

Reads all URLs and API keys exclusively from environment variables:
  EMBED_URL
  RERANK_URL
  EMBEDDING_API_KEY
  RERANK_API_KEY

Optional:
  CHECK_POST_IDLE=1        Wait IDLE_WAIT_SECONDS (default 15) and re-check determinism.
  IDLE_WAIT_SECONDS=15
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

EMBED_MODEL = "Qwen/Qwen3-Embedding-8B"
RERANK_MODEL = "Qwen/Qwen3-Reranker-4B"


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


def _http_json(
    method: str,
    url: str,
    *,
    payload: dict | None = None,
    api_key: str | None = None,
    timeout: float = 180.0,
) -> tuple[int, dict, float]:
    headers = {"X-Request-ID": f"smoke-{uuid.uuid4().hex[:12]}"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            return resp.status, json.loads(raw) if raw else {}, elapsed_ms
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {"raw": raw[:200]}
        return exc.code, body, elapsed_ms


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _check_vectors(body: dict, expected_count: int, expected_dim: int = 1024) -> list[list[float]]:
    data = body.get("data")
    _assert(isinstance(data, list) and len(data) == expected_count, f"Expected {expected_count} embeddings")
    vectors: list[list[float]] = []
    for idx, item in enumerate(data):
        _assert(item.get("index") == idx, f"Out-of-order embedding index at {idx}")
        vec = item.get("embedding")
        _assert(isinstance(vec, list) and len(vec) == expected_dim, f"Bad dim at {idx}")
        _assert(all(math.isfinite(x) for x in vec), f"Non-finite value at {idx}")
        norm = math.sqrt(sum(x * x for x in vec))
        _assert(0.98 <= norm <= 1.02, f"Expected unit norm at {idx}, got {norm:.4f}")
        vectors.append(vec)
    return vectors


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def main() -> int:
    embed_url = _require_env("EMBED_URL").rstrip("/")
    rerank_url = _require_env("RERANK_URL").rstrip("/")
    embed_key = _require_env("EMBEDDING_API_KEY")
    rerank_key = _require_env("RERANK_API_KEY")
    check_post_idle = os.environ.get("CHECK_POST_IDLE", "0") == "1"
    idle_wait_s = int(os.environ.get("IDLE_WAIT_SECONDS", "15"))

    print("1. Checking /healthz on both workers...")
    for label, url in (("embed", embed_url), ("rerank", rerank_url)):
        code, body, ms = _http_json("GET", f"{url}/healthz")
        _assert(code == 200 and body.get("status") == "ok", f"{label} /healthz failed: {code} {body}")
        print(f"   {label} /healthz OK ({ms:.0f} ms, loaded={body.get('model_loaded')}, version={body.get('model_version')})")

    print("2. Checking fail-closed auth (invalid API keys -> 401)...")
    bad_key = "invalid-smoke-test-token-do-not-accept-0000"
    code, _, _ = _http_json(
        "POST",
        f"{embed_url}/v1/embeddings",
        payload={"model": EMBED_MODEL, "input": "auth check"},
        api_key=bad_key,
    )
    _assert(code == 401, f"Expected 401 on embed bad key, got {code}")
    code, _, _ = _http_json("POST", f"{rerank_url}/warm", api_key=bad_key)
    _assert(code == 401, f"Expected 401 on rerank /warm bad key, got {code}")
    code, _, _ = _http_json(
        "POST",
        f"{rerank_url}/v1/rerank",
        payload={"model": RERANK_MODEL, "query": "q", "documents": ["d"]},
        api_key=bad_key,
    )
    _assert(code == 401, f"Expected 401 on rerank bad key, got {code}")
    print("   Invalid API keys rejected with 401 OK")

    probe_text = "WikiMe stores verified personal notes with citations and provenance."
    print("3. Embed cold start (batch 1)...")
    code, body, ms = _http_json(
        "POST",
        f"{embed_url}/v1/embeddings",
        payload={"model": EMBED_MODEL, "input": probe_text, "input_type": "passage"},
        api_key=embed_key,
    )
    _assert(code == 200, f"Embed cold failed: {code} {body}")
    vec_cold = _check_vectors(body, 1)[0]
    print(f"   Embed cold OK ({ms:.0f} ms, version={body.get('model_version')})")

    print("4. Embed warm reuse (batch 1)...")
    code, body, ms = _http_json(
        "POST",
        f"{embed_url}/v1/embeddings",
        payload={"model": EMBED_MODEL, "input": probe_text, "input_type": "passage"},
        api_key=embed_key,
    )
    _assert(code == 200, f"Embed warm failed: {code} {body}")
    vec_warm = _check_vectors(body, 1)[0]
    sim_warm = _cosine(vec_cold, vec_warm)
    _assert(sim_warm >= 0.999, f"Warm determinism too low: {sim_warm:.6f}")
    print(f"   Embed warm OK ({ms:.0f} ms, cosine={sim_warm:.6f})")

    print("5. Embed batch 10 & batch 100...")
    for n in (10, 100):
        batch = [f"Passage number {i}: WikiMe knowledge item about topic {i % 7}." for i in range(n)]
        code, body, ms = _http_json(
            "POST",
            f"{embed_url}/v1/embeddings",
            payload={"model": EMBED_MODEL, "input": batch, "input_type": "passage"},
            api_key=embed_key,
        )
        _assert(code == 200, f"Embed batch {n} failed: {code} {body}")
        _check_vectors(body, n)
        print(f"   Embed batch {n} OK ({ms:.0f} ms, tokens={body.get('usage', {}).get('prompt_tokens')})")

    print("6. Embed 4K-token long input...")
    long_text = " ".join(["architecture", "provenance", "citation", "evidence"] * 1100)
    code, body, ms = _http_json(
        "POST",
        f"{embed_url}/v1/embeddings",
        payload={"model": EMBED_MODEL, "input": long_text, "input_type": "passage", "truncate": True},
        api_key=embed_key,
    )
    _assert(code == 200, f"Embed 4K input failed: {code} {body}")
    _check_vectors(body, 1)
    print(f"   Embed 4K input OK ({ms:.0f} ms, tokens={body.get('usage', {}).get('prompt_tokens')})")

    print("7. Embed oversized batch rejection (101 items -> 400/413)...")
    code, _, _ = _http_json(
        "POST",
        f"{embed_url}/v1/embeddings",
        payload={"model": EMBED_MODEL, "input": ["x"] * 101},
        api_key=embed_key,
    )
    _assert(code in (400, 413), f"Expected 400/413 for 101 embed items, got {code}")
    print(f"   Embed oversized rejected with HTTP {code} OK")

    print("8. Rerank POST /warm...")
    code, body, ms = _http_json("POST", f"{rerank_url}/warm", api_key=rerank_key)
    _assert(code == 200 and body.get("status") == "warm", f"Rerank /warm failed: {code} {body}")
    print(f"   Rerank /warm OK ({ms:.0f} ms, vram_mb={body.get('vram_allocated_mb')}, version={body.get('model_version')})")

    print("9. Rerank batches of 20, 30, and 50 candidates...")
    rerank_probe_scores: dict[str, float] = {}
    query = "Which database does WikiMe use as its canonical source of truth?"
    relevant_doc = {"id": "rel-pg", "text": "PostgreSQL is the canonical source of truth for WikiMe records."}
    for n in (20, 30, 50):
        docs = [
            {"id": f"dist-{i}", "text": f"Distractor note {i} discussing gardening, recipes, or travel plans."}
            for i in range(n - 1)
        ]
        docs.insert(n // 2, relevant_doc)
        code, body, ms = _http_json(
            "POST",
            f"{rerank_url}/v1/rerank",
            payload={"model": RERANK_MODEL, "query": query, "documents": docs},
            api_key=rerank_key,
        )
        _assert(code == 200, f"Rerank batch {n} failed: {code} {body}")
        results = body.get("results", [])
        _assert(len(results) == n, f"Expected {n} rerank results, got {len(results)}")
        raw_scores = [r["raw_score"] for r in results]
        _assert(raw_scores == sorted(raw_scores, reverse=True), "Rerank results not sorted by raw_score desc")
        _assert(all(0.0 <= r["probability"] <= 1.0 for r in results), "Probability out of [0, 1]")
        _assert(results[0]["document_id"] == "rel-pg", f"Relevant doc did not rank first for batch {n}")
        if n == 20:
            rerank_probe_scores = {r["document_id"]: r["raw_score"] for r in results}
        print(f"   Rerank batch {n} OK ({ms:.0f} ms, top_raw={results[0]['raw_score']:.3f}, top_prob={results[0]['probability']:.4f})")

    print("10. Rerank oversized batch rejection (51 docs -> 400/422)...")
    code, _, _ = _http_json(
        "POST",
        f"{rerank_url}/v1/rerank",
        payload={"model": RERANK_MODEL, "query": query, "documents": ["d"] * 51},
        api_key=rerank_key,
    )
    _assert(code in (400, 422), f"Expected 400/422 for 51 rerank docs, got {code}")
    print(f"   Rerank oversized rejected with HTTP {code} OK")

    if check_post_idle:
        print(f"11. Waiting {idle_wait_s}s for scale-to-zero, then checking post-idle determinism...")
        time.sleep(idle_wait_s)
        code, body, ms = _http_json(
            "POST",
            f"{embed_url}/v1/embeddings",
            payload={"model": EMBED_MODEL, "input": probe_text, "input_type": "passage"},
            api_key=embed_key,
        )
        _assert(code == 200, f"Post-idle embed failed: {code} {body}")
        vec_after = _check_vectors(body, 1)[0]
        sim_after = _cosine(vec_cold, vec_after)
        _assert(sim_after >= 0.999, f"Post-idle embed drift too high: {sim_after:.6f}")
        print(f"   Post-idle embed OK ({ms:.0f} ms, cosine={sim_after:.6f})")

        docs_20 = [
            {"id": f"dist-{i}", "text": f"Distractor note {i} discussing gardening, recipes, or travel plans."}
            for i in range(19)
        ]
        docs_20.insert(10, relevant_doc)
        code, body, ms = _http_json(
            "POST",
            f"{rerank_url}/v1/rerank",
            payload={"model": RERANK_MODEL, "query": query, "documents": docs_20},
            api_key=rerank_key,
        )
        _assert(code == 200, f"Post-idle rerank failed: {code} {body}")
        after_top = body["results"][0]
        delta = abs(after_top["raw_score"] - rerank_probe_scores["rel-pg"])
        _assert(after_top["document_id"] == "rel-pg" and delta < 0.05, f"Post-idle rerank drift: delta={delta}")
        print(f"   Post-idle rerank OK ({ms:.0f} ms, top_raw_delta={delta:.6f})")

    print("ALL MODAL SMOKE CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
