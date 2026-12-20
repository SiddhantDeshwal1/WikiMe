#!/usr/bin/env python3
"""Isolated ARM64 benchmark for local retrieval GGUF models (<= 2 GB combined).

Runs against llama-server HTTP endpoints started on localhost inside
hard memory-capped Podman containers (--memory=1g --memory-swap=1g each,
--parallel 1). Compares exact Recall@1, score calibration, latency, and
upload-batch throughput on retrieval_compare_synthetic.json.
"""

from __future__ import annotations

import json
import math
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

QUERY_INSTRUCTION = (
    "Given a user question, retrieve relevant saved personal notes that answer it"
)


def _post_json(url: str, payload: dict, timeout: float = 60.0) -> tuple[dict, float]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body, round((time.perf_counter() - t0) * 1000.0, 1)


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _extract_embedding(resp: dict) -> list[list[float]]:
    if "data" in resp and isinstance(resp["data"], list):
        items = sorted(resp["data"], key=lambda it: int(it.get("index", 0)))
        return [it["embedding"] for it in items]
    if "embedding" in resp:
        emb = resp["embedding"]
        if emb and isinstance(emb[0], list):
            return emb
        return [emb]
    raise RuntimeError(f"Unexpected embedding response keys: {list(resp.keys())}")


def _validate_vectors(vecs: list[list[float]], expected_dim: int) -> None:
    for i, v in enumerate(vecs):
        if len(v) != expected_dim:
            raise RuntimeError(f"Vector {i} dim={len(v)} != expected {expected_dim}")
        if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in v):
            raise RuntimeError(f"Vector {i} contains non-finite value")


def benchmark_embeddings(base_url: str, fixture: dict, expected_dim: int = 1024) -> dict:
    docs = [d for d in fixture["documents"] if d["status"] == "active"]
    queries = fixture["queries"]

    doc_texts = [d["text"] for d in docs]
    q_texts = [f"Instruct: {QUERY_INSTRUCTION}\nQuery: {q['query']}" for q in queries]

    # Single-doc warm call + batch
    emb_resp, doc_batch_ms = _post_json(
        f"{base_url}/v1/embeddings",
        {"input": doc_texts},
        timeout=120.0,
    )
    doc_vecs = _extract_embedding(emb_resp)
    _validate_vectors(doc_vecs, expected_dim)

    # Single-query latency distribution
    q_vecs: list[list[float]] = []
    q_latencies: list[float] = []
    for qt in q_texts:
        r, ms = _post_json(f"{base_url}/v1/embeddings", {"input": [qt]}, timeout=60.0)
        qv = _extract_embedding(r)
        _validate_vectors(qv, expected_dim)
        q_vecs.append(qv[0])
        q_latencies.append(ms)

    # 50-chunk upload simulation (5x active corpus)
    upload_50 = [doc_texts[i % len(doc_texts)] for i in range(50)]
    _, upload_50_ms = _post_json(
        f"{base_url}/v1/embeddings",
        {"input": upload_50},
        timeout=180.0,
    )

    hits = 0
    total = 0
    rows = []
    for q, qv in zip(queries, q_vecs):
        ranked = sorted(
            ((docs[i]["id"], round(_cos(qv, doc_vecs[i]), 4)) for i in range(len(docs))),
            key=lambda x: -x[1],
        )
        ok = (ranked[0][0] in q["expected_doc_ids"]) if q["answerable"] else None
        if q["answerable"]:
            total += 1
            hits += int(bool(ok))
        rows.append(
            {
                "id": q["id"],
                "category": q["category"],
                "answerable": q["answerable"],
                "expected": q["expected_doc_ids"],
                "top2": ranked[:2],
                "hit_at_1": ok,
            }
        )

    s_lat = sorted(q_latencies)
    return {
        "dim": expected_dim,
        "doc_batch_10_ms": doc_batch_ms,
        "upload_50_ms": upload_50_ms,
        "query_latency_p50_ms": s_lat[len(s_lat) // 2],
        "query_latency_max_ms": s_lat[-1],
        "hit_at_1": f"{hits}/{total}",
        "rows": rows,
    }


def benchmark_reranker(base_url: str, fixture: dict, model_label: str) -> dict:
    docs = [d for d in fixture["documents"] if d["status"] == "active"]
    doc_texts = [d["text"] for d in docs]
    queries = fixture["queries"]

    hits = 0
    total = 0
    latencies: list[float] = []
    rows = []
    for q in queries:
        try:
            resp, ms = _post_json(
                f"{base_url}/v1/rerank",
                {"query": q["query"], "documents": doc_texts, "top_n": 3},
                timeout=120.0,
            )
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            return {"model": model_label, "error": f"HTTP {exc.code}: {body}"}

        items = resp.get("results") or resp.get("rankings") or []
        if not items:
            return {"model": model_label, "error": f"Empty results keys={list(resp.keys())}"}

        parsed = []
        for it in items:
            idx = int(it["index"])
            raw = float(it.get("relevance_score", it.get("score", 0.0)))
            prob = raw if 0.0 <= raw <= 1.0 else round(_sigmoid(raw), 4)
            parsed.append((docs[idx]["id"], round(raw, 5), prob))
        parsed.sort(key=lambda x: -x[1])

        ok = (parsed[0][0] in q["expected_doc_ids"]) if q["answerable"] else None
        if q["answerable"]:
            total += 1
            hits += int(bool(ok))
        latencies.append(ms)
        rows.append(
            {
                "id": q["id"],
                "category": q["category"],
                "answerable": q["answerable"],
                "expected": q["expected_doc_ids"],
                "top3": parsed[:3],
                "latency_ms": ms,
                "hit_at_1": ok,
            }
        )

    s_lat = sorted(latencies)
    return {
        "model": model_label,
        "latency_p50_ms": s_lat[len(s_lat) // 2],
        "latency_max_ms": s_lat[-1],
        "hit_at_1": f"{hits}/{total}",
        "rows": rows,
    }


def main() -> None:
    mode = sys.argv[1]
    base_url = sys.argv[2].rstrip("/")
    fixture_path = Path(sys.argv[3])
    out_path = Path(sys.argv[4])
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

    if mode == "embed":
        res = benchmark_embeddings(base_url, fixture, expected_dim=1024)
    elif mode == "rerank":
        label = sys.argv[5] if len(sys.argv) > 5 else "reranker"
        res = benchmark_reranker(base_url, fixture, model_label=label)
    else:
        raise SystemExit(f"Unknown mode: {mode}")

    out_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=2))
    for row in res.get("rows", []):
        print(f"  {row['id']} ({row['category']:20s}): exp={row['expected']!s:12s} hit={row['hit_at_1']!s:5s} top={row.get('top2') or row.get('top3')[:2]} ms={row.get('latency_ms','-')}")


if __name__ == "__main__":
    main()
