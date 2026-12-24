#!/usr/bin/env python3
"""V1_053 Ablation Evaluation Runner (Assistant Phase 3.4 + Ingestion Phase 6.2).

Zero private data and zero paid LLM calls. Measures BOTH:
1. **Planner ablation** (``QUERY_PLANNER_MODE=off`` vs ``conditional``):
   recall, personal-scope precision, personal-scope recall, and false personal/general
   fallbacks over a synthetic indirect/multipart/personal evaluation set using the real
   ``ConditionalQueryPlanner``.
2. **Enrichment recall ablation** (Ingestion Phase 6.2):
   progressive comparison across:
   - ``(a) chunks_only``
   - ``(b) plus_heading_prefixes``
   - ``(c) plus_structural_units``
   - ``(d) plus_section_summaries``
   using the real ``section_builder``, ``section_chunker``, and ``retrieval_aids`` modules
   with a uniform lexical + exact-identifier scorer reporting Recall@1, Recall@3, MRR,
   and stage-over-stage lift.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
AI_ROOT = REPO_ROOT / "services" / "wikime-ai"
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from app.chunking.section_chunker import (
    SectionChunk,
    SectionInput,
    chunk_sections,
    extract_identifiers,
)
from app.ingestion.retrieval_aids import (
    build_section_summary_record,
    should_generate_section_summary,
)
from app.ingestion.section_builder import build_sections_and_structural_units
from app.rag.question_planner import ConditionalQueryPlanner, PlannerMode

_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
        "from", "had", "has", "have", "how", "i", "in", "is", "it", "me", "my", "of",
        "on", "or", "the", "this", "that", "to", "was", "were", "what", "when", "where",
        "which", "who", "why", "with", "would", "any", "about", "tell", "show", "list",
        "also", "both", "compare", "between", "difference", "vs", "there", "saved",
    }
)


def _tokens(text: str) -> set[str]:
    return {
        tok.casefold()
        for tok in _WORD_RE.findall(text or "")
        if len(tok) >= 2 and tok.casefold() not in _STOPWORDS
    }


# ---------------------------------------------------------------------------
# Part A: Planner ablation (Assistant Phase 3.4)
# ---------------------------------------------------------------------------

_PLANNER_SYNTHETIC_DOCS: tuple[dict[str, str], ...] = (
    {
        "id": "deploy_guide",
        "text": "Deployment runbook: podman compose pull and systemctl restart wikime-backend. Target host alpha-home-01.",
    },
    {
        "id": "backup_policy",
        "text": "Database backup policy: daily pg_dump encrypted exports stored in alpha-database-backups bucket.",
    },
    {
        "id": "travel_wishlist",
        "text": "Kyoto autumn wishlist: visit Fushimi Inari early morning and reserve ryokan near Arashiyama.",
    },
    {
        "id": "camera_gear",
        "text": "Photography kit: Fujifilm X-T5 body with XF 23mm f/1.4 lens and ND8 filter.",
    },
    {
        "id": "coffee_notes",
        "text": "Pour-over recipe: 18g medium-fine Ethiopian beans, 300ml water at 93C, 45s bloom.",
    },
    {
        "id": "incident_ticket",
        "text": "Ticket OPS-412: rotated TLS certificate after staging ingress timeout on port 8443.",
    },
)

_PLANNER_EVAL_SET: tuple[dict[str, Any], ...] = (
    {
        "id": "P01",
        "query": "Compare my deployment runbook and my database backup policy",
        "history": (),
        "is_personal": True,
        "expected_docs": ("deploy_guide", "backup_policy"),
    },
    {
        "id": "P02",
        "query": "What is in my Kyoto wishlist as well as my camera gear notes?",
        "history": (),
        "is_personal": True,
        "expected_docs": ("travel_wishlist", "camera_gear"),
    },
    {
        "id": "P03",
        "query": "Did I note anything about ticket OPS-412?",
        "history": (),
        "is_personal": True,
        "expected_docs": ("incident_ticket",),
    },
    {
        "id": "P04",
        "query": "What about that earlier setup?",
        "history": (
            {"role": "user", "content": "Show my pour-over coffee recipe."},
            {"role": "assistant", "content": "Your note lists 18g Ethiopian beans at 93C."},
        ),
        "is_personal": True,
        "expected_docs": ("coffee_notes",),
    },
    {
        "id": "P05",
        "query": "Show my OPS-412 incident and also my backup bucket name",
        "history": (),
        "is_personal": True,
        "expected_docs": ("incident_ticket", "backup_policy"),
    },
    {
        "id": "P06",
        "query": "Places I had wishlisted for autumn?",
        "history": (),
        "is_personal": True,
        "expected_docs": ("travel_wishlist",),
    },
    {
        "id": "P07",
        "query": "What is the boiling point of water in Celsius?",
        "history": (),
        "is_personal": False,
        "expected_docs": (),
    },
    {
        "id": "P08",
        "query": "How do I reverse a Python list in place?",
        "history": (),
        "is_personal": False,
        "expected_docs": (),
    },
    {
        "id": "P09",
        "query": "In my opinion, should microservices use REST or gRPC?",
        "history": (),
        "is_personal": False,
        "expected_docs": (),
    },
)

_FAKE_PLANNER_HINTS: dict[str, dict[str, Any]] = {
    "Compare my deployment runbook and my database backup policy": {
        "requested_parts": [
            {"label": "deploy", "query": "deployment runbook alpha-home-01"},
            {"label": "backup", "query": "database backup policy alpha-database-backups"},
        ],
        "variants": ["podman compose deployment runbook", "encrypted pg_dump backup"],
        "is_personal_question": True,
    },
    "What is in my Kyoto wishlist as well as my camera gear notes?": {
        "requested_parts": [
            {"label": "travel", "query": "Kyoto wishlist Fushimi Inari"},
            {"label": "camera", "query": "camera gear Fujifilm lens"},
        ],
        "variants": ["Kyoto ryokan travel", "photography kit X-T5"],
        "is_personal_question": True,
    },
    "What about that earlier setup?": {
        "requested_parts": [
            {"label": "coffee", "query": "pour-over coffee recipe Ethiopian beans 93C"},
        ],
        "variants": ["coffee bloom 300ml"],
        "is_personal_question": True,
    },
    "Show my OPS-412 incident and also my backup bucket name": {
        "requested_parts": [
            {"label": "incident", "query": "OPS-412 TLS certificate staging ingress", "exact_identifiers": ["OPS-412"]},
            {"label": "backup", "query": "backup bucket alpha-database-backups"},
        ],
        "variants": ["OPS-412 timeout", "daily pg_dump bucket"],
        "is_personal_question": True,
    },
}


async def _fake_query_model(_system: str, user_prompt: str) -> str:
    match = re.search(r"<user_query>\s*(.*?)\s*</user_query>", user_prompt, flags=re.DOTALL)
    raw = match.group(1) if match else ""
    # Strip inner untrusted wrapper tags if present.
    raw = re.sub(r"</?untrusted_source_text>", "", raw).strip()
    raw = " ".join(raw.split())
    payload = _FAKE_PLANNER_HINTS.get(
        raw,
        {
            "requested_parts": [{"label": "primary", "query": raw}],
            "variants": [],
            "is_personal_question": None,
        },
    )
    return json.dumps(payload)


def _retrieve_planner_docs(query: str, exact_ids: Sequence[str], top_k: int = 1) -> list[str]:
    q_tokens = _tokens(query)
    scored: list[tuple[float, str]] = []
    for doc in _PLANNER_SYNTHETIC_DOCS:
        text = doc["text"]
        d_tokens = _tokens(text)
        lex = (len(q_tokens & d_tokens) / len(q_tokens)) if q_tokens else 0.0
        id_bonus = sum(0.5 for ident in exact_ids if ident.casefold() in text.casefold())
        score = lex + id_bonus
        if score >= 0.25:
            scored.append((score, doc["id"]))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [doc_id for _, doc_id in scored[:top_k]]


async def _eval_planner_mode(mode: PlannerMode) -> dict[str, Any]:
    planner = ConditionalQueryPlanner(
        query_model=_fake_query_model,
        planner_mode=mode,
    )
    recalls: list[float] = []
    tp = fp = fn = 0
    false_personal_fallbacks = 0
    false_general_fallbacks = 0
    llm_calls = 0

    for case in _PLANNER_EVAL_SET:
        plan = await planner.plan(case["query"], history=case["history"])
        if plan.planner_used_llm:
            llm_calls += 1

        pred_personal = bool(plan.is_personal_question)
        gold_personal = bool(case["is_personal"])
        if pred_personal and gold_personal:
            tp += 1
        elif pred_personal and not gold_personal:
            fp += 1
            false_personal_fallbacks += 1
        elif not pred_personal and gold_personal:
            fn += 1
            false_general_fallbacks += 1

        expected_docs = set(case["expected_docs"])
        if expected_docs:
            retrieved: set[str] = set()
            # Retrieve top-1 per planned part so decomposition directly governs recall.
            for part in plan.requested_parts:
                retrieved.update(
                    _retrieve_planner_docs(part.query, part.exact_identifiers, top_k=1)
                )
            recalls.append(len(retrieved & expected_docs) / len(expected_docs))

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    scope_recall = tp / (tp + fn) if (tp + fn) else 1.0
    mean_recall = sum(recalls) / len(recalls) if recalls else 0.0

    return {
        "planner_mode": mode,
        "query_count": len(_PLANNER_EVAL_SET),
        "retrieval_recall": round(mean_recall, 4),
        "personal_scope_precision": round(precision, 4),
        "personal_scope_recall": round(scope_recall, 4),
        "false_personal_fallbacks": false_personal_fallbacks,
        "false_general_fallbacks": false_general_fallbacks,
        "llm_planner_calls": llm_calls,
    }


async def run_planner_ablation() -> dict[str, Any]:
    off_metrics = await _eval_planner_mode("off")
    cond_metrics = await _eval_planner_mode("conditional")
    return {
        "off": off_metrics,
        "conditional": cond_metrics,
        "lift": {
            "retrieval_recall": round(
                cond_metrics["retrieval_recall"] - off_metrics["retrieval_recall"], 4
            ),
            "personal_scope_precision": round(
                cond_metrics["personal_scope_precision"] - off_metrics["personal_scope_precision"],
                4,
            ),
            "personal_scope_recall": round(
                cond_metrics["personal_scope_recall"] - off_metrics["personal_scope_recall"], 4
            ),
            "false_personal_fallbacks_delta": (
                cond_metrics["false_personal_fallbacks"] - off_metrics["false_personal_fallbacks"]
            ),
        },
    }


# ---------------------------------------------------------------------------
# Part B: Enrichment recall ablation (Ingestion Phase 6.2)
# ---------------------------------------------------------------------------

_ENRICHMENT_CORPUS_TITLE = "Engineering Handbook"
_ENRICHMENT_CORPUS_MD = """# Cloud Deployment Topology

