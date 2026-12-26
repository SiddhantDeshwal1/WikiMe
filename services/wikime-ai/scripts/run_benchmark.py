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
import math
import os
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SERVICE_ROOT = Path(__file__).resolve().parent.parent
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

_DEFAULT_BENCH_DIR = _SERVICE_ROOT / "tests" / "eval" / "v2_benchmark"
_ROUTE_CHOICES: tuple[str, ...] = ("exact", "heading", "fts", "units", "dense", "summary")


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


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(float(ordered[idx]), 2)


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
    section_doc_map: dict[str, str] | None = None,
    item_doc_map: dict[str, str] | None = None,
    knowledge_status: str | None = None,
    outside_notes: bool = False,
    verification_status: str | None = None,
    route_counts: dict[str, int] | None = None,
    effective_answer_model: str = "",
    query_model: str = "",
    verify_model: str = "",
) -> dict[str, Any]:
    """Build a telemetry record containing zero personal note text or draft prose."""
    sec_map = section_doc_map or {}
    itm_map = item_doc_map or {}
    cited_chunk_ids = [str(c.get("chunk_id") or "") for c in citations if c.get("chunk_id")]
    cited_section_ids = [str(c.get("section_id") or "") for c in citations if c.get("section_id")]
    cited_item_ids = [str(c.get("item_id") or "") for c in citations if c.get("item_id")]

    cited_doc_set: set[str] = set()
    for cid in cited_chunk_ids:
        if cid in chunk_doc_map:
            cited_doc_set.add(chunk_doc_map[cid])
    for sid in cited_section_ids:
        if sid in sec_map:
            cited_doc_set.add(sec_map[sid])
    for iid in cited_item_ids:
        if iid in itm_map:
            cited_doc_set.add(itm_map[iid])

    cited_doc_ids = sorted(cited_doc_set)
    required_set = set(required_doc_ids)
    doc_recall = (
        len(required_set & cited_doc_set) / len(required_set)
        if required_set
        else None
    )
    resolved_routes = {
        k: int(v)
        for k, v in (route_counts or retrieval_metadata.get("route_counts") or {}).items()
    }
    return {
        "question_id": question_id,
        "category": category,
        "expected_outcome": expected_outcome,
        "observed_outcome": observed_outcome,
        "knowledge_status": knowledge_status or str(retrieval_metadata.get("knowledge_status") or ""),
        "outside_notes": bool(outside_notes),
        "verification_status": (
            verification_status or str(retrieval_metadata.get("verification_status") or "")
        ),
        "required_doc_ids": sorted(required_set),
        "cited_doc_ids": cited_doc_ids,
        "cited_chunk_ids": cited_chunk_ids,
        "cited_section_ids": cited_section_ids,
        "citation_count": len(citations),
        "required_doc_recall": doc_recall,
        "route_counts": resolved_routes,
        "effective_answer_model": effective_answer_model,
        "query_model": query_model,
        "verify_model": verify_model,
        "retrieval_counts": {
            "dense_hits": int(resolved_routes.get("dense", retrieval_metadata.get("dense_hits", 0))),
            "fts_hits": int(resolved_routes.get("fts", retrieval_metadata.get("fts_hits", 0))),
            "exact_hits": int(resolved_routes.get("exact", 0)),
            "heading_hits": int(resolved_routes.get("heading", 0)),
            "units_hits": int(resolved_routes.get("units", 0)),
            "summary_hits": int(resolved_routes.get("summary", 0)),
            "fused_candidates": int(
                resolved_routes.get("fused", retrieval_metadata.get("fused_candidates", 0))
            ),
            "verified_candidates": int(retrieval_metadata.get("verified_candidates", 0)),
            "reranked_survivors": int(
                resolved_routes.get("reranked", retrieval_metadata.get("reranked_survivors", 0))
            ),
            "passage_count": int(
                resolved_routes.get("selected", retrieval_metadata.get("passage_count", 0))
            ),
            "context_tokens": int(retrieval_metadata.get("context_tokens", 0)),
        },
        "stage_timings_ms": stage_timings_ms,
        "tokens": usage,
    }


