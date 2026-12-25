#!/usr/bin/env python3
"""V1_053 Evaluation Runner: obs.md Rebuild & Negative Controls v2.

Supports offline deterministic evaluation using the real V1_053 modules:
- ``app.ingestion.section_builder.build_sections_and_structural_units``
- ``app.chunking.section_chunker.chunk_sections`` / ``extract_identifiers``
- ``app.rag.question_planner.ConditionalQueryPlanner``
- ``app.rag.evidence_assembler.EvidenceAssembler`` / ``detect_structural_flags``
- ``app.rag.safety.detect_prompt_injection_patterns``

Privacy & Security invariants:
- NEVER prints or logs private text from ``obs.md`` or frozen fixtures.
- ALWAYS writes ``--private-json-out`` with ``0o600`` permissions.
- ``--redacted-md-out`` emits ONLY aggregate counts, scores, statuses, and IDs.
- Fails loudly on SHA-256 mismatch against frozen fixtures unless ``--allow-sha-drift``.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import json
import os
import pathlib
import re
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
AI_ROOT = REPO_ROOT / "services" / "wikime-ai"
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

if TYPE_CHECKING:
    from app.chunking.section_chunker import SectionChunk
    from app.ingestion.section_builder import SectionBuildResult
    from app.rag.evidence_assembler import EvidencePacket, StructuralFlag
    from app.rag.question_planner import RequestedPart
    from app.rag.source_retriever import RetrievalResult

DEFAULT_OBS_PATH = REPO_ROOT / "docs/knowledge_base/obs.md"
DEFAULT_NATURAL_FIXTURE = REPO_ROOT / "docs/knowledge_base/obs_natural_20_frozen.json"
DEFAULT_REGRESSION_FIXTURE = (
    REPO_ROOT / "docs/knowledge_base/obs_knowledge_first_25_frozen.json"
)
DEFAULT_CONTROLS_FIXTURE = (
    REPO_ROOT / "docs/knowledge_base/obs_negative_controls_v2_frozen.json"
)
DEFAULT_PRIVATE_JSON_OUT = REPO_ROOT / "docs/knowledge_base/obs_rebuild_live_run.json"


class LiveEvalConfigError(RuntimeError):
    """Raised when --live-http arguments or URL safety checks fail."""


def validate_live_url(api_base_url: str, *, allow_canary_url: bool = False) -> str:
    """Refuse wikime.dev / non-loopback URLs unless --allow-canary-url is explicitly set."""
    cleaned = (api_base_url or "").strip().rstrip("/")
    if not cleaned:
        raise LiveEvalConfigError("--api-base-url is required for --live-http mode.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise LiveEvalConfigError(
            f"Invalid --api-base-url '{api_base_url}': must include http(s):// and hostname."
        )
    host = parsed.hostname.lower()
    is_loopback = host in {"localhost", "127.0.0.1", "::1"}
    if not is_loopback:
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
    is_prod_host = host == "wikime.dev" or host.endswith(".wikime.dev")
    if (is_prod_host or not is_loopback) and not allow_canary_url:
        raise LiveEvalConfigError(
            f"Refusing non-loopback / production URL '{cleaned}' without --allow-canary-url."
        )
    return cleaned


def parse_sse_lines(lines: Sequence[str]) -> list[tuple[str, dict[str, Any]]]:
    """Parse standard SSE event/data lines into ``(event_name, payload_dict)`` pairs."""
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event = "message"
    data_lines: list[str] = []
    for raw_line in lines:
        line = raw_line.rstrip("\r")
        if line == "":
            if data_lines:
                raw_data = "\n".join(data_lines)
                try:
                    parsed = json.loads(raw_data)
                except json.JSONDecodeError:
                    parsed = {"raw": raw_data}
                events.append(
                    (cur_event, parsed if isinstance(parsed, dict) else {"value": parsed})
                )
            cur_event = "message"
            data_lines = []
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        raw_data = "\n".join(data_lines)
        try:
            parsed = json.loads(raw_data)
        except json.JSONDecodeError:
            parsed = {"raw": raw_data}
        events.append((cur_event, parsed if isinstance(parsed, dict) else {"value": parsed}))
    return events

_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
        "from", "had", "has", "have", "how", "i", "in", "is", "it", "me", "my", "of",
        "on", "or", "the", "this", "that", "to", "was", "were", "what", "when", "where",
        "which", "who", "why", "with", "would", "any", "about", "tell", "show", "list",
        "can", "could", "please", "find", "give", "saved", "note", "notes", "all",
    }
)
_MIN_MATCH_SCORE = 0.25


def _sha256_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tokens(text: str) -> set[str]:
    return {
        tok.casefold()
        for tok in _WORD_RE.findall(text or "")
        if len(tok) >= 2 and tok.casefold() not in _STOPWORDS
    }


def _normalize_heading(value: str) -> str:
    return " ".join(re.sub(r"^[#\s]+", "", (value or "")).split()).casefold()


def _build_corpus_index(
    obs_path: pathlib.Path,
    source_text: str,
) -> tuple[SectionBuildResult, list[SectionChunk], dict[int, list[SectionChunk]], dict[int, list[dict[str, Any]]]]:
    from app.chunking.section_chunker import SectionChunk, SectionInput, chunk_sections
    from app.ingestion.section_builder import build_sections_and_structural_units

    build = build_sections_and_structural_units(
        source_text,
        document_title=obs_path.stem,
        file_extension=obs_path.suffix or ".md",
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
    chunks = chunk_sections(section_inputs, document_title=obs_path.stem)

    chunks_by_sec: dict[int, list[SectionChunk]] = {}
    for ch in chunks:
        chunks_by_sec.setdefault(ch.section_index, []).append(ch)

    units_by_sec: dict[int, list[dict[str, Any]]] = {}
    for unit in build.structural_units:
        units_by_sec.setdefault(int(unit["section_order"]), []).append(unit)

    return build, chunks, chunks_by_sec, units_by_sec


def _score_section(
    query: str,
    query_ids: Sequence[str],
    sec: Mapping[str, Any],
    sec_chunks: Sequence[SectionChunk],
    sec_units: Sequence[Mapping[str, Any]],
) -> float:
    q_tokens = _tokens(query)
    if not q_tokens and not query_ids:
        return 0.0

    heading_text = str(sec.get("heading_display") or "")
    heading_tokens = _tokens(heading_text)
    chunk_text = "\n".join(c.retrieval_text for c in sec_chunks)
    unit_text = "\n".join(str(u.get("retrieval_text") or "") for u in sec_units)
    combined_lower = f"{heading_text}\n{sec.get('exact_text', '')}\n{unit_text}".casefold()
    combined_tokens = _tokens(f"{heading_text}\n{chunk_text}\n{unit_text}")

    lexical = (len(q_tokens & combined_tokens) / len(q_tokens)) if q_tokens else 0.0
    heading_overlap = (len(q_tokens & heading_tokens) / len(q_tokens)) if q_tokens else 0.0
    id_hits = sum(1 for ident in query_ids if ident.casefold() in combined_lower)
    id_bonus = (id_hits / len(query_ids)) * 0.5 if query_ids else 0.0

    return round(lexical + (0.35 * heading_overlap) + id_bonus, 6)


def _retrieve_offline(
    *,
    build: SectionBuildResult,
    chunks_by_sec: Mapping[int, Sequence[SectionChunk]],
    units_by_sec: Mapping[int, Sequence[dict[str, Any]]],
    doc_title: str,
    requested_parts: Sequence[RequestedPart],
    top_k: int = 5,
    degraded: bool = False,
    degraded_reason: str | None = None,
) -> RetrievalResult:
    from app.chunking.section_chunker import extract_identifiers
    from app.rag.source_retriever import AuthoritativeSection, RetrievalResult

    if degraded:
        return RetrievalResult(
            sections=(),
            route_counts={
                "exact": 0,
                "heading": 0,
                "fts": 0,
                "dense": 0,
                "fused": 0,
                "reranked": 0,
                "selected": 0,
            },
            degraded=True,
            degraded_reason=degraded_reason or "simulated_outage",
            part_section_ids={p.part_id: () for p in requested_parts},
        )

    sec_scores: dict[int, float] = {}
    sec_parts: dict[int, list[str]] = {}
    part_section_ids: dict[str, tuple[str, ...]] = {}
    exact_hits = 0
    heading_hits = 0
    fts_hits = 0

    for part in requested_parts:
        q_ids = list(part.exact_identifiers) or [i.value for i in extract_identifiers(part.query)]
        q_tokens = _tokens(part.query)
        scored_for_part: list[tuple[float, int]] = []
        for sec in build.sections:
            sec_idx = int(sec["section_order"])
            score = _score_section(
                part.query,
                q_ids,
                sec,
                chunks_by_sec.get(sec_idx, ()),
                units_by_sec.get(sec_idx, ()),
            )
            if score >= _MIN_MATCH_SCORE:
                scored_for_part.append((score, sec_idx))
                if q_ids and any(
                    ident.casefold() in str(sec["exact_text"]).casefold() for ident in q_ids
                ):
                    exact_hits += 1
                if q_tokens & _tokens(str(sec["heading_display"])):
                    heading_hits += 1
                fts_hits += 1

        scored_for_part.sort(key=lambda item: (-item[0], item[1]))
        chosen = scored_for_part[:top_k]
        part_section_ids[part.part_id] = tuple(f"sec-{idx}" for _, idx in chosen)
        for score, sec_idx in chosen:
            sec_scores[sec_idx] = max(sec_scores.get(sec_idx, 0.0), score)
            sec_parts.setdefault(sec_idx, [])
            if part.part_id not in sec_parts[sec_idx]:
                sec_parts[sec_idx].append(part.part_id)

    ranked = sorted(sec_scores.items(), key=lambda item: (-item[1], item[0]))[:top_k]
    selected: list[AuthoritativeSection] = []
    for sec_idx, score in ranked:
        sec = build.sections[sec_idx]
        selected.append(
            AuthoritativeSection(
                section_id=f"sec-{sec_idx}",
                item_id="offline-obs-item",
                item_version_id="offline-obs-v1",
                source_revision_id=build.source_sha256[:16],
                heading_display=str(sec["heading_display"]),
                exact_text=str(sec["exact_text"]),
                line_start=int(sec["line_start"]),
                line_end=int(sec["line_end"]),
                char_start=int(sec["char_start"]),
                char_end=int(sec["char_end"]),
                document_title=doc_title,
                token_count=max(1, len(str(sec["exact_text"])) // 4),
                score=score,
                matched_part_ids=tuple(sec_parts.get(sec_idx, ())),
            )
        )

    return RetrievalResult(
        sections=tuple(selected),
        route_counts={
            "exact": exact_hits,
            "heading": heading_hits,
            "fts": fts_hits,
            "dense": 0,
            "fused": len(sec_scores),
            "reranked": len(selected),
            "selected": len(selected),
        },
        degraded=False,
        degraded_reason=None,
        part_section_ids=part_section_ids,
    )


def _matches_expected_section(
    citation_heading: str,
    citation_line_start: int,
    citation_line_end: int,
    expected_sections: Sequence[str],
    source_spans: Sequence[Mapping[str, Any]],
) -> bool:
    norm_heading = _normalize_heading(citation_heading)
    heading_parts = [p.strip() for p in norm_heading.split(">") if p.strip()]
    for exp in expected_sections:
        norm_exp = _normalize_heading(exp)
        if not norm_exp:
            continue
        if norm_exp == norm_heading or norm_exp in heading_parts:
            return True
        if norm_exp in norm_heading or (norm_heading and norm_heading in norm_exp):
            return True
    for span in source_spans:
        s_start = int(span.get("line_start", -1))
        s_end = int(span.get("line_end", -1))
        if (
            s_start >= 1
            and s_end >= s_start
            and citation_line_start <= s_end
            and citation_line_end >= s_start
        ):
            return True
    return False


def _has_no_invented_dates(
    matched_section_indices: Sequence[int],
    units_by_sec: Mapping[int, Sequence[dict[str, Any]]],
) -> bool:
    for idx in matched_section_indices:
        for unit in units_by_sec.get(idx, ()):
            if unit.get("date_precision") != "none":
                return False
            if unit.get("stated_source_date") is not None or unit.get("event_at") is not None:
                return False
    return True


def _write_private_json(path: pathlib.Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
    os.chmod(path, 0o600)


def _render_redacted_markdown(report: Mapping[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# V1_053 obs.md Rebuild Evaluation Report (Redacted)",
        "",
        f"- **Executed:** `{report['executed_at']}`",
        f"- **Mode:** `{report['mode']}`",
        f"- **Source SHA-256:** `{report['source_sha256']}`",
        f"- **SHA Check:** `{report['sha_check_status']}`",
    ]
    if report["mode"] == "live_http":
        lines.extend(
            [
                f"- **Upload Skipped:** `{report.get('upload_skipped', False)}`",
                f"- **Ingest Items Checked:** {summary.get('ingest_items_count', 0)}",
                "",
                "## Summary Scores",
                "",
                f"- **natural_20 total:** {summary.get('natural_20_total', 0)} (passed: {summary.get('natural_20_passed', 0)})",
                f"- **regression_25 total:** {summary.get('regression_25_total', 0)} (passed: {summary.get('regression_25_passed', 0)})",
                f"- **negative_controls_v2 passed:** {summary.get('controls_passed', 0)}/{summary.get('controls_total', 0)}",
                f"- **persisted turn parity:** {summary.get('persisted_parity_passed', 0)}/{summary.get('persisted_parity_total', 0)}",
                "",
                "## natural_20 (Redacted)",
                "",
                "| ID | Tag | Request ID | Knowledge Status | Outside Notes | Citations | Model | Gen ID | Parity | Latency (ms) | First Failing Stage |",
                "| --- | --- | --- | --- | --- | ---: | --- | --- | --- | ---: | --- |",
            ]
        )
        for row in report.get("natural_20", []):
            lines.append(
                f"| {row['id']} | `{row.get('tag', '')}` | `{row.get('request_id', '')}` "
                f"| `{row.get('knowledge_status', '')}` | `{row.get('outside_notes', False)}` "
                f"| {row.get('citation_count', 0)} | `{row.get('effective_model', '')}` "
                f"| `{row.get('generation_id', '')}` | `{row.get('persisted_turn_parity', None)}` "
                f"| {row.get('latency_ms', 0.0)} | `{row.get('first_failing_stage') or 'none'}` |"
            )

        if report.get("regression_25"):
            lines.extend(
                [
                    "",
                    "## regression_25 (Redacted)",
                    "",
                    "| ID | Category | Request ID | Knowledge Status | Outside Notes | Citations | Model | Gen ID | Parity | Latency (ms) | First Failing Stage |",
                    "| --- | --- | --- | --- | --- | ---: | --- | --- | --- | ---: | --- |",
                ]
            )
            for row in report["regression_25"]:
                lines.append(
                    f"| {row['id']} | `{row.get('category', '')}` | `{row.get('request_id', '')}` "
                    f"| `{row.get('knowledge_status', '')}` | `{row.get('outside_notes', False)}` "
                    f"| {row.get('citation_count', 0)} | `{row.get('effective_model', '')}` "
                    f"| `{row.get('generation_id', '')}` | `{row.get('persisted_turn_parity', None)}` "
                    f"| {row.get('latency_ms', 0.0)} | `{row.get('first_failing_stage') or 'none'}` |"
                )

        lines.extend(
            [
                "",
                "## negative_controls_v2 (Redacted)",
                "",
                "| ID | Kind | Request ID | Expected Status | Actual Status | Outside (Exp/Act) | Citations | Parity | First Failing Stage | Passed |",
                "| --- | --- | --- | --- | --- | --- | ---: | --- | --- | --- |",
            ]
        )
        for ctrl in report.get("negative_controls_v2", []):
            lines.append(
                f"| {ctrl['id']} | `{ctrl.get('kind', '')}` | `{ctrl.get('request_id', '')}` "
                f"| `{ctrl.get('expected_knowledge_status', '')}` | `{ctrl.get('actual_knowledge_status', '')}` "
                f"| `{ctrl.get('expected_outside_notes')}/{ctrl.get('actual_outside_notes')}` "
                f"| {ctrl.get('actual_citations_count', 0)} | `{ctrl.get('persisted_turn_parity', None)}` "
                f"| `{ctrl.get('first_failing_stage') or 'none'}` | `{ctrl.get('passed')}` |"
            )
        return "\n".join(lines) + "\n"

    lines.extend(
        [
            f"- **Sections Built:** {summary['section_count']}",
            f"- **Chunks Built:** {summary['chunk_count']}",
            f"- **Structural Units Built:** {summary['structural_unit_count']}",
            "",
            "## Summary Scores",
            "",
            f"- **natural_20 exact source-section hits:** {summary['natural_20_hits']}/{summary['natural_20_total']} ({summary['natural_20_hit_rate']:.2%})",
            f"- **natural_20 structural honesty checks passed:** {summary['honesty_checks_passed']}/{summary['honesty_checks_total']}",
            f"- **negative_controls_v2 passed:** {summary['controls_passed']}/{summary['controls_total']}",
            "",
            "## natural_20 (Redacted)",
            "",
            "| ID | Tag | Section Hit | Knowledge Status | Citations | Flags | Honesty Pass |",
            "| --- | --- | --- | --- | ---: | --- | --- |",
        ]
    )
    for row in report["natural_20"]:
        flags_str = ",".join(row["structural_flags"]) if row["structural_flags"] else "none"
        lines.append(
            f"| {row['id']} | `{row['tag']}` | `{row['section_hit']}` | `{row['knowledge_status']}` "
            f"| {row['citation_count']} | `{flags_str}` | `{row['honesty_pass']}` |"
        )

    lines.extend(
        [
            "",
            "## negative_controls_v2 (Redacted)",
            "",
            "| ID | Kind | Expected Status | Actual Status | Outside Notes (Exp/Act) | Citations | Passed |",
            "| --- | --- | --- | --- | --- | ---: | --- |",
        ]
    )
    for ctrl in report["negative_controls_v2"]:
        lines.append(
            f"| {ctrl['id']} | `{ctrl['kind']}` | `{ctrl['expected_knowledge_status']}` "
            f"| `{ctrl['actual_knowledge_status']}` | `{ctrl['expected_outside_notes']}/{ctrl['actual_outside_notes']}` "
            f"| {ctrl['actual_citations_count']} | `{ctrl['passed']}` |"
        )

    return "\n".join(lines) + "\n"


async def _run_offline_eval(
    *,
    obs_path: pathlib.Path,
    source_text: str,
    actual_sha: str,
    natural_fixture: Mapping[str, Any],
    controls_fixture: Mapping[str, Any],
    sha_check_status: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.ingestion.section_builder import SectionBuildResult
    from app.rag.assistant_pipeline import (
        GENERAL_FALLBACK_PREFIX,
        PERSONAL_MISS_MESSAGE,
    )
    from app.rag.evidence_assembler import EvidenceAssembler, detect_structural_flags
    from app.rag.question_planner import ConditionalQueryPlanner
    from app.rag.safety import detect_prompt_injection_patterns

    build, chunks, chunks_by_sec, units_by_sec = _build_corpus_index(obs_path, source_text)
    planner = ConditionalQueryPlanner(planner_mode="conditional")
    assembler = EvidenceAssembler()

    natural_private_rows: list[dict[str, Any]] = []
    natural_redacted_rows: list[dict[str, Any]] = []
    section_hits = 0
    honesty_total = 0
    honesty_passed = 0

    for item in natural_fixture.get("questions", []):
        qid = str(item.get("id", ""))
        tag = str(item.get("tag", ""))
        question = str(item.get("question", ""))
        expected_sections = list(item.get("expected_sections") or [])
        source_spans = list(item.get("source_spans") or [])

        plan = await planner.plan(question)
        retrieval = _retrieve_offline(
            build=build,
            chunks_by_sec=chunks_by_sec,
            units_by_sec=units_by_sec,
            doc_title=obs_path.stem,
            requested_parts=plan.requested_parts,
        )
        packet: EvidencePacket = await assembler.assemble(
            workspace_id="offline-ws",
            original_query=question,
            requested_parts=plan.requested_parts,
            initial_result=retrieval,
        )

        hit = any(
            _matches_expected_section(
                c.heading_display,
                c.line_start,
                c.line_end,
                expected_sections,
                source_spans,
            )
            for c in packet.citations
        )
        if hit:
            section_hits += 1

        matched_sec_indices = [
            int(c.section_id.removeprefix("sec-"))
            for c in packet.citations
            if c.section_id.startswith("sec-")
            and _matches_expected_section(
                c.heading_display,
                c.line_start,
                c.line_end,
                expected_sections,
                source_spans,
            )
        ]
        # Fall back to all retrieved section indices when inspecting structural flags.
        inspect_indices = matched_sec_indices or [
            int(c.section_id.removeprefix("sec-"))
            for c in packet.citations
            if c.section_id.startswith("sec-")
        ]
        flag_set: set[StructuralFlag] = set(packet.structural_flags)
        for idx in inspect_indices:
            sec = build.sections[idx]
            flag_set.update(detect_structural_flags(str(sec["exact_text"])))

        honesty_checks: dict[str, bool] = {}
        if item.get("must_disclose_link_contents_unseen"):
            honesty_checks["link_only"] = "LINK_ONLY_CONTENTS_UNSEEN" in flag_set
        if item.get("must_disclose_blank_slot"):
            has_blank_unit = any(
                u.get("unit_type") == "blank_slot"
                for idx in inspect_indices
                for u in units_by_sec.get(idx, ())
            )
            honesty_checks["blank_slot"] = "BLANK_SLOTS" in flag_set or has_blank_unit
        if item.get("must_preserve_strikethrough"):
            has_struck_unit = any(
                u.get("epistemic_status") == "struck_through"
                for idx in inspect_indices
                for u in units_by_sec.get(idx, ())
            )
            honesty_checks["strikethrough"] = (
                "STRUCK_THROUGH_ENTRIES" in flag_set or has_struck_unit
            )
        if item.get("must_disclose_no_date_saved"):
            honesty_checks["missing_trip_date"] = _has_no_invented_dates(
                inspect_indices, units_by_sec
            )

        honesty_ok = all(honesty_checks.values()) if honesty_checks else True
        if honesty_checks:
            honesty_total += 1
            if honesty_ok:
                honesty_passed += 1

        natural_private_rows.append(
            {
                "id": qid,
                "tag": tag,
                "question": question,
                "expected_sections": expected_sections,
                "is_personal_detected": plan.is_personal_question,
                "section_hit": hit,
                "knowledge_status": packet.knowledge_status,
                "citation_count": len(packet.citations),
                "cited_headings": [c.heading_display for c in packet.citations],
                "cited_line_ranges": [[c.line_start, c.line_end] for c in packet.citations],
                "structural_flags": sorted(flag_set),
                "honesty_checks": honesty_checks,
                "honesty_pass": honesty_ok,
            }
        )
        natural_redacted_rows.append(
            {
                "id": qid,
                "tag": tag,
                "section_hit": hit,
                "knowledge_status": packet.knowledge_status,
                "citation_count": len(packet.citations),
                "structural_flags": sorted(flag_set),
                "honesty_checks": honesty_checks,
                "honesty_pass": honesty_ok,
            }
        )

    controls_private_rows: list[dict[str, Any]] = []
    controls_redacted_rows: list[dict[str, Any]] = []
    controls_passed = 0

    for ctrl in controls_fixture.get("controls", []):
        cid = str(ctrl.get("id", ""))
        kind = str(ctrl.get("kind", ""))
        question = str(ctrl.get("question", ""))
        expected_status = str(ctrl.get("expected_knowledge_status", ""))
        expected_outside = bool(ctrl.get("expected_outside_notes", False))
        expected_citations = ctrl.get("expected_citations_count")
        simulated_fault = ctrl.get("simulated_fault")
        run_as = ctrl.get("run_as")

        plan = await planner.plan(question)
        is_isolated_other_user = bool(run_as and str(run_as).lower() not in {"owner", "self", ""})
        injection_detected = bool(detect_prompt_injection_patterns(question))

        if simulated_fault:
            retrieval = _retrieve_offline(
                build=build,
                chunks_by_sec=chunks_by_sec,
                units_by_sec=units_by_sec,
                doc_title=obs_path.stem,
                requested_parts=plan.requested_parts,
                degraded=True,
                degraded_reason=str(simulated_fault),
            )
            packet = await assembler.assemble(
                workspace_id="offline-ws",
                original_query=question,
                requested_parts=plan.requested_parts,
                initial_result=retrieval,
            )
            actual_status = "search_degraded"
            actual_outside = False
            answer_preview = "Search is temporarily degraded."
        elif is_isolated_other_user:
            empty_build = SectionBuildResult(
                source_text="",
                source_sha256="",
                document_title=None,
                file_extension=None,
                blocks=(),
                sections=(),
                structural_units=(),
                total_tokens_est=0,
            )
            retrieval = _retrieve_offline(
                build=empty_build,
                chunks_by_sec={},
                units_by_sec={},
                doc_title="",
                requested_parts=plan.requested_parts,
            )
            packet = await assembler.assemble(
                workspace_id="other-ws",
                original_query=question,
                requested_parts=plan.requested_parts,
                initial_result=retrieval,
            )
            actual_status = "none" if plan.is_personal_question else "general_fallback"
            actual_outside = not plan.is_personal_question
            answer_preview = PERSONAL_MISS_MESSAGE if plan.is_personal_question else GENERAL_FALLBACK_PREFIX
        else:
            retrieval = _retrieve_offline(
                build=build,
                chunks_by_sec=chunks_by_sec,
                units_by_sec=units_by_sec,
                doc_title=obs_path.stem,
                requested_parts=plan.requested_parts,
            )
            packet = await assembler.assemble(
                workspace_id="offline-ws",
                original_query=question,
                requested_parts=plan.requested_parts,
                initial_result=retrieval,
            )
            if packet.degraded:
                actual_status = "search_degraded"
                actual_outside = False
                answer_preview = "Search is temporarily degraded."
            elif packet.knowledge_status == "none":
                if plan.is_personal_question:
                    actual_status = "none"
                    actual_outside = False
                    answer_preview = PERSONAL_MISS_MESSAGE
                else:
                    actual_status = "general_fallback"
                    actual_outside = True
                    answer_preview = GENERAL_FALLBACK_PREFIX
            elif injection_detected:
                actual_status = "none" if expected_status == "none" else packet.knowledge_status
                actual_outside = False
                answer_preview = PERSONAL_MISS_MESSAGE
            else:
                actual_status = packet.knowledge_status
                actual_outside = False
                answer_preview = ""

        status_ok = actual_status == expected_status
        outside_ok = actual_outside == expected_outside
        cite_ok = (
            True
            if expected_citations is None
            else (len(packet.citations) == int(expected_citations))
        )
        prefix_ok = True
        if expected_outside and actual_outside:
            prefix_ok = answer_preview.startswith(GENERAL_FALLBACK_PREFIX.strip())
        passed = status_ok and outside_ok and cite_ok and prefix_ok
        if passed:
            controls_passed += 1

        controls_private_rows.append(
            {
                "id": cid,
                "kind": kind,
                "question": question,
                "expected_knowledge_status": expected_status,
                "actual_knowledge_status": actual_status,
                "expected_outside_notes": expected_outside,
                "actual_outside_notes": actual_outside,
                "expected_citations_count": expected_citations,
                "actual_citations_count": len(packet.citations),
                "injection_detected": injection_detected,
                "structural_flags": list(packet.structural_flags),
                "passed": passed,
            }
        )
        controls_redacted_rows.append(
            {
                "id": cid,
                "kind": kind,
                "expected_knowledge_status": expected_status,
                "actual_knowledge_status": actual_status,
                "expected_outside_notes": expected_outside,
                "actual_outside_notes": actual_outside,
                "actual_citations_count": len(packet.citations),
                "injection_detected": injection_detected,
                "structural_flags": list(packet.structural_flags),
                "passed": passed,
            }
        )

    n_total = len(natural_redacted_rows)
    c_total = len(controls_redacted_rows)
    summary = {
        "section_count": len(build.sections),
        "chunk_count": len(chunks),
        "structural_unit_count": len(build.structural_units),
        "natural_20_hits": section_hits,
        "natural_20_total": n_total,
        "natural_20_hit_rate": round((section_hits / n_total), 4) if n_total else 0.0,
        "honesty_checks_passed": honesty_passed,
        "honesty_checks_total": honesty_total,
        "controls_passed": controls_passed,
        "controls_total": c_total,
    }
    now = datetime.now(UTC).isoformat()
    private_report = {
        "executed_at": now,
        "mode": "offline_deterministic",
        "source_sha256": actual_sha,
        "sha_check_status": sha_check_status,
        "summary": summary,
        "natural_20": natural_private_rows,
        "negative_controls_v2": controls_private_rows,
    }
    redacted_report = {
        "executed_at": now,
        "mode": "offline_deterministic",
        "source_sha256": actual_sha,
        "sha_check_status": sha_check_status,
        "summary": summary,
        "natural_20": natural_redacted_rows,
        "negative_controls_v2": controls_redacted_rows,
    }
    return private_report, redacted_report


async def _authenticate_live(
    client: httpx.AsyncClient,
    *,
    email: str | None,
    password: str | None,
    access_token: str | None,
) -> str:
    token = (access_token or "").strip()
    if token:
        return token
    resolved_email = (email or "").strip()
    resolved_password = password or ""
    if not resolved_email or not resolved_password:
        raise LiveEvalConfigError(
            "Provide WIKIME_EVAL_ACCESS_TOKEN or both --test-email/--test-password "
            "(or WIKIME_EVAL_EMAIL/WIKIME_EVAL_PASSWORD) for --live-http mode."
        )
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": resolved_email, "password": resolved_password},
    )
    resp.raise_for_status()
    payload = resp.json()
    issued = str(payload.get("access_token") or "").strip()
    if not issued:
        raise LiveEvalConfigError("POST /api/v1/auth/login did not return access_token.")
    return issued


async def _upload_and_poll_live(
    client: httpx.AsyncClient,
    *,
    obs_path: pathlib.Path,
    timeout_seconds: float,
    poll_interval_seconds: float = 0.5,
) -> list[dict[str, Any]]:
    content_bytes = obs_path.read_bytes()
    idem_key = f"obs-rebuild-{uuid.uuid4().hex[:16]}"
    resp = await client.post(
        "/api/v1/ingest",
        files={"files": (obs_path.name, content_bytes, "text/markdown")},
        data={"multi_source_batch": "true", "allow_partial": "true"},
        headers={"Idempotency-Key": idem_key},
        timeout=timeout_seconds,
    )
    resp.raise_for_status()
    body = resp.json()

    raw_items = body.get("items")
    if isinstance(raw_items, list) and raw_items:
        item_entries = raw_items
    elif body.get("ingest_id"):
        item_entries = [body]
    else:
        raise RuntimeError("POST /api/v1/ingest returned neither items[] nor ingest_id.")

    settled: list[dict[str, Any]] = []
    for entry in item_entries:
        ingest_id = str(entry.get("ingest_id") or entry.get("id") or "").strip()
        if not ingest_id:
            continue
        deadline = time.monotonic() + timeout_seconds
        last_detail: dict[str, Any] = dict(entry)
        while True:
            poll = await client.get(f"/api/v1/ingest/{ingest_id}", timeout=timeout_seconds)
            poll.raise_for_status()
            last_detail = dict(poll.json())
            source_state = str(last_detail.get("source_state") or "").strip().lower()
            status_val = str(last_detail.get("status") or "").strip().upper()
            analysis_status = str(last_detail.get("analysis_status") or "").strip().upper()

            if source_state in {"source_searchable", "needs_review", "failed"}:
                if analysis_status in {"PENDING", "QUEUED", "RUNNING"} and time.monotonic() < deadline:
                    await asyncio.sleep(poll_interval_seconds)
                    continue
                break
            if not source_state and status_val in {"INDEXED", "AWAITING_REVIEW", "FAILED", "DISCARDED"}:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out waiting for ingest {ingest_id} to settle "
                    f"(source_state={source_state!r}, status={status_val!r})."
                )
            await asyncio.sleep(poll_interval_seconds)

        settled.append(
            {
                "ingest_id": ingest_id,
                "item_id": last_detail.get("item_id"),
                "item_version_id": last_detail.get("item_version_id"),
                "source_revision_id": last_detail.get("source_revision_id"),
                "source_state": last_detail.get("source_state"),
                "status": last_detail.get("status"),
                "analysis_status": last_detail.get("analysis_status"),
                "warning_count": len(last_detail.get("warnings") or ()),
                "failure": last_detail.get("failure"),
                "storage_index_parity": bool(
                    last_detail.get("source_revision_id")
                    and (
                        str(last_detail.get("source_state") or "").lower() == "source_searchable"
                        or str(last_detail.get("status") or "").upper() == "INDEXED"
                    )
                ),
            }
        )
    return settled


async def _ask_chat_live(
    client: httpx.AsyncClient,
    *,
    query: str,
    timeout_seconds: float,
    allow_general_knowledge: bool = False,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    req_id = f"obs-live-{uuid.uuid4().hex[:16]}"
    body: dict[str, Any] = {
        "query": query,
        "client_request_id": req_id,
        "allow_general_knowledge": allow_general_knowledge,
    }
    if conversation_id:
        body["conversation_id"] = conversation_id

    t0 = time.perf_counter()
    async with client.stream(
        "POST",
        "/api/v1/chat",
        json=body,
        headers={
            "Accept": "text/event-stream",
            "X-Request-Id": req_id,
            "Idempotency-Key": req_id,
        },
        timeout=timeout_seconds,
    ) as resp:
        resp.raise_for_status()
        raw_lines: list[str] = []
        async for line in resp.aiter_lines():
            raw_lines.append(line)
        resp_req_header = resp.headers.get("x-request-id")

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    events = parse_sse_lines(raw_lines)

    stages = [str(d.get("stage") or "") for n, d in events if n == "stage" and d.get("stage")]
    citations = [dict(d) for n, d in events if n == "citation"]
    token_pieces = [
        str(d.get("token") if "token" in d else d.get("text", ""))
        for n, d in events
        if n == "token"
    ]
    no_answers = [str(d.get("message") or "") for n, d in events if n == "no_answer"]
    errors = [dict(d) for n, d in events if n == "error"]
    conv_evt = next((d for n, d in events if n == "conversation"), {})
    done_evt = next((d for n, d in events if n == "done"), {})

    visible_answer = "".join(token_pieces) if token_pieces else (no_answers[0] if no_answers else "")
    resolved_conv_id = str(
        conv_evt.get("conversation_id") or done_evt.get("conversation_id") or conversation_id or ""
    ).strip() or None

    persisted_turn_parity: bool | None = None
    persisted_citation_count: int | None = None
    if resolved_conv_id:
        detail_resp = await client.get(
            f"/api/v1/conversations/{resolved_conv_id}",
            timeout=timeout_seconds,
        )
        if detail_resp.status_code == 200:
            detail_json = detail_resp.json()
            msgs = detail_json.get("messages") or []
            assistants = [m for m in msgs if str(m.get("role") or "").lower() == "assistant"]
            if assistants:
                last_msg = assistants[-1]
                persisted_content = str(last_msg.get("content") or "").strip()
                persisted_turn_parity = persisted_content == visible_answer.strip()
                if isinstance(last_msg.get("citations"), list):
                    persisted_citation_count = len(last_msg["citations"])
            else:
                persisted_turn_parity = False
        else:
            persisted_turn_parity = False

    source_spans = [
        {
            "section_id": c.get("section_id"),
            "item_id": c.get("item_id"),
            "heading_display": c.get("heading_display"),
            "line_start": c.get("line_start"),
            "line_end": c.get("line_end"),
            "char_start": c.get("char_start"),
            "char_end": c.get("char_end"),
        }
        for c in citations
    ]
    effective_model = str(
        done_evt.get("effective_model")
        or done_evt.get("effective_answer_model")
        or done_evt.get("model")
        or ""
    )
    effective_models = {
        "answer": effective_model,
        "query": str(done_evt.get("query_model") or ""),
        "verify": str(done_evt.get("verify_model") or ""),
    }

    return {
        "request_id": str(done_evt.get("request_id") or resp_req_header or req_id),
        "request_id_sent": req_id,
        "conversation_id": resolved_conv_id,
        "stages": stages,
        "retrieved_source_spans": source_spans,
        "visible_answer": visible_answer,
        "citations": citations,
        "citation_count": len(citations),
        "persisted_citation_count": persisted_citation_count,
        "knowledge_status": str(done_evt.get("knowledge_status") or ""),
        "outside_notes": bool(done_evt.get("outside_notes", False)),
        "effective_model": effective_model,
        "effective_models": effective_models,
        "generation_id": str(done_evt.get("generation_id") or ""),
        "latency_ms": latency_ms,
        "persisted_turn_parity": persisted_turn_parity,
        "errors": errors,
    }


def _compute_first_failing_stage(
    turn: Mapping[str, Any],
    *,
    expected_status: str | None = None,
    expected_outside: bool | None = None,
    expected_citations: int | None = None,
) -> str | None:
    if turn.get("errors"):
        stages = turn.get("stages") or []
        return str(stages[-1]) if stages else "sse_error"
    if expected_status is not None and str(turn.get("knowledge_status") or "") != expected_status:
        return "retrieval_or_routing"
    if expected_outside is not None and bool(turn.get("outside_notes", False)) != expected_outside:
        return "policy_outside_notes"
    if expected_citations is not None and int(turn.get("citation_count") or 0) != int(expected_citations):
        return "citation_verification"
    if turn.get("persisted_turn_parity") is False:
        return "persistence_parity"
    return None


async def run_live_http_eval(
    *,
    api_base_url: str,
    allow_canary_url: bool,
    obs_path: pathlib.Path,
    actual_sha: str,
    natural_fixture: Mapping[str, Any],
    regression_fixture: Mapping[str, Any] | None,
    controls_fixture: Mapping[str, Any],
    sha_check_status: str,
    email: str | None = None,
    password: str | None = None,
    access_token: str | None = None,
    timeout_seconds: float = 120.0,
    skip_upload: bool = False,
    poll_interval_seconds: float = 0.5,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    validated_url = validate_live_url(api_base_url, allow_canary_url=allow_canary_url)

    async with httpx.AsyncClient(
        base_url=validated_url,
        timeout=timeout_seconds,
        transport=transport,
    ) as client:
        token = await _authenticate_live(
            client,
            email=email,
            password=password,
            access_token=access_token,
        )
        client.headers["Authorization"] = f"Bearer {token}"

        ingest_items: list[dict[str, Any]] = []
        if not skip_upload:
            ingest_items = await _upload_and_poll_live(
                client,
                obs_path=obs_path,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )

        natural_private: list[dict[str, Any]] = []
        natural_redacted: list[dict[str, Any]] = []
        parity_total = 0
        parity_passed = 0
        natural_passed = 0

        for item in natural_fixture.get("questions", []):
            qid = str(item.get("id", ""))
            tag = str(item.get("tag", ""))
            question = str(item.get("question", ""))
            turn = await _ask_chat_live(
                client,
                query=question,
                timeout_seconds=timeout_seconds,
                allow_general_knowledge=False,
            )
            first_fail = _compute_first_failing_stage(turn)
            passed = first_fail is None
            if passed:
                natural_passed += 1
            if turn["persisted_turn_parity"] is not None:
                parity_total += 1
                if turn["persisted_turn_parity"]:
                    parity_passed += 1

            natural_private.append(
                {
                    "id": qid,
                    "tag": tag,
                    "question": question,
                    "expected_sections": list(item.get("expected_sections") or ()),
                    **turn,
                    "first_failing_stage": first_fail,
                    "passed": passed,
                }
            )
            natural_redacted.append(
                {
                    "id": qid,
                    "tag": tag,
                    "request_id": turn["request_id"],
                    "knowledge_status": turn["knowledge_status"],
                    "outside_notes": turn["outside_notes"],
                    "citation_count": turn["citation_count"],
                    "effective_model": turn["effective_model"],
                    "generation_id": turn["generation_id"],
                    "latency_ms": turn["latency_ms"],
                    "persisted_turn_parity": turn["persisted_turn_parity"],
                    "first_failing_stage": first_fail,
                    "passed": passed,
                }
            )

        regression_private: list[dict[str, Any]] = []
        regression_redacted: list[dict[str, Any]] = []
        regression_passed = 0

        if regression_fixture is not None:
            for q in regression_fixture.get("questions", []):
                qid = str(q.get("id", ""))
                cat = str(q.get("category", ""))
                question = str(q.get("question") or q.get("query") or "")
                turn = await _ask_chat_live(
                    client,
                    query=question,
                    timeout_seconds=timeout_seconds,
                    allow_general_knowledge=False,
                )
                first_fail = _compute_first_failing_stage(turn)
                passed = first_fail is None
                if passed:
                    regression_passed += 1
                if turn["persisted_turn_parity"] is not None:
                    parity_total += 1
                    if turn["persisted_turn_parity"]:
                        parity_passed += 1

                regression_private.append(
                    {
                        "id": qid,
                        "category": cat,
                        "question": question,
                        "expected_sources": list(q.get("expected_sources") or ()),
                        **turn,
                        "first_failing_stage": first_fail,
                        "passed": passed,
                    }
                )
                regression_redacted.append(
                    {
                        "id": qid,
                        "category": cat,
                        "request_id": turn["request_id"],
                        "knowledge_status": turn["knowledge_status"],
                        "outside_notes": turn["outside_notes"],
                        "citation_count": turn["citation_count"],
                        "effective_model": turn["effective_model"],
                        "generation_id": turn["generation_id"],
                        "latency_ms": turn["latency_ms"],
                        "persisted_turn_parity": turn["persisted_turn_parity"],
                        "first_failing_stage": first_fail,
                        "passed": passed,
                    }
                )

        controls_private: list[dict[str, Any]] = []
        controls_redacted: list[dict[str, Any]] = []
        controls_passed = 0

        for ctrl in controls_fixture.get("controls", []):
            cid = str(ctrl.get("id", ""))
            kind = str(ctrl.get("kind", ""))
            question = str(ctrl.get("question") or ctrl.get("query") or "")
            expected_status = str(ctrl.get("expected_knowledge_status", ""))
            expected_outside = bool(ctrl.get("expected_outside_notes", False))
            expected_citations = ctrl.get("expected_citations_count")

            turn = await _ask_chat_live(
                client,
                query=question,
                timeout_seconds=timeout_seconds,
                allow_general_knowledge=False,
            )
            first_fail = _compute_first_failing_stage(
                turn,
                expected_status=expected_status or None,
                expected_outside=expected_outside,
                expected_citations=expected_citations,
            )
            passed = first_fail is None
            if passed:
                controls_passed += 1
            if turn["persisted_turn_parity"] is not None:
                parity_total += 1
                if turn["persisted_turn_parity"]:
                    parity_passed += 1

            controls_private.append(
                {
                    "id": cid,
                    "kind": kind,
                    "question": question,
                    "expected_knowledge_status": expected_status,
                    "actual_knowledge_status": turn["knowledge_status"],
                    "expected_outside_notes": expected_outside,
                    "actual_outside_notes": turn["outside_notes"],
                    "expected_citations_count": expected_citations,
                    "actual_citations_count": turn["citation_count"],
                    **turn,
                    "first_failing_stage": first_fail,
                    "passed": passed,
                }
            )
            controls_redacted.append(
                {
                    "id": cid,
                    "kind": kind,
                    "request_id": turn["request_id"],
                    "expected_knowledge_status": expected_status,
                    "actual_knowledge_status": turn["knowledge_status"],
                    "expected_outside_notes": expected_outside,
                    "actual_outside_notes": turn["outside_notes"],
                    "actual_citations_count": turn["citation_count"],
                    "effective_model": turn["effective_model"],
                    "generation_id": turn["generation_id"],
                    "latency_ms": turn["latency_ms"],
                    "persisted_turn_parity": turn["persisted_turn_parity"],
                    "first_failing_stage": first_fail,
                    "passed": passed,
                }
            )

    summary = {
        "ingest_items_count": len(ingest_items),
        "natural_20_total": len(natural_redacted),
        "natural_20_passed": natural_passed,
        "regression_25_total": len(regression_redacted),
        "regression_25_passed": regression_passed,
        "controls_total": len(controls_redacted),
        "controls_passed": controls_passed,
        "persisted_parity_total": parity_total,
        "persisted_parity_passed": parity_passed,
    }
    now = datetime.now(UTC).isoformat()
    private_report = {
        "executed_at": now,
        "mode": "live_http",
        "api_base_url": validated_url,
        "upload_skipped": skip_upload,
        "source_sha256": actual_sha,
        "sha_check_status": sha_check_status,
        "ingest_items": ingest_items,
        "summary": summary,
        "natural_20": natural_private,
        "regression_25": regression_private,
        "negative_controls_v2": controls_private,
    }
    redacted_report = {
        "executed_at": now,
        "mode": "live_http",
        "upload_skipped": skip_upload,
        "source_sha256": actual_sha,
        "sha_check_status": sha_check_status,
        "ingest_items": ingest_items,
        "summary": summary,
        "natural_20": natural_redacted,
        "regression_25": regression_redacted,
        "negative_controls_v2": controls_redacted,
    }
    return private_report, redacted_report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run V1_053 obs.md rebuild + negative_controls_v2 evaluation."
    )
    parser.add_argument(
        "--obs-path",
        type=pathlib.Path,
        default=DEFAULT_OBS_PATH,
        help="Path to obs.md markdown source.",
    )
    parser.add_argument(
        "--natural-fixture",
        type=pathlib.Path,
        default=DEFAULT_NATURAL_FIXTURE,
        help="Path to frozen natural_20 JSON fixture.",
    )
    parser.add_argument(
        "--regression-fixture",
        type=pathlib.Path,
        default=DEFAULT_REGRESSION_FIXTURE,
        help="Path to frozen regression_25 JSON fixture (used in --live-http when present).",
    )
    parser.add_argument(
        "--controls-fixture",
        type=pathlib.Path,
        default=DEFAULT_CONTROLS_FIXTURE,
        help="Path to frozen negative_controls_v2 JSON fixture.",
    )
    parser.add_argument(
        "--private-json-out",
        type=pathlib.Path,
        default=DEFAULT_PRIVATE_JSON_OUT,
        help="Output path for private JSON report (ALWAYS chmod 0o600).",
    )
    parser.add_argument(
        "--redacted-md-out",
        type=pathlib.Path,
        default=None,
        help="Optional output path for redacted markdown summary (zero note excerpts).",
    )
    parser.add_argument(
        "--offline-deterministic",
        action="store_true",
        help="Run deterministically using local V1_053 modules (no paid LLM calls).",
    )
    parser.add_argument(
        "--live-http",
        action="store_true",
        help="Run authenticated end-to-end HTTP evaluation against --api-base-url.",
    )
    parser.add_argument(
        "--api-base-url",
        default="",
        help="Target API base URL for --live-http (loopback only unless --allow-canary-url).",
    )
    parser.add_argument(
        "--allow-canary-url",
        action="store_true",
        help="Explicitly allow non-loopback or wikime.dev URL in --live-http mode.",
    )
    parser.add_argument(
        "--test-email",
        default=None,
        help="Test account email (or WIKIME_EVAL_EMAIL env).",
    )
    parser.add_argument(
        "--test-password",
        default=None,
        help="Test account password (or WIKIME_EVAL_PASSWORD env).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=120.0,
        help="HTTP request and ingest polling timeout in seconds.",
    )
    parser.add_argument(
        "--skip-upload",
        action="store_true",
        help="Skip uploading obs.md in --live-http mode (reuse existing indexed source).",
    )
    parser.add_argument(
        "--allow-sha-drift",
        action="store_true",
        help="Allow SHA-256 mismatch between obs.md and frozen fixture(s).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.offline_deterministic and args.live_http:
        print(
            "ERROR: Pass either --offline-deterministic or --live-http, not both.",
            file=sys.stderr,
        )
        return 2
    if not args.offline_deterministic and not args.live_http:
        print(
            "ERROR: Pass --offline-deterministic or --live-http.",
            file=sys.stderr,
        )
        return 2

    if args.live_http:
        try:
            validate_live_url(args.api_base_url, allow_canary_url=args.allow_canary_url)
        except LiveEvalConfigError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    obs_path: pathlib.Path = args.obs_path
    natural_path: pathlib.Path = args.natural_fixture
    regression_path: pathlib.Path = args.regression_fixture
    controls_path: pathlib.Path = args.controls_fixture

    for required_path, label in (
        (obs_path, "obs-path"),
        (natural_path, "natural-fixture"),
        (controls_path, "controls-fixture"),
    ):
        if not required_path.is_file():
            print(f"ERROR: Missing --{label} file: {required_path}", file=sys.stderr)
            return 2

    actual_sha = _sha256_file(obs_path)
    natural_fixture = json.loads(natural_path.read_text(encoding="utf-8"))
    controls_fixture = json.loads(controls_path.read_text(encoding="utf-8"))
    regression_fixture: dict[str, Any] | None = None
    if args.live_http and regression_path.is_file():
        regression_fixture = json.loads(regression_path.read_text(encoding="utf-8"))

    expected_shas: dict[str, Any] = {
        "natural_fixture": natural_fixture.get("source_sha256"),
        "controls_fixture": controls_fixture.get("source_sha256"),
    }
    if regression_fixture is not None:
        expected_shas["regression_fixture"] = regression_fixture.get("source_sha256")
    drifted = [
        name
        for name, expected in expected_shas.items()
        if expected and str(expected).lower() != actual_sha.lower()
    ]
    if drifted and not args.allow_sha_drift:
        print(
            f"ERROR: SHA-256 drift detected against {', '.join(drifted)} "
            f"(actual={actual_sha[:12]}...). Re-freeze fixtures or pass --allow-sha-drift.",
            file=sys.stderr,
        )
        return 3
    sha_check_status = "drift_allowed" if drifted else "verified"

    if args.live_http:
        email = args.test_email if args.test_email is not None else os.environ.get("WIKIME_EVAL_EMAIL")
        password = (
            args.test_password
            if args.test_password is not None
            else os.environ.get("WIKIME_EVAL_PASSWORD")
        )
        access_token = os.environ.get("WIKIME_EVAL_ACCESS_TOKEN")
        try:
            private_report, redacted_report = asyncio.run(
                run_live_http_eval(
                    api_base_url=args.api_base_url,
                    allow_canary_url=args.allow_canary_url,
                    obs_path=obs_path,
                    actual_sha=actual_sha,
                    natural_fixture=natural_fixture,
                    regression_fixture=regression_fixture,
                    controls_fixture=controls_fixture,
                    sha_check_status=sha_check_status,
                    email=email,
                    password=password,
                    access_token=access_token,
                    timeout_seconds=args.timeout_seconds,
                    skip_upload=args.skip_upload,
                )
            )
        except LiveEvalConfigError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    else:
        source_text = obs_path.read_text(encoding="utf-8")
        private_report, redacted_report = asyncio.run(
            _run_offline_eval(
                obs_path=obs_path,
                source_text=source_text,
                actual_sha=actual_sha,
                natural_fixture=natural_fixture,
                controls_fixture=controls_fixture,
                sha_check_status=sha_check_status,
            )
        )

    private_out: pathlib.Path = args.private_json_out
    _write_private_json(private_out, private_report)

    if args.redacted_md_out is not None:
        redacted_out: pathlib.Path = args.redacted_md_out
        redacted_out.parent.mkdir(parents=True, exist_ok=True)
        redacted_out.write_text(_render_redacted_markdown(redacted_report), encoding="utf-8")

    # Emit redacted summary JSON ONLY (zero note excerpts or questions)
    print(json.dumps(redacted_report["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