Primary production host runs container workloads behind a reverse proxy with automatic TLS renewal.
Configuration lives in /etc/caddy/Caddyfile and uses internal bridge networking.

# Backup and Retention Schedule

| Service | Schedule | Bucket |
| --- | --- | --- |
| Primary DB | 02:00 UTC | alpha-vault-exports |
| Vector Snapshot | 03:30 UTC | qdrant-cold-archive |

# Incident Response Matrix

1. Ticket INC-774: rotate expired webhook signing key within 24 hours.
2. Ticket INC-819: verify read-only host probe before promotion.
3. 

# Local Development Checklist

Run unit tests locally before opening a pull request against the main branch.
Keep mock fixtures deterministic and free of private user notes.
"""

_ENRICHMENT_SECTION_SUMMARIES: dict[int, str] = {
    0: "Overview of production hosting, reverse proxy TLS certificates, and internal container networking.",
    1: "Automated offsite recovery cadence, cron times, and object storage archive targets for disaster recovery.",
    2: "Operational escalation tickets covering credential rotation, host readiness checks, and open checklist slots.",
    3: "Developer pre-merge verification workflow covering automated testing and synthetic fixture hygiene.",
}

_ENRICHMENT_QUERIES: tuple[dict[str, Any], ...] = (
    # Direct body query — passes at (a) chunks_only.
    {"id": "E01", "query": "internal bridge networking reverse proxy", "target_section": 0},
    # Exact identifier query — passes at (a) chunks_only.
    {"id": "E02", "query": "INC-774 webhook signing key", "target_section": 2},
    # Heading-context query — lifted at (b) plus_heading_prefixes.
    {"id": "E03", "query": "cloud deployment topology configuration", "target_section": 0},
    # Heading-context query — lifted at (b) plus_heading_prefixes.
    {"id": "E04", "query": "local development checklist unit tests", "target_section": 3},
    # Table-row unit query leveraging injected column header context — lifted at (c) plus_structural_units.
    {"id": "E05", "query": "columns bucket service alpha-vault-exports", "target_section": 1},
    # Summary routing query using high-level topic wording — lifted at (d) plus_section_summaries.
    {"id": "E06", "query": "automated offsite recovery cadence disaster recovery", "target_section": 1},
    # Summary routing query — lifted at (d) plus_section_summaries.
    {"id": "E07", "query": "developer pre-merge verification workflow fixture hygiene", "target_section": 3},
)


def _score_candidate_text(query: str, q_ids: Sequence[str], candidate_text: str) -> float:
    q_tokens = _tokens(query)
    if not q_tokens and not q_ids:
        return 0.0
    c_tokens = _tokens(candidate_text)
    c_lower = candidate_text.casefold()
    lex = (len(q_tokens & c_tokens) / len(q_tokens)) if q_tokens else 0.0
    id_hits = sum(1 for ident in q_ids if ident.casefold() in c_lower)
    id_bonus = (id_hits / len(q_ids)) * 0.6 if q_ids else 0.0
    return lex + id_bonus


def _rank_sections_for_stage(
    query: str,
    stage_records_by_section: Mapping[int, Sequence[str]],
) -> list[int]:
    q_ids = [ident.value for ident in extract_identifiers(query)]
    scored: list[tuple[float, int]] = []
    for sec_idx, texts in stage_records_by_section.items():
        best = max(
            (_score_candidate_text(query, q_ids, text) for text in texts),
            default=0.0,
        )
        if best > 0.0:
            scored.append((best, sec_idx))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [sec_idx for _, sec_idx in scored]


def _compute_ranking_metrics(
    stage_name: str,
    records_by_section: Mapping[int, Sequence[str]],
) -> dict[str, Any]:
    r1_hits = 0
    r3_hits = 0
    rr_sum = 0.0
    total = len(_ENRICHMENT_QUERIES)

    for case in _ENRICHMENT_QUERIES:
        ranking = _rank_sections_for_stage(case["query"], records_by_section)
        target = int(case["target_section"])
        if target in ranking[:1]:
            r1_hits += 1
        if target in ranking[:3]:
            r3_hits += 1
        if target in ranking:
            rr_sum += 1.0 / (ranking.index(target) + 1)

    return {
        "stage": stage_name,
        "query_count": total,
        "recall_at_1": round(r1_hits / total, 4),
        "recall_at_3": round(r3_hits / total, 4),
        "mrr": round(rr_sum / total, 4),
    }


def run_enrichment_ablation() -> dict[str, Any]:
    build = build_sections_and_structural_units(
        _ENRICHMENT_CORPUS_MD,
        document_title=_ENRICHMENT_CORPUS_TITLE,
        file_extension=".md",
    )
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
        for sec in build.sections
    ]
    chunks: list[SectionChunk] = chunk_sections(
        section_inputs,
        document_title=_ENRICHMENT_CORPUS_TITLE,
    )

    stage_a: dict[int, list[str]] = {}
    stage_b: dict[int, list[str]] = {}
    for ch in chunks:
        stage_a.setdefault(ch.section_index, []).append(ch.exact_text)
        stage_b.setdefault(ch.section_index, []).append(ch.retrieval_text)

    stage_c: dict[int, list[str]] = {k: list(v) for k, v in stage_b.items()}
    for unit in build.structural_units:
        sec_idx = int(unit["section_order"])
        stage_c.setdefault(sec_idx, []).append(str(unit["retrieval_text"]))

    stage_d: dict[int, list[str]] = {k: list(v) for k, v in stage_c.items()}
    summaries_enabled = should_generate_section_summary(
        build.total_tokens_est, len(build.sections)
    )
    summaries_built = 0
    if summaries_enabled:
        for sec in build.sections:
            sec_idx = int(sec["section_order"])
            summary_text = _ENRICHMENT_SECTION_SUMMARIES.get(sec_idx)
            if not summary_text:
                continue
            record = build_section_summary_record(
                summary_text=summary_text,
                section_order=sec_idx,
                is_retrieval_aid=True,
            )
            stage_d.setdefault(sec_idx, []).append(str(record["summary_text"]))
            summaries_built += 1

    metrics_list = [
        _compute_ranking_metrics("chunks_only", stage_a),
        _compute_ranking_metrics("plus_heading_prefixes", stage_b),
        _compute_ranking_metrics("plus_structural_units", stage_c),
        _compute_ranking_metrics("plus_section_summaries", stage_d),
    ]

    baseline = metrics_list[0]
    stages_with_lift: list[dict[str, Any]] = []
    for idx, item in enumerate(metrics_list):
        prev = metrics_list[idx - 1] if idx > 0 else item
        stages_with_lift.append(
            {
                **item,
                "lift_vs_prev": {
                    "recall_at_1": round(item["recall_at_1"] - prev["recall_at_1"], 4),
                    "recall_at_3": round(item["recall_at_3"] - prev["recall_at_3"], 4),
                    "mrr": round(item["mrr"] - prev["mrr"], 4),
                },
                "lift_vs_baseline": {
                    "recall_at_1": round(item["recall_at_1"] - baseline["recall_at_1"], 4),
                    "recall_at_3": round(item["recall_at_3"] - baseline["recall_at_3"], 4),
                    "mrr": round(item["mrr"] - baseline["mrr"], 4),
                },
            }
        )

    return {
        "corpus_stats": {
            "section_count": len(build.sections),
            "chunk_count": len(chunks),
            "structural_unit_count": len(build.structural_units),
            "summaries_enabled": summaries_enabled,
            "summaries_built": summaries_built,
        },
        "stages": stages_with_lift,
    }


def _render_markdown(report: Mapping[str, Any]) -> str:
    planner = report["planner_ablation"]
    enrichment = report["enrichment_ablation"]
    lines = [
        "# V1_053 Ablation Evaluation Report",
        "",
        f"- **Executed:** `{report['executed_at']}`",
        "- **Mode:** Synthetic offline deterministic (zero private data, zero paid LLM calls)",
        "",
        "## 1. Planner Ablation (Assistant Phase 3.4)",
        "",
        "| Mode | Recall | Personal Precision | Personal Recall | False Personal Fallbacks | False General Fallbacks | LLM Calls |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key in ("off", "conditional"):
        m = planner[key]
        lines.append(
            f"| `{m['planner_mode']}` | {m['retrieval_recall']:.4f} | {m['personal_scope_precision']:.4f} "
            f"| {m['personal_scope_recall']:.4f} | {m['false_personal_fallbacks']} "
            f"| {m['false_general_fallbacks']} | {m['llm_planner_calls']} |"
        )

    lines.extend(
        [
            "",
            f"- **Recall Lift (`conditional - off`):** `{planner['lift']['retrieval_recall']:+.4f}`",
            "",
            "## 2. Enrichment Recall Ablation (Ingestion Phase 6.2)",
            "",
            "| Stage | Recall@1 | Recall@3 | MRR | Lift R@1 (vs prev) | Lift R@3 (vs prev) | Lift MRR (vs baseline) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for st in enrichment["stages"]:
        lines.append(
            f"| `{st['stage']}` | {st['recall_at_1']:.4f} | {st['recall_at_3']:.4f} | {st['mrr']:.4f} "
            f"| {st['lift_vs_prev']['recall_at_1']:+.4f} | {st['lift_vs_prev']['recall_at_3']:+.4f} "
            f"| {st['lift_vs_baseline']['mrr']:+.4f} |"
        )
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run V1_053 Planner + Enrichment ablation evaluation (synthetic, offline)."
    )
    parser.add_argument(
        "--json-out",
        type=pathlib.Path,
        default=None,
        help="Optional output path for structured JSON report.",
    )
    parser.add_argument(
        "--markdown-out",
        type=pathlib.Path,
        default=None,
        help="Optional output path for markdown report.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    planner_report = asyncio.run(run_planner_ablation())
    enrichment_report = run_enrichment_ablation()
    report = {
        "executed_at": datetime.now(UTC).isoformat(),
        "planner_ablation": planner_report,
        "enrichment_ablation": enrichment_report,
    }

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.markdown_out is not None:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(_render_markdown(report), encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