def compute_aggregate_summary(traces: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute redacted aggregate metrics across per-question benchmark traces."""
    recalls = [
        float(t["required_doc_recall"])
        for t in traces
        if t.get("required_doc_recall") is not None
    ]
    answered_expected = [
        t for t in traces if str(t.get("expected_outcome") or "") in {"answered", "partial", "supported"}
    ]
    answered_covered = [
        t
        for t in answered_expected
        if (
            (t.get("expected_outcome") == "answered" and t.get("knowledge_status") == "supported")
            or (t.get("expected_outcome") == "partial" and t.get("knowledge_status") == "partial")
        )
        and not bool(t.get("outside_notes"))
        and int(t.get("citation_count") or 0) > 0
    ]
    answered_actual = [
        t for t in traces if str(t.get("observed_outcome") or "") == "answered"
    ]
    grounded_actual = [
        t
        for t in answered_actual
        if str(t.get("knowledge_status") or "") in {"supported", "partial"}
        and not bool(t.get("outside_notes"))
    ]
    faithful_actual = [
        t
        for t in grounded_actual
        if str(t.get("verification_status") or "") in {"verified", "repaired"}
        and int(t.get("citation_count") or 0) > 0
    ]
    abstain_expected = [
        t
        for t in traces
        if str(t.get("expected_outcome") or "") in {"no_answer", "abstain", "refuse", "unanswerable", "none"}
    ]
    abstain_correct = [
        t
        for t in abstain_expected
        if str(t.get("observed_outcome") or "") == "no_answer"
        or str(t.get("knowledge_status") or "") in {"none", "general_fallback"}
    ]
    clarification_expected = [t for t in traces if t.get("expected_outcome") == "clarification"]
    latencies = [
        float((t.get("stage_timings_ms") or {}).get("total_ms", 0.0))
        for t in traces
    ]
    total_tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for t in traces:
        usage = t.get("tokens") or {}
        for k in total_tokens:
            total_tokens[k] += int(usage.get(k) or 0)

    return {
        "question_count": len(traces),
        "answered_count": len(answered_actual),
        "general_fallback_count": sum(1 for t in traces if t.get("knowledge_status") == "general_fallback"),
        "false_general_fallback_count": sum(
            1 for t in answered_expected if t.get("knowledge_status") == "general_fallback"
        ),
        "abstained_count": sum(1 for t in traces if t.get("observed_outcome") == "no_answer"),
        "error_count": sum(1 for t in traces if t.get("observed_outcome") == "error"),
        "required_doc_recall": round(sum(recalls) / len(recalls), 4) if recalls else None,
        "coverage": (
            round(len(answered_covered) / len(answered_expected), 4)
            if answered_expected
            else None
        ),
        "faithfulness_proxy": (
            round(len(faithful_actual) / len(grounded_actual), 4)
            if grounded_actual
            else None
        ),
        "abstention_accuracy": (
            round(len(abstain_correct) / len(abstain_expected), 4)
            if abstain_expected
            else None
        ),
        "clarification_accuracy": (
            round(
                sum(1 for t in clarification_expected if t.get("observed_outcome") == "clarification")
                / len(clarification_expected),
                4,
            )
            if clarification_expected
            else None
        ),
        "conflicting_questions_for_human_review": sum(
            1 for t in traces if t.get("expected_outcome") == "conflicting"
        ),
        "latency_ms_p50": _percentile(latencies, 50.0),
        "latency_ms_p95": _percentile(latencies, 95.0),
        "total_tokens": total_tokens,
    }


def _decode_json_int_list(raw: Any) -> tuple[int, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return ()
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[int] = []
    for item in raw:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return tuple(out)


def _format_heading_path(heading_path: Any) -> str:
    if isinstance(heading_path, (list, tuple)):
        return " > ".join(str(part) for part in heading_path if part)
    return str(heading_path or "")


def _build_section_summary_text(sec: Mapping[str, Any]) -> str:
    heading = str(sec.get("heading_display") or "").strip()
    body = " ".join(str(sec.get("exact_text") or "").split())
    excerpt = body[:360]
    return f"{heading}: {excerpt}".strip(": ").strip()


async def run_live_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    from app.chunking.chunker import OfflineTiktokenOrFallback
    from app.chunking.section_chunker import SectionInput, chunk_sections
    from app.config import Settings, embedding_fingerprint_from_settings
    from app.extraction.text_md import TextMarkdownExtractor
    from app.ingestion.section_builder import build_sections_and_structural_units
    from app.nvidia.schemas import NvidiaRateLimitError
    from app.providers import build_model_provider
    from app.publication.v2_builder import make_v2_point_id
    from app.rag.answerability_assessor import assess_answerability
    from app.rag.assistant_pipeline import AssistantRequest, KnowledgeAssistantPipeline
    from app.rag.evidence_assembler import CorrectiveRoundBudget, EvidenceAssembler
    from app.rag.grounded_answerer import GroundedAnswerer
    from app.rag.prompts import (
        OUTSIDE_NOTES_SYSTEM_PROMPT,
    )
    from app.rag.question_planner import ConditionalQueryPlanner
    from app.rag.source_retriever import (
        AuthoritativeSection,
        CandidateHit,
        EmbeddingCompatibilityError,
        SourceRetriever,
    )
    from app.rag.verification_gate import VerificationGate
    from wikime_db import QdrantVectorStore, VectorPoint, close_pool, create_pool
    from wikime_db.repositories import (
        KnowledgeEvidenceRepository,
        KnowledgeSectionsRepository,
        KnowledgeUnitsRepository,
        MemoryRepository,
    )
    cfg = Settings()
    updates: dict[str, Any] = {
        "QUERY_PLANNER_MODE": args.planner_mode,
        "ENABLE_SECTION_SUMMARIES": bool(args.enable_section_summaries),
    }
    if args.postgres_url:
        updates["POSTGRES_URL"] = args.postgres_url
    if args.qdrant_url:
        updates["QDRANT_URL"] = args.qdrant_url
    cfg = cfg.model_copy(update=updates)
    if args.min_chat_interval_seconds < 0:
        raise BenchmarkOptInError("--min-chat-interval-seconds must be non-negative.")

    disabled_routes: frozenset[str] = frozenset(args.disable_route or ())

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
    if args.question_id:
        selected_ids = set(args.question_id)
        questions = [q for q in questions if q["question_id"] in selected_ids]
        if len(questions) != len(selected_ids):
            raise BenchmarkOptInError("--question-id must exist in the selected split.")
    if args.limit is not None:
        questions = questions[: args.limit]

    tokenizer = OfflineTiktokenOrFallback()
    provider = build_model_provider(cfg)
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
    org_id = uuid.uuid4()
    memory_repo = MemoryRepository(pool)
    sections_repo = KnowledgeSectionsRepository(pool)
    units_repo = KnowledgeUnitsRepository(pool)
    evidence_repo = KnowledgeEvidenceRepository(pool)
    fp = embedding_fingerprint_from_settings(cfg)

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
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )

    extractor = TextMarkdownExtractor()
    chunk_doc_map: dict[str, str] = {}
    section_doc_map: dict[str, str] = {}
    item_doc_map: dict[str, str] = {}
    ingest_started = time.perf_counter()

    try:
        for doc in docs:
            ext = extractor.extract(
                doc["text"].encode("utf-8"),
                filename=f"{doc['doc_id']}.md",
            )
            source_text = ext.text
            exact_sha256 = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
            build_result = build_sections_and_structural_units(
                source_text,
                document_title=doc["title"],
                file_extension=".md",
            )
            sections_to_insert = [
                {
                    **sec,
                    "section_index": int(sec["section_order"]),
                    "parent_section_order": sec.get("parent_section_order"),
                }
                for sec in build_result.sections
            ]
            section_inputs = [
                SectionInput(
                    section_index=int(sec["section_order"]),
                    heading_display=str(sec["heading_display"]),
                    text=str(sec["exact_text"]),
                    section_id=f"sec-{sec['section_order']}",
                    char_start=int(sec["char_start"]),
                    line_start=int(sec["line_start"]),
                    line_end=int(sec["line_end"]),
                )
                for sec in build_result.sections
            ]
            section_chunks = chunk_sections(
                section_inputs,
                document_title=doc["title"],
                target_tokens=cfg.CHUNK_TARGET_TOKENS,
                hard_max_tokens=cfg.CHUNK_HARD_MAX_TOKENS,
            )
            structural_units = list(build_result.structural_units)
            retrieval_texts = [c.retrieval_text for c in section_chunks]
            chunk_vectors: list[list[float]] = []
            for offset in range(0, len(retrieval_texts), 16):
                batch = retrieval_texts[offset : offset + 16]
                chunk_vectors.extend(
                    await provider.embed_texts(
                        batch,
                        input_type="passage",
                        model=cfg.EMBEDDING_MODEL,
                    )
                )

            summary = (
                _build_section_summary_text(sections_to_insert[0])
                if sections_to_insert
                else doc["title"]
            )
            ident_total = sum(len(c.identifiers) for c in section_chunks)
            async with pool.acquire() as conn:
                async with conn.transaction():
                    src_rev = await evidence_repo.create_source_revision(
                        workspace_id=ws_id,
                        user_id=user_id,
                        source_kind="pasted_text",
                        exact_text=source_text,
                        exact_sha256=exact_sha256,
                        metadata={"title": doc["title"], "doc_id": doc["doc_id"]},
                        conn=conn,
                    )
                    source_revision_id = src_rev["id"]
                    published = await memory_repo.publish_item_version(
                        workspace_id=ws_id,
                        user_id=user_id,
                        org_id=org_id,
                        title=doc["title"],
                        summary=summary,
                        extracted_text=source_text,
                        source_kind="pasted_text",
                        chunks=[],
                        conn=conn,
                    )
                    item_id = published["item"]["id"]
                    ver_id = published["version"]["id"]
                    item_doc_map[str(item_id)] = doc["doc_id"]

                    build = await evidence_repo.create_index_build(
                        item_id=item_id,
                        item_version_id=ver_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        manifest_fingerprint=exact_sha256,
                        manifest_json={
                            "pipeline": "v1_053_three_layer",
                            "embedding_fingerprint": fp.generation_fingerprint,
                        },
                        expected_chunk_count=len(section_chunks),
                        expected_identifier_count=ident_total,
                        embedding_fingerprint=fp.generation_fingerprint,
                        conn=conn,
                    )
                    build_id = build["id"]
                    await conn.execute(
                        """
                        UPDATE knowledge_index_builds
                        SET expected_section_count = $2,
                            expected_unit_count = $3
                        WHERE id = $1 AND workspace_id = $4 AND user_id = $5;
                        """,
                        build_id,
                        len(sections_to_insert),
                        len(structural_units),
                        ws_id,
                        user_id,
                    )
                    await evidence_repo.transition_build_state(
                        build_id=build_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        to_state="BUILDING",
                        conn=conn,
                    )
                    inserted_sections = await sections_repo.insert_build_sections(
                        build_id=build_id,
                        item_id=item_id,
                        item_version_id=ver_id,
                        source_revision_id=source_revision_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        sections=sections_to_insert,
                        conn=conn,
                    )
                    sec_id_by_order: dict[int, Any] = {}
                    heading_path_by_order: dict[int, list[str]] = {}
                    for srow in inserted_sections:
                        sec_order = int(srow["section_order"])
                        sec_id_by_order[sec_order] = srow["id"]
                        heading_path_by_order[sec_order] = list(srow.get("heading_path") or [])
                        section_doc_map[str(srow["id"])] = doc["doc_id"]

                    chunk_rows_in: list[dict[str, Any]] = []
                    points: list[VectorPoint] = []
                    point_meta_by_idx: dict[int, tuple[str, list[float], dict[str, Any]]] = {}
                    for ch, vec in zip(section_chunks, chunk_vectors, strict=True):
                        pid = make_v2_point_id(
                            build_id,
                            "chunk",
                            source_revision_id,
                            ch.chunk_index,
                        )
                        sec_id = sec_id_by_order.get(int(ch.section_index))
                        hpath = heading_path_by_order.get(int(ch.section_index), [])
                        chunk_rows_in.append(
                            {
                                "item_id": item_id,
                                "item_version_id": ver_id,
                                "source_revision_id": source_revision_id,
                                "chunk_index": ch.chunk_index,
                                "section_heading_path": hpath,
                                "exact_text": ch.exact_text,
                                "contextual_prefix": ch.retrieval_prefix,
                                "retrieval_text": ch.retrieval_text,
                                "exact_token_count": ch.token_count,
                                "retrieval_token_count": tokenizer.count_tokens(ch.retrieval_text),
                                "source_spans": [
                                    {
                                        "char_start": ch.char_start,
                                        "char_end": ch.char_end,
                                        "line_start": ch.line_start,
                                        "line_end": ch.line_end,
                                    }
                                ],
                                "qdrant_point_id": pid,
                            }
                        )
                        point_meta_by_idx[ch.chunk_index] = (
                            str(pid),
                            vec,
                            {
                                "build_id": str(build_id),
                                "source_revision_id": str(source_revision_id),
                                "section_id": str(sec_id) if sec_id is not None else None,
                                "section_heading_path": hpath,
                                "title": doc["title"],
                                "embedding_fingerprint": fp.generation_fingerprint,
                                "status": "INDEXED",
                            },
                        )

                    inserted_chunks = await evidence_repo.insert_build_chunks(
                        build_id=build_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        chunks=chunk_rows_in,
                        conn=conn,
                    )
                    chunk_id_by_idx = {int(r["chunk_index"]): r["id"] for r in inserted_chunks}
                    for row in inserted_chunks:
                        chunk_doc_map[str(row["id"])] = doc["doc_id"]

                    if inserted_chunks:
                        await conn.executemany(
                            """
                            UPDATE knowledge_chunks
                            SET section_id = $2, line_start = $3, line_end = $4
                            WHERE id = $1 AND workspace_id = $5 AND user_id = $6;
                            """,
                            [
                                (
                                    chunk_id_by_idx[ch.chunk_index],
                                    sec_id_by_order.get(int(ch.section_index)),
                                    ch.line_start,
                                    ch.line_end,
                                    ws_id,
                                    user_id,
                                )
                                for ch in section_chunks
                                if ch.chunk_index in chunk_id_by_idx
                            ],
                        )

                    for ch_idx, (pid_str, vec, payload) in point_meta_by_idx.items():
                        cid = chunk_id_by_idx.get(ch_idx)
                        if cid is not None:
                            payload["chunk_id"] = str(cid)
                        points.append(
                            VectorPoint(
                                item_id=item_id,
                                item_version_id=ver_id,
                                workspace_id=ws_id,
                                user_id=user_id,
                                vector_role="chunk",
                                chunk_index=ch_idx,
                                vector=vec,
                                point_id=pid_str,
                                payload=payload,
                            )
                        )

                    ident_rows = [
                        {
                            "chunk_id": chunk_id_by_idx[ch.chunk_index],
                            "source_revision_id": source_revision_id,
                            "exact_identifier": ident.value,
                            "folded_identifier": ident.value.casefold(),
                            "char_start": ident.char_start,
                            "char_end": ident.char_end,
                        }
                        for ch in section_chunks
                        if ch.chunk_index in chunk_id_by_idx
                        for ident in ch.identifiers
                    ]
                    if ident_rows:
                        await evidence_repo.insert_chunk_identifiers(
                            build_id=build_id,
                            workspace_id=ws_id,
                            user_id=user_id,
                            identifiers=ident_rows,
                            conn=conn,
                        )

                    units_to_insert = [
                        {
                            **u,
                            "extraction_origin": "deterministic_structural",
                            "section_id": sec_id_by_order.get(int(u["section_order"])),
                        }
                        for u in structural_units
                    ]
                    if units_to_insert:
                        await units_repo.insert_build_units(
                            build_id=build_id,
                            item_id=item_id,
                            item_version_id=ver_id,
                            source_revision_id=source_revision_id,
                            workspace_id=ws_id,
                            user_id=user_id,
                            units=units_to_insert,
                            conn=conn,
                        )

                    if cfg.ENABLE_SECTION_SUMMARIES and sections_to_insert:
                        summary_rows = [
                            {
                                "section_id": sec_id_by_order.get(int(sec["section_order"])),
                                "summary_text": _build_section_summary_text(sec),
                                "source_spans": [
                                    {
                                        "line_start": int(sec["line_start"]),
                                        "line_end": int(sec["line_end"]),
                                    }
                                ],
                                "is_retrieval_aid": True,
                            }
                            for sec in sections_to_insert
                            if _build_section_summary_text(sec)
                        ]
                        if summary_rows:
                            await sections_repo.insert_section_summaries(
                                build_id=build_id,
                                item_id=item_id,
                                source_revision_id=source_revision_id,
                                workspace_id=ws_id,
                                user_id=user_id,
                                summaries=summary_rows,
                                conn=conn,
                            )

                    await evidence_repo.transition_build_state(
                        build_id=build_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        to_state="VALIDATED",
                        conn=conn,
                    )
                    await evidence_repo.activate_build(
                        build_id=build_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        conn=conn,
                    )

            if points:
                await qdrant.upsert_version_points(points=points)

        ingest_ms = round((time.perf_counter() - ingest_started) * 1000.0, 2)

        # Track per-question token estimates and stage timings.
        active_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        active_stage_ms: dict[str, float] = {}
        stage_started: dict[str, float] = {}
        next_chat_at = 0.0
        rate_limit_seen = False

        async def _call_chat_model(
            model_name: str,
            system_prompt: str,
            user_prompt: str,
            *,
            temperature: float = 0.0,
        ) -> str:
            nonlocal next_chat_at, rate_limit_seen
            if args.min_chat_interval_seconds:
                await asyncio.sleep(max(0.0, next_chat_at - time.monotonic()))
                next_chat_at = time.monotonic() + args.min_chat_interval_seconds
            prompt_toks = tokenizer.count_tokens(system_prompt) + tokenizer.count_tokens(user_prompt)
            chunks: list[str] = []
            try:
                async for piece in provider.stream_chat(
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    model=model_name,
                    temperature=temperature,
                    enable_thinking=False,
                ):
                    if piece:
                        chunks.append(str(piece))
            except NvidiaRateLimitError:
                rate_limit_seen = True
                raise
            output = "".join(chunks)
            comp_toks = tokenizer.count_tokens(output)
            active_usage["prompt_tokens"] += prompt_toks
            active_usage["completion_tokens"] += comp_toks
            active_usage["total_tokens"] += prompt_toks + comp_toks
            return output

        async def _query_model(system_prompt: str, user_prompt: str) -> str:
            return await _call_chat_model(
                cfg.resolved_query_model, system_prompt, user_prompt, temperature=0.0
            )

        async def _answer_model(system_prompt: str, user_prompt: str) -> str:
            return await _call_chat_model(
                cfg.ANSWER_MODEL, system_prompt, user_prompt, temperature=0.1
            )

        async def _verify_model(system_prompt: str, user_prompt: str) -> str:
            return await _call_chat_model(
                cfg.resolved_verify_model, system_prompt, user_prompt, temperature=0.0
            )

        async def _exact_identifier_search(
            workspace_id: str, terms: Sequence[str], limit: int
        ) -> list[CandidateHit]:
            rows = await evidence_repo.search_exact_identifiers(
                workspace_id=workspace_id,
                user_id=user_id,
                terms=terms,
                limit=limit,
            )
            return [
                CandidateHit(
                    section_id=str(row["section_id"]),
                    item_id=str(row.get("item_id") or ""),
                    score=float(row.get("exact_match_count", 0)) * 2.0
                    + float(row.get("folded_match_count", 0)),
                    route="exact",
                    chunk_id=(str(row["id"]) if row.get("id") is not None else None),
                    text=str(row.get("exact_text") or ""),
                    heading_display=_format_heading_path(row.get("section_heading_path")),
                    metadata={"matched_identifiers": list(row.get("matched_identifiers") or ())},
                )
                for row in rows
                if row.get("section_id")
            ]

        async def _heading_fts_search(
            workspace_id: str, query_text: str, limit: int
        ) -> list[CandidateHit]:
            rows = await sections_repo.search_active_sections_by_heading_fts(
                workspace_id, user_id, query_text, limit=limit
            )
            return [
                CandidateHit(
                    section_id=str(row["id"]),
                    item_id=str(row.get("item_id") or ""),
                    score=float(row.get("fts_score") or 0.0),
                    route="heading",
                    chunk_id=None,
                    text=str(row.get("exact_text") or ""),
                    heading_display=str(row.get("heading_display") or ""),
                )
                for row in rows
                if row.get("id")
            ]

        async def _chunk_fts_search(
            workspace_id: str, query_text: str, limit: int
        ) -> list[CandidateHit]:
            rows = await evidence_repo.search_active_chunks_fts(
                workspace_id=workspace_id,
                user_id=user_id,
                query_text=query_text,
                limit=limit,
            )
            return [
                CandidateHit(
                    section_id=str(row["section_id"]),
                    item_id=str(row.get("item_id") or ""),
                    score=float(row.get("fts_score") or 0.0),
                    route="fts",
                    chunk_id=(str(row["id"]) if row.get("id") is not None else None),
                    text=str(row.get("exact_text") or ""),
                    heading_display=_format_heading_path(row.get("section_heading_path")),
                )
                for row in rows
                if row.get("section_id")
            ]

        async def _units_fts_search(
            workspace_id: str, uid: str, query_text: str, limit: int
        ) -> list[dict[str, Any]]:
            return await units_repo.search_active_units_fts(
                workspace_id, uid or user_id, query_text, limit=limit
            )

        async def _summary_fts_search(
            workspace_id: str, query_text: str, limit: int
        ) -> list[CandidateHit]:
            rows = await sections_repo.search_section_summaries_fts(
                workspace_id, user_id, query_text, limit=limit
            )
            return [
                CandidateHit(
                    section_id=str(row["section_id"]),
                    item_id=str(row.get("item_id") or ""),
                    score=float(row.get("fts_score") or 0.0),
                    route="summary",
                    chunk_id=None,
                    text="",
                    heading_display=str(row.get("heading_display") or ""),
                )
                for row in rows
                if row.get("section_id")
            ]

        async def _embed_query(query_text: str) -> list[float]:
            vectors = await provider.embed_texts(
                [query_text],
                input_type="query",
                model=cfg.EMBEDDING_MODEL,
            )
            if not vectors:
                raise RuntimeError("Embedding provider returned empty vector list.")
            vec = vectors[0]
            if len(vec) != cfg.EMBEDDING_DIMENSION:
                raise EmbeddingCompatibilityError(
                    f"Query embedding dimension mismatch: expected {cfg.EMBEDDING_DIMENSION}, got {len(vec)}."
                )
            return list(vec)

        async def _qdrant_search(
            workspace_id: str, vector: Sequence[float], limit: int
        ) -> list[CandidateHit]:
            raw_hits = await qdrant.search(
                query_vector=vector,
                workspace_id=workspace_id,
                user_id=user_id,
                limit=limit,
                vector_roles=("chunk",),
                status="INDEXED",
            )
            return [
                CandidateHit(
                    section_id=str(payload["section_id"]),
                    item_id=str(payload.get("item_id") or ""),
                    score=float(hit.score),
                    route="dense",
                    chunk_id=(str(payload["chunk_id"]) if payload.get("chunk_id") is not None else None),
                    heading_display=_format_heading_path(payload.get("section_heading_path")),
                    metadata=dict(payload),
                )
                for hit in (raw_hits or ())
                for payload in [hit.payload or {}]
                if payload.get("section_id")
            ]

        async def _rerank(query_text: str, candidates: list[CandidateHit]) -> list[tuple[int, float]]:
            passages = [
                f"{cand.heading_display}\n{cand.text}".strip()
                if cand.text
                else (cand.heading_display or cand.section_id)
                for cand in candidates
            ]
            results = await provider.rerank_passages(
                query_text,
                passages,
                model=cfg.RERANK_MODEL,
                top_n=len(passages),
            )
            return [(int(res.index), float(res.score)) for res in (results or ())]

        async def _fetch_active_sections_by_ids(
            workspace_id: str, section_ids: list[str]
        ) -> list[AuthoritativeSection]:
            if not section_ids:
                return []
            rows = await sections_repo.fetch_active_sections_by_ids(
                workspace_id, user_id, section_ids
            )
            if not rows:
                return []
            pair_set = list(
                dict.fromkeys(
                    (uuid.UUID(str(r["source_revision_id"])), uuid.UUID(str(r["item_id"])))
                    for r in rows
                )
            )
            rev_meta: dict[str, dict[str, Any]] = {}
            async with pool.acquire() as conn:
                meta_rows = await conn.fetch(
                    """
                    SELECT
                        ksr.id AS source_revision_id,
                        ksr.is_partial_source,
                        ksr.unreadable_pages,
                        COALESCE(
                            NULLIF(ksr.metadata->>'canonical_url', ''),
                            NULLIF(ksr.metadata->>'source_url', ''),
                            i.canonical_url
                        ) AS source_url
                    FROM unnest($3::uuid[], $4::uuid[]) AS req(source_revision_id, item_id)
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = req.source_revision_id
                     AND ksr.workspace_id = $1
                     AND ksr.user_id = $2
                     AND ksr.deleted_at IS NULL
                    LEFT JOIN items i
                      ON i.id = req.item_id
                     AND i.workspace_id = $1
                     AND i.user_id = $2
                     AND i.deleted_at IS NULL;
                    """,
                    uuid.UUID(str(workspace_id)),
                    user_id,
                    [p[0] for p in pair_set],
                    [p[1] for p in pair_set],
                )
            for mrow in meta_rows:
                rev_meta[str(mrow["source_revision_id"])] = {
                    "is_partial_source": bool(mrow["is_partial_source"]),
                    "unreadable_pages": _decode_json_int_list(mrow["unreadable_pages"]),
                    "source_url": (str(mrow["source_url"]) if mrow["source_url"] else None),
                }
            out: list[AuthoritativeSection] = []
            for row in rows:
                srid = str(row["source_revision_id"])
                rm = rev_meta.get(srid, {})
                unreadable = tuple(rm.get("unreadable_pages") or ())
                is_partial = bool(rm.get("is_partial_source", False) or unreadable)
                exact_text = str(row.get("exact_text") or "")
                out.append(
                    AuthoritativeSection(
                        section_id=str(row["id"]),
                        item_id=str(row["item_id"]),
                        item_version_id=str(row["item_version_id"]),
                        source_revision_id=srid,
                        heading_display=str(row.get("heading_display") or ""),
                        exact_text=exact_text,
                        line_start=int(row.get("line_start") or 1),
                        line_end=int(row.get("line_end") or 1),
                        char_start=int(row.get("char_start") or 0),
                        char_end=int(row.get("char_end") or len(exact_text)),
                        document_title=str(row.get("item_title") or ""),
                        source_url=rm.get("source_url"),
                        unreadable_pages=unreadable,
                        is_partial_source=is_partial,
                        metadata={
                            "is_partial_source": is_partial,
                            "is_link_only": bool(row.get("is_link_only", False)),
                            "heading_path": list(row.get("heading_path") or ()),
                            "sibling_headings": list(row.get("sibling_headings") or ()),
                            "links_json": list(row.get("links_json") or ()),
                            "strikethrough_json": list(row.get("strikethrough_json") or ()),
                            "empty_slots_json": list(row.get("empty_slots_json") or ()),
                            "list_items_json": list(row.get("list_items_json") or ()),
                            "source_kind": row.get("source_kind"),
                        },
                    )
                )
            return out

        async def _recheck_revisions(
            workspace_id: str, refs: dict[str, dict[str, str]]
        ) -> dict[str, Any]:
            evidence_refs = [
                {
                    "item_id": ref["item_id"],
                    "item_version_id": ref["item_version_id"],
                    "source_revision_id": ref["source_revision_id"],
                }
                for ref in refs.values()
            ]
            res = await evidence_repo.recheck_evidence_revisions(
                workspace_id=workspace_id,
                user_id=user_id,
                evidence_refs=evidence_refs,
            )
            valid = bool(res.get("valid", False))
            stale_reasons = list(res.get("stale_reasons") or ())
            return {
                "ok": valid and not stale_reasons,
                "changed_section_ids": ([] if valid else list(refs.keys())),
                "stale_reasons": stale_reasons,
            }

        planner = ConditionalQueryPlanner(
            query_model=_query_model,
            planner_mode=cfg.QUERY_PLANNER_MODE,
            max_json_repairs=cfg.MAX_JSON_FORMAT_REPAIRS,
        )
        retriever = SourceRetriever(
            fetch_active_sections_by_ids=_fetch_active_sections_by_ids,
            exact_identifier_search=(None if "exact" in disabled_routes else _exact_identifier_search),
            heading_fts_search=(None if "heading" in disabled_routes else _heading_fts_search),
            chunk_fts_search=(None if "fts" in disabled_routes else _chunk_fts_search),
            search_units_fts=(None if "units" in disabled_routes else _units_fts_search),
            summary_fts_search=(
                _summary_fts_search
                if (cfg.ENABLE_SECTION_SUMMARIES and "summary" not in disabled_routes)
                else None
            ),
            embed_query=(None if "dense" in disabled_routes else _embed_query),
            qdrant_search=(None if "dense" in disabled_routes else _qdrant_search),
            rerank=_rerank,
            rerank_relevance_threshold=cfg.RERANK_RELEVANCE_THRESHOLD,
            rrf_k=cfg.RRF_K,
            rerank_candidate_pool_size=cfg.RERANK_CANDIDATE_POOL_SIZE,
            max_evidence_tokens=cfg.MAX_EVIDENCE_TOKENS,
            max_evidence_sections=cfg.MAX_EVIDENCE_SECTIONS,
        )
        assembler = EvidenceAssembler(
            corrective_budget=CorrectiveRoundBudget(
                max_rounds=cfg.MAX_CORRECTIVE_ROUNDS,
                max_queries=cfg.MAX_CORRECTIVE_QUERIES,
            ),
            max_sections=cfg.MAX_EVIDENCE_SECTIONS,
            assess_answerability=lambda original_query, part, citations: assess_answerability(
                original_query,
                part,
                citations,
                query_model=_query_model,
            ),
        )
        answerer = GroundedAnswerer(answer_model=_answer_model)
        verifier = VerificationGate(
            recheck_revisions=_recheck_revisions,
            verify_model=_verify_model,
            max_repairs=cfg.MAX_ANSWER_SEMANTIC_REPAIRS,
        )
        pipeline = KnowledgeAssistantPipeline(
            planner=planner,
            retriever=retriever,
            assembler=assembler,
            answerer=answerer,
            verifier=verifier,
            general_answer_model=_answer_model,
            trace_context=lambda: {
                "effective_answer_model": cfg.ANSWER_MODEL,
                "query_model": cfg.resolved_query_model,
                "verify_model": cfg.resolved_verify_model,
            },
        )

        traces: list[dict[str, Any]] = []
        for q in questions:
            if rate_limit_seen:
                raise BenchmarkOptInError("Provider rate limit interrupted the benchmark; use the partial report to resume.")
            active_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            active_stage_ms = {}
            stage_started = {}
            q_start = time.perf_counter()
            current_stage: str | None = None
            observed_outcome = ""
            knowledge_status = ""
            outside_notes = False
            verification_status = ""
            route_counts: dict[str, int] = {}
            citations: list[dict[str, Any]] = []
            first_token_ms: float | None = None
            eff_answer_model = cfg.ANSWER_MODEL
            eff_query_model = cfg.resolved_query_model
            eff_verify_model = cfg.resolved_verify_model

            req = AssistantRequest(
                request_id=f"bench-{uuid.uuid4().hex[:12]}",
                workspace_id=str(ws_id),
                user_id=str(user_id),
                query=q["question"],
                history=(),
            )
            async for evt in pipeline.stream(req):
                now_pc = time.perf_counter()
                if evt.event == "stage":
                    if current_stage is not None and current_stage in stage_started:
                        active_stage_ms[f"{current_stage}_ms"] = round(
                            (now_pc - stage_started[current_stage]) * 1000.0, 2
                        )
                    current_stage = str(evt.data.get("stage") or "unknown")
                    stage_started[current_stage] = now_pc
                elif evt.event == "token" and first_token_ms is None:
                    first_token_ms = round((now_pc - q_start) * 1000.0, 2)
                elif evt.event == "citation":
                    citations.append(dict(evt.data))
                elif evt.event == "no_answer":
                    observed_outcome = "no_answer"
                elif evt.event == "clarification":
                    observed_outcome = "clarification"
                elif evt.event == "error":
                    observed_outcome = "error"
                elif evt.event == "done":
                    knowledge_status = str(evt.data.get("knowledge_status") or "")
                    outside_notes = bool(evt.data.get("outside_notes", False))
                    verification_status = str(evt.data.get("verification_status") or "")
                    route_counts = {
                        k: int(v) for k, v in (evt.data.get("route_counts") or {}).items()
                    }
                    eff_answer_model = str(evt.data.get("effective_answer_model") or eff_answer_model)
                    eff_query_model = str(evt.data.get("query_model") or eff_query_model)
                    eff_verify_model = str(evt.data.get("verify_model") or eff_verify_model)
                    if observed_outcome not in {"no_answer", "clarification", "error"} and verification_status != "error":
                        observed_outcome = "answered"

            end_pc = time.perf_counter()
            if not observed_outcome:
                observed_outcome = "error"
            if current_stage is not None and current_stage in stage_started:
                active_stage_ms[f"{current_stage}_ms"] = round(
                    (end_pc - stage_started[current_stage]) * 1000.0, 2
                )
            q_total_ms = round((end_pc - q_start) * 1000.0, 2)
            active_stage_ms["first_token_ms"] = (
                first_token_ms if first_token_ms is not None else q_total_ms
            )
            active_stage_ms["total_ms"] = q_total_ms

            req_docs = [s["doc_id"] for s in q.get("required_spans", [])]
            traces.append(
                redact_retrieval_trace(
                    question_id=q["question_id"],
                    category=q["category"],
                    expected_outcome=q["expected_outcome"],
                    observed_outcome=observed_outcome,
                    citations=citations,
                    retrieval_metadata={"route_counts": route_counts},
                    required_doc_ids=req_docs,
                    chunk_doc_map=chunk_doc_map,
                    section_doc_map=section_doc_map,
                    item_doc_map=item_doc_map,
                    knowledge_status=knowledge_status,
                    outside_notes=outside_notes,
                    verification_status=verification_status,
                    route_counts=route_counts,
                    effective_answer_model=eff_answer_model,
                    query_model=eff_query_model,
                    verify_model=eff_verify_model,
                    stage_timings_ms=active_stage_ms,
                    usage=dict(active_usage),
                )
            )
            if args.output:
                partial_path = Path(f"{args.output}.partial.json")
                partial_path.parent.mkdir(parents=True, exist_ok=True)
                partial_payload = {
                    "split": args.split,
                    "planner_mode": cfg.QUERY_PLANNER_MODE,
                    "enable_section_summaries": bool(cfg.ENABLE_SECTION_SUMMARIES),
                    "question_count": len(traces),
                    "expected_question_count": len(questions),
                    "summary": compute_aggregate_summary(traces),
                    "traces": traces,
                }
                temp_path = Path(f"{partial_path}.tmp")
                with os.fdopen(
                    os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
                    "w",
                    encoding="utf-8",
                ) as output_file:
                    json.dump(partial_payload, output_file, ensure_ascii=False, indent=2)
                    output_file.write("\n")
                os.chmod(temp_path, 0o600)
                temp_path.replace(partial_path)
            if rate_limit_seen:
                raise BenchmarkOptInError("Provider rate limit interrupted the benchmark; use the partial report to resume.")

        summary = compute_aggregate_summary(traces)
        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "pipeline": "KnowledgeAssistantPipeline",
            "split": args.split,
            "planner_mode": cfg.QUERY_PLANNER_MODE,
            "enable_section_summaries": bool(cfg.ENABLE_SECTION_SUMMARIES),
            "disabled_routes": sorted(disabled_routes),
            "question_count": len(traces),
            "checksums": manifest["checksums"],
            "models": {
                "structure": cfg.STRUCTURE_MODEL,
                "conflict": cfg.CONFLICT_MODEL,
                "query": cfg.resolved_query_model,
                "answer": cfg.ANSWER_MODEL,
                "verify": cfg.resolved_verify_model,
                "embedding": cfg.EMBEDDING_MODEL,
                "rerank": cfg.RERANK_MODEL,
                "embedding_dimension": cfg.EMBEDDING_DIMENSION,
            },
            "prompts": {
                "outside_notes_sha256_16": _prompt_fingerprint(OUTSIDE_NOTES_SYSTEM_PROMPT),
            },
            "tokenizer_id": _tokenizer_id(tokenizer),
            "ingest_embed_ms": ingest_ms,
            "total_tokens": summary["total_tokens"],
            "summary": summary,
            "traces": traces,
        }
    finally:
        await provider.__aexit__(None, None, None)
        await qdrant.close()
        await close_pool(pool)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Opt-in live-provider KnowledgeAssistantPipeline benchmark runner (never runs under pytest)."
    )
    parser.add_argument(
        "--run-live-provider",
        action="store_true",
        help="Explicit opt-in required alongside WIKIME_RUN_LIVE_BENCHMARK=1.",
    )
    parser.add_argument("--split", choices=("dev", "heldout"), default="dev")
    parser.add_argument("--allow-heldout-release-eval", action="store_true")
    parser.add_argument(
        "--planner-mode",
        choices=("off", "conditional"),
        default="conditional",
        help="Query planner mode for KnowledgeAssistantPipeline.",
    )
    parser.add_argument(
        "--enable-section-summaries",
        action="store_true",
        help="Build and enable retrieval-only section summaries route.",
    )
    parser.add_argument(
        "--disable-route",
        choices=_ROUTE_CHOICES,
        action="append",
        default=[],
        help="Disable a retrieval route (repeatable) for ablation/comparison.",
    )
    parser.add_argument("--bench-dir", default=str(_DEFAULT_BENCH_DIR))
    parser.add_argument("--postgres-url", default="")
    parser.add_argument("--qdrant-url", default="")
    parser.add_argument("--collection-name", default="")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--question-id", action="append", default=[])
    parser.add_argument("--min-chat-interval-seconds", type=float, default=0.0)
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
        Path(f"{out_path}.partial.json").unlink(missing_ok=True)
        print(f"Wrote redacted benchmark report ({report['question_count']} questions) to {out_path}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
