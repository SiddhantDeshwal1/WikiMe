#!/usr/bin/env python3
"""Explicit opt-in live-provider benchmark runner for WikiMe's v2 evaluation corpus.

This script NEVER runs during ordinary pytest suites. It refuses to execute
unless `--run-live-provider` is passed, `WIKIME_RUN_LIVE_BENCHMARK=1` is set,
and `NVIDIA_API_KEY` is configured for an isolated non-production environment.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

_SERVICE_ROOT = Path(__file__).resolve().parent.parent
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

_DEFAULT_BENCH_DIR = _SERVICE_ROOT / "tests" / "eval" / "v2_benchmark"


class BenchmarkOptInError(RuntimeError):
    """Raised when required live-provider opt-in guards are not satisfied."""


def validate_opt_in(
    *,
    run_live_provider: bool,
    split: str,
    allow_heldout_release_eval: bool,
    env: Mapping[str, str] | None = None,
) -> None:
    """Fail fast unless explicit live-provider opt-in and split guards pass."""
    active_env = env if env is not None else os.environ
    if not run_live_provider:
        raise BenchmarkOptInError(
            "Refusing to run paid provider benchmark without --run-live-provider."
        )
    if active_env.get("WIKIME_RUN_LIVE_BENCHMARK", "").strip() != "1":
        raise BenchmarkOptInError(
            "Refusing to run paid provider benchmark without WIKIME_RUN_LIVE_BENCHMARK=1."
        )
    if not active_env.get("NVIDIA_API_KEY", "").strip():
        raise BenchmarkOptInError(
            "NVIDIA_API_KEY is missing; configure an isolated development key before running."
        )
    if split == "heldout" and not allow_heldout_release_eval:
        raise BenchmarkOptInError(
            "Held-out evaluation is frozen until Phase 12 release gating; pass "
            "--allow-heldout-release-eval only for the once-only release evaluation."
        )


def _prompt_fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _tokenizer_id(counter: Any) -> str:
    encoding = getattr(counter, "_encoding", None)
    if encoding is not None:
        return f"tiktoken:{getattr(encoding, 'name', 'cl100k_base')}"
    fallback = getattr(counter, "_fallback", None)
    if fallback is not None:
        return f"fallback:{type(fallback).__name__}"
    return type(counter).__name__


def redact_retrieval_trace(
    *,
    question_id: str,
    category: str,
    expected_outcome: str,
    observed_outcome: str,
    citations: list[dict[str, Any]],
    retrieval_metadata: dict[str, Any],
    required_doc_ids: list[str],
    chunk_doc_map: dict[str, str],
    stage_timings_ms: dict[str, float],
    usage: dict[str, int],
) -> dict[str, Any]:
    """Build a telemetry record containing zero personal note text or draft prose."""
    cited_chunk_ids = [str(c.get("chunk_id") or "") for c in citations if c.get("chunk_id")]
    cited_doc_ids = sorted(
        {chunk_doc_map[cid] for cid in cited_chunk_ids if cid in chunk_doc_map}
    )
    required_set = set(required_doc_ids)
    doc_recall = (
        len(required_set & set(cited_doc_ids)) / len(required_set)
        if required_set
        else None
    )
    return {
        "question_id": question_id,
        "category": category,
        "expected_outcome": expected_outcome,
        "observed_outcome": observed_outcome,
        "required_doc_ids": sorted(required_set),
        "cited_doc_ids": cited_doc_ids,
        "cited_chunk_ids": cited_chunk_ids,
        "citation_count": len(citations),
        "required_doc_recall": doc_recall,
        "retrieval_counts": {
            "dense_hits": int(retrieval_metadata.get("dense_hits", 0)),
            "fts_hits": int(retrieval_metadata.get("fts_hits", 0)),
            "fused_candidates": int(retrieval_metadata.get("fused_candidates", 0)),
            "verified_candidates": int(retrieval_metadata.get("verified_candidates", 0)),
            "reranked_survivors": int(retrieval_metadata.get("reranked_survivors", 0)),
            "passage_count": int(retrieval_metadata.get("passage_count", 0)),
            "context_tokens": int(retrieval_metadata.get("context_tokens", 0)),
        },
        "stage_timings_ms": stage_timings_ms,
        "tokens": usage,
    }


async def run_live_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    from app.chunking.chunker import OfflineTiktokenOrFallback, TokenAwareChunker
    from app.config import Settings
    from app.extraction.text_md import TextMarkdownExtractor
    from app.nvidia import NvidiaModelProvider
    from app.rag import HybridRetriever, QueryCondenser, RagPipeline
    from app.rag.prompts import CONDENSE_QUERY_SYSTEM_PROMPT, GROUNDED_ANSWER_SYSTEM_PROMPT
    from wikime_db import QdrantVectorStore, VectorPoint, close_pool, create_pool, make_point_id
    from wikime_db.repositories import MemoryRepository

    cfg = Settings()
    if args.postgres_url:
        cfg = cfg.model_copy(update={"POSTGRES_URL": args.postgres_url})
    if args.qdrant_url:
        cfg = cfg.model_copy(update={"QDRANT_URL": args.qdrant_url})

    if not cfg.POSTGRES_URL.strip() or not cfg.QDRANT_URL.strip():
        raise BenchmarkOptInError(
            "Isolated POSTGRES_URL and QDRANT_URL must be configured for live benchmark execution."
        )

    bench_dir = Path(args.bench_dir)
    manifest = json.loads((bench_dir / "split_manifest.json").read_text(encoding="utf-8"))
    corpus = json.loads((bench_dir / "corpus.json").read_text(encoding="utf-8"))
    split_file = "dev_150.json" if args.split == "dev" else "heldout_150.json"
    split_data = json.loads((bench_dir / split_file).read_text(encoding="utf-8"))

    allowed_families = set(
        manifest["dev_families"] if args.split == "dev" else manifest["heldout_families"]
    )
    docs = [d for d in corpus["documents"] if d["family_id"] in allowed_families]
    questions = split_data["questions"]
    if args.limit is not None:
        questions = questions[: args.limit]

    tokenizer = OfflineTiktokenOrFallback()
    chunker = TokenAwareChunker(tokenizer=tokenizer)
    provider = NvidiaModelProvider.from_settings(cfg)
    pool = await create_pool(cfg.POSTGRES_URL)
    qdrant = QdrantVectorStore(
        url=cfg.QDRANT_URL,
        api_key=cfg.QDRANT_API_KEY or None,
        collection_name=args.collection_name or cfg.QDRANT_COLLECTION_NAME,
        dimension=cfg.EMBEDDING_DIMENSION,
    )
    await qdrant.ensure_collection()

    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    memory_repo = MemoryRepository(pool)

    # Seed isolated org, workspace & user rows required by FK constraints
    org_id = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO organizations (id, name) VALUES ($1, $2);",
            org_id,
            f"BenchOrg-{ws_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO workspaces (id, org_id, name) VALUES ($1, $2, $3);",
            ws_id,
            org_id,
            f"BenchWS-{ws_id.hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO users (id, email, display_name) VALUES ($1, $2, $3);",
            user_id,
            f"bench-{user_id.hex[:8]}@example.invalid",
            "Benchmark Runner",
        )

    extractor = TextMarkdownExtractor()
    chunk_doc_map: dict[str, str] = {}
    ingest_started = time.perf_counter()
    try:
        for doc in docs:
            ext = extractor.extract(
                doc["text"].encode("utf-8"),
                filename=f"{doc['doc_id']}.md",
            )
            chunks = chunker.chunk_extraction(ext)
            chunks_payload = [
                {
                    "chunk_index": ch.chunk_index,
                    "source_filename": f"{doc['doc_id']}.md",
                    "section_heading": ch.section_heading,
                    "paragraph_start": ch.paragraph_start,
                    "paragraph_end": ch.paragraph_end,
                    "char_start": ch.char_start,
                    "char_end": ch.char_end,
                    "token_count": ch.token_count,
                    "chunk_text": ch.text,
                }
                for ch in chunks
            ]
            # Baseline behavior: summary uses lead text
            summary = chunks_payload[0]["chunk_text"][:400] if chunks_payload else doc["title"]
            async with pool.acquire() as conn:
                async with conn.transaction():
                    published = await memory_repo.publish_item_version(
                        workspace_id=ws_id,
                        user_id=user_id,
                        org_id=org_id,
                        title=doc["title"],
                        summary=summary,
                        extracted_text=doc["text"],
                        source_kind="text",
                        chunks=chunks_payload,
                        conn=conn,
                    )
            item_id = published["item"]["id"]
            ver_id = published["version"]["id"]
            inserted_chunks = published.get("chunks") or []
            for row in inserted_chunks:
                chunk_doc_map[str(row["id"])] = doc["doc_id"]

            texts_to_embed = [summary] + [cp["chunk_text"] for cp in chunks_payload]
            vectors: list[list[float]] = []
            for offset in range(0, len(texts_to_embed), 16):
                batch = texts_to_embed[offset : offset + 16]
                vectors.extend(
                    await provider.embed_texts(
                        batch,
                        input_type="passage",
                        model=cfg.EMBEDDING_MODEL,
                    )
                )
            summary_vec, chunk_vecs = vectors[0], vectors[1:]
            points = [
                VectorPoint(
                    item_id=item_id,
                    item_version_id=ver_id,
                    workspace_id=ws_id,
                    user_id=user_id,
                    vector_role="summary",
                    vector=summary_vec,
                    point_id=make_point_id(ver_id, "summary"),
                    payload={"title": doc["title"], "summary": summary},
                )
            ]
            for row, vec in zip(inserted_chunks, chunk_vecs, strict=True):
                c_idx = int(row["chunk_index"])
                points.append(
                    VectorPoint(
                        item_id=item_id,
                        item_version_id=ver_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        vector_role="chunk",
                        chunk_index=c_idx,
                        vector=vec,
                        point_id=make_point_id(ver_id, "chunk", c_idx),
                        payload={"chunk_id": str(row["id"]), "title": doc["title"]},
                    )
                )
            await qdrant.upsert_version_points(points=points)

        ingest_ms = round((time.perf_counter() - ingest_started) * 1000.0, 2)

        condenser = QueryCondenser(provider, model=cfg.ANSWER_MODEL)
        base_retriever = HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=qdrant,
            memory_store=memory_repo,
            embedding_model_name=cfg.EMBEDDING_MODEL,
            rerank_model_name=cfg.RERANK_MODEL,
            relevance_threshold=cfg.RERANK_RELEVANCE_THRESHOLD,
            tokenizer=tokenizer,
        )

        class _RecordingRetriever:
            def __init__(self, inner: Any) -> None:
                self._inner = inner
                self.last_result: Any = None
                self.last_ms: float = 0.0

            async def retrieve(self, **kwargs: Any) -> Any:
                t0 = time.perf_counter()
                res = await self._inner.retrieve(**kwargs)
                self.last_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self.last_result = res
                return res

        retriever = _RecordingRetriever(base_retriever)
        pipeline = RagPipeline(
            condenser=condenser,
            retriever=retriever,
            chat_model=provider,
            answer_model=cfg.ANSWER_MODEL,
            token_counter=tokenizer,
        )

        traces: list[dict[str, Any]] = []
        total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for q in questions:
            q_start = time.perf_counter()
            observed_outcome = "error"
            citations: list[dict[str, Any]] = []
            retrieval_meta: dict[str, Any] = {}
            usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            first_token_ms: float | None = None
            retriever.last_result = None
            retriever.last_ms = 0.0

            async for evt in pipeline.stream(
                workspace_id=ws_id,
                user_id=user_id,
                query=q["question"],
                history=[],
            ):
                if evt.event == "token" and first_token_ms is None:
                    first_token_ms = round((time.perf_counter() - q_start) * 1000.0, 2)
                elif evt.event == "citation":
                    citations.append(evt.data)
                elif evt.event == "no_answer":
                    observed_outcome = "no_answer"
                elif evt.event == "error":
                    observed_outcome = "error"
                elif evt.event == "done":
                    if observed_outcome != "no_answer" and evt.data.get("finish_reason") == "stop":
                        observed_outcome = "answered"
                    retrieval_meta = dict(evt.data.get("retrieval_metadata") or {})
                    if isinstance(evt.data.get("usage"), dict):
                        usage = {
                            "prompt_tokens": int(evt.data["usage"].get("prompt_tokens") or 0),
                            "completion_tokens": int(evt.data["usage"].get("completion_tokens") or 0),
                            "total_tokens": int(evt.data["usage"].get("total_tokens") or 0),
                        }

            if not retrieval_meta and retriever.last_result is not None:
                rr = retriever.last_result
                retrieval_meta = {
                    "dense_hits": rr.dense_hits,
                    "fts_hits": rr.fts_hits,
                    "fused_candidates": rr.fused_candidates,
                    "verified_candidates": rr.verified_candidates,
                    "reranked_survivors": rr.reranked_survivors,
                    "passage_count": len(rr.passages),
                    "context_tokens": rr.total_tokens,
                }

            for k in total_usage:
                total_usage[k] += usage[k]

            q_total_ms = round((time.perf_counter() - q_start) * 1000.0, 2)
            req_docs = [s["doc_id"] for s in q.get("required_spans", [])]
            traces.append(
                redact_retrieval_trace(
                    question_id=q["question_id"],
                    category=q["category"],
                    expected_outcome=q["expected_outcome"],
                    observed_outcome=observed_outcome,
                    citations=citations,
                    retrieval_metadata=retrieval_meta,
                    required_doc_ids=req_docs,
                    chunk_doc_map=chunk_doc_map,
                    stage_timings_ms={
                        "retrieval_ms": retriever.last_ms,
                        "first_token_ms": first_token_ms if first_token_ms is not None else q_total_ms,
                        "total_ms": q_total_ms,
                    },
                    usage=usage,
                )
            )

        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "split": args.split,
            "question_count": len(traces),
            "checksums": manifest["checksums"],
            "models": {
                "structure": cfg.STRUCTURE_MODEL,
                "conflict": cfg.CONFLICT_MODEL,
                "answer": cfg.ANSWER_MODEL,
                "embedding": cfg.EMBEDDING_MODEL,
                "rerank": cfg.RERANK_MODEL,
                "embedding_dimension": cfg.EMBEDDING_DIMENSION,
            },
            "prompts": {
                "grounded_answer_sha256_16": _prompt_fingerprint(GROUNDED_ANSWER_SYSTEM_PROMPT),
                "condense_query_sha256_16": _prompt_fingerprint(CONDENSE_QUERY_SYSTEM_PROMPT),
            },
            "tokenizer_id": _tokenizer_id(tokenizer),
            "ingest_embed_ms": ingest_ms,
            "total_tokens": total_usage,
            "traces": traces,
        }
    finally:
        await provider.aclose()
        await qdrant.close()
        await close_pool(pool)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Opt-in live-provider RAG benchmark runner (never runs under pytest)."
    )
    parser.add_argument(
        "--run-live-provider",
        action="store_true",
        help="Explicit opt-in required alongside WIKIME_RUN_LIVE_BENCHMARK=1.",
    )
    parser.add_argument("--split", choices=("dev", "heldout"), default="dev")
    parser.add_argument("--allow-heldout-release-eval", action="store_true")
    parser.add_argument("--bench-dir", default=str(_DEFAULT_BENCH_DIR))
    parser.add_argument("--postgres-url", default="")
    parser.add_argument("--qdrant-url", default="")
    parser.add_argument("--collection-name", default="")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--output", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        validate_opt_in(
            run_live_provider=args.run_live_provider,
            split=args.split,
            allow_heldout_release_eval=args.allow_heldout_release_eval,
        )
    except BenchmarkOptInError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    report = asyncio.run(run_live_benchmark(args))
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
        print(f"Wrote redacted benchmark report ({report['question_count']} questions) to {out_path}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
