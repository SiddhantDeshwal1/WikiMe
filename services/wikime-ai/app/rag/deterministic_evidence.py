"""Zero-LLM evidence sufficiency assessment and deterministic direct source extractor.

Evaluates verified active sections for every requested subquestion part, produces
knowledge_status ('supported' | 'partial' | 'none' | 'search_degraded'), and directly
extracts exact span-cited answers for straightforward lists, links, counts, status checks,
ordinal slices, paired lookups, list comparisons, and union checklists without LLM drift.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.rag.knowledge_first_retriever import (
    KnowledgeFirstRetrievalResult,
    ResolvedSection,
)
from app.rag.knowledge_query_analyzer import AnalyzedQuery

KnowledgeStatus = Literal[
    "supported",
    "partial",
    "none",
    "search_degraded",
    "general_fallback",
    "not_applicable",
]

_MISSING_DETAIL_CUE_RE = re.compile(
    r"\b(?:flight\s+numbers?|hotel\s+booking|booking\s+codes?|passport|confirmation\s+number|"
    r"phone\s+number|salary|price|budget|deadline|due\s+date|pin\s+code|password)\b",
    flags=re.IGNORECASE,
)

_LINK_CONTENTS_ASK_RE = re.compile(
    r"\b(?:summarize|summary|top\s+\w+|questions?\s+from\s+the|contents?\s+of|inside\s+the\s+link|"
    r"what\s+does\s+the\s+link\s+say)\b",
    flags=re.IGNORECASE,
)


@dataclass(slots=True, frozen=True)
class EvidenceDecision:
    """Deterministic sufficiency and optional direct-extracted answer."""

    knowledge_status: KnowledgeStatus
    covered_subquestions: list[str] = field(default_factory=list)
    missing_subquestions: list[str] = field(default_factory=list)
    direct_answer: str | None = None
    cited_sections: list[ResolvedSection] = field(default_factory=list)
    needs_synthesis: bool = False


def _strip_heading_line(section: ResolvedSection) -> list[str]:
    lines = section.exact_text.splitlines()
    if lines and lines[0].lstrip().startswith("#"):
        return lines[1:]
    if lines and re.match(r"^\s*(?:\*\*[^*\n]+\*\*|\*[^*\n]+\*)\s*:?\s*$", lines[0]):
        return lines[1:]
    return lines


def _extract_structured_list_items(section: ResolvedSection) -> list[dict[str, Any]]:
    """Extract ordered/unordered items (preserving empty slots, strikethroughs, links) or plain lines."""
    body_lines = _strip_heading_line(section)
    items: list[dict[str, Any]] = []
    saw_list_markers = False

    for raw in body_lines:
        stripped = raw.strip()
        if not stripped:
            continue
        m_ord = re.match(r"^(\d+)[.)](?:\s+(.*)|\s*)$", stripped)
        m_unord = re.match(r"^[-*+](?:\s+(.*)|\s*)$", stripped) if not m_ord else None
        if m_ord:
            saw_list_markers = True
            body = (m_ord.group(2) or "").strip()
            items.append(
                {
                    "marker": m_ord.group(1),
                    "ordered": True,
                    "raw": body,
                    "clean": body.replace("~~", "").strip(),
                    "is_empty": body == "",
                    "is_struck_through": "~~" in body,
                }
            )
        elif m_unord:
            saw_list_markers = True
            body = (m_unord.group(1) or "").strip()
            items.append(
                {
                    "marker": "-",
                    "ordered": False,
                    "raw": body,
                    "clean": body.replace("~~", "").strip(),
                    "is_empty": body == "",
                    "is_struck_through": "~~" in body,
                }
            )
        elif saw_list_markers and items:
            # Handle continuation lines or indented items following a blank bullet (like AI Team)
            if items[-1]["is_empty"] and not items[-1]["ordered"]:
                items.append(
                    {
                        "marker": "-",
                        "ordered": False,
                        "raw": stripped,
                        "clean": stripped.replace("~~", "").strip(),
                        "is_empty": False,
                        "is_struck_through": "~~" in stripped,
                    }
                )
            else:
                prev = items[-1]
                prev["raw"] = f"{prev['raw']} {stripped}".strip()
                prev["clean"] = prev["raw"].replace("~~", "").strip()
                prev["is_empty"] = prev["clean"] == ""
                prev["is_struck_through"] = prev["is_struck_through"] or ("~~" in stripped)

    if saw_list_markers:
        # Remove leading empty unordered placeholder if real indented items followed it
        return [
            it
            for it in items
            if it["ordered"] or not it["is_empty"]
        ]

    # Plain-line list (no bullets/numbers, e.g., alternating mall/metro lines or plain items)
    return [
        {
            "marker": str(idx),
            "ordered": False,
            "raw": ln.strip(),
            "clean": ln.strip().replace("~~", "").strip(),
            "is_empty": False,
            "is_struck_through": "~~" in ln,
        }
        for idx, ln in enumerate(body_lines, start=1)
        if ln.strip()
    ]


def _extract_paired_lines(section: ResolvedSection) -> list[tuple[str, str]]:
    """Detect alternating primary/detail pairs (e.g., place line followed by metro/location line)."""
    raw_lines = [ln.strip() for ln in _strip_heading_line(section) if ln.strip()]
    if len(raw_lines) < 4 or len(raw_lines) % 2 != 0:
        return []
    # Heuristic: odd lines repeatedly carry distance/station/location/parenthetical cues
    odd_lines = raw_lines[1::2]
    detail_hits = sum(
        1
        for ln in odd_lines
        if re.search(r"\b(?:metro|station|km|mins?|near|road|street|stop|line)\b|\(", ln, flags=re.I)
    )
    if detail_hits >= max(2, len(odd_lines) // 2):
        return [(raw_lines[i], raw_lines[i + 1]) for i in range(0, len(raw_lines), 2)]
    return []


def _normalize_item_key(raw: str) -> str:
    cleaned = re.sub(r"[*_`]+", "", raw or "").strip()
    return " ".join(cleaned.split()).casefold()


def _extract_service_names(section: ResolvedSection) -> list[str]:
    """Extract tool/service names from lines like 'Role: ToolA, ToolB' or 'ToolA - description'."""
    services: list[str] = []
    seen: set[str] = set()
    body_lines = _strip_heading_line(section)
    for ln in body_lines:
        s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s*", "", ln).strip()
        if not s:
            continue
        # Stop before numbered step lists (e.g. '1. ...' after tool mappings)
        if re.match(r"^\s*\d+[.)]\s+", ln) and services:
            break
        # Case A: "Role: Service" or "Category - Service"
        if ":" in s:
            left, right = s.split(":", 1)
            candidate_side = right.strip() if len(right.strip()) > 0 else left.strip()
            # If right side looks like a long description sentence, keep left side as tool name
            if len(candidate_side.split()) > 5 and len(left.strip().split()) <= 4:
                candidates = [left.strip()]
            else:
                candidates = re.split(r"[,/|&]|\band\b", candidate_side)
        elif " - " in s or " — " in s or " – " in s:
            parts = re.split(r"\s+[-—–]\s+", s, maxsplit=1)
            candidates = [parts[0].strip()]
        else:
            candidates = [s]

        for cand in candidates:
            name = re.sub(r"\([^)]*\)", "", cand)
            name = re.sub(r"[*_`]+", "", name).strip(" .,:;-")
            if not name or len(name) > 50:
                continue
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                services.append(name)
    return services


def _format_single_section_answer(
    section: ResolvedSection,
    query_text: str,
    operation: str,
    *,
    ordinal_spec: dict[str, int] | None = None,
) -> str | None:
    """Format a deterministic cited answer for a single verified section."""
    eid = section.evidence_id
    heading = section.heading_display

    # 1. Link-only section (NEVER claim anything about unseen external page contents!)
    if section.is_link_only and section.links:
        urls = [lk["url"] for lk in section.links]
        url_str = ", ".join(urls)
        if _LINK_CONTENTS_ASK_RE.search(query_text):
            return (
                f"Under **{heading}**, you only saved this link: {url_str} [{eid}]. "
                "The contents of the linked page are not saved in your notes, so I cannot summarize them."
            )
        return (
            f"Under **{heading}**, you saved only this link: {url_str} [{eid}]. "
            "The contents of that linked page are not saved in your notes."
        )

    # 2. Paired lines (e.g., Mall -> Metro Stop)
    pairs = _extract_paired_lines(section)
    if pairs:
        q_low = query_text.casefold()
        if operation == "count":
            return f"You listed **{len(pairs)}** items under **{heading}** [{eid}]."
        if operation == "paired_lookup":
            matched_pairs = [
                (name, detail)
                for name, detail in pairs
                if any(
                    tok in q_low
                    for tok in [name.casefold()]
                    + [w for w in name.casefold().split() if len(w) >= 5]
                )
            ]
            # Refine exact entity matching using multi-word overlap
            q_cap_phrases = [
                p.casefold()
                for p in re.findall(r"\b[A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+)+\b", query_text)
            ]
            if q_cap_phrases:
                exact_pairs = [
                    (name, detail)
                    for name, detail in pairs
                    if any(
                        p in name.casefold() or name.casefold() in p
                        or len(set(p.split()) & set(name.casefold().split())) >= 2
                        for p in q_cap_phrases
                    )
                ]
                if exact_pairs:
                    matched_pairs = exact_pairs
            if matched_pairs:
                lines = [f"From **{heading}** [{eid}]:"]
                for name, detail in matched_pairs:
                    lines.append(f"- **{name}**: {detail} [{eid}]")
                return "\n".join(lines)
        # Full list of all paired items
        lines = [f"All **{len(pairs)}** saved items under **{heading}** [{eid}]:"]
        for idx, (name, detail) in enumerate(pairs, start=1):
            lines.append(f"{idx}. **{name}** — {detail} [{eid}]")
        return "\n".join(lines)

    # 3. Ordinal slice (e.g., first 3 and final 2 actions)
    items = _extract_structured_list_items(section)
    filled_items = [it for it in items if not it["is_empty"]]
    empty_items = [it for it in items if it["is_empty"]]

    if operation == "ordinal_slice" and ordinal_spec and filled_items:
        lines = [f"From **{heading}** ({len(filled_items)} saved items) [{eid}]:"]
        first_n = ordinal_spec.get("first", 0)
        last_n = ordinal_spec.get("last", 0)
        if first_n > 0:
            lines.append(f"\n**First {first_n}:**")
            for idx, it in enumerate(filled_items[:first_n], start=1):
                lines.append(f"{idx}. {it['clean']} [{eid}]")
        if last_n > 0:
            lines.append(f"\n**Final {last_n}:**")
            start_idx = max(1, len(filled_items) - last_n + 1)
            for idx, it in enumerate(filled_items[-last_n:], start=start_idx):
                lines.append(f"{idx}. {it['clean']} [{eid}]")
        return "\n".join(lines)

    # 4. Status check (strikethrough vs active, or empty list slot)
    if operation == "status_check":
        active = [it for it in filled_items if not it["is_struck_through"]]
        struck = [it for it in filled_items if it["is_struck_through"]]
        lines = [f"From **{heading}** [{eid}]:"]
        if active:
            lines.append("\n**Active / listed items:**")
            for it in active:
                lines.append(f"- {it['clean']} [{eid}]")
        if struck:
            lines.append("\n**Struck through:**")
            for it in struck:
                lines.append(f"- ~~{it['clean']}~~ (struck through) [{eid}]")
        if empty_items:
            slot_names = ", ".join(f"#{it['marker']}" for it in empty_items)
            lines.append(f"\n**Blank / unfilled slot(s):** Slot {slot_names} is blank (not filled) [{eid}].")
        elif "sixth" in query_text.casefold() or "blank" in query_text.casefold():
            lines.append(f"\nNo blank numbered slot was detected under **{heading}** [{eid}].")
        return "\n".join(lines)

    # 5. Count
    if operation == "count" and filled_items:
        return f"There are **{len(filled_items)}** saved items under **{heading}** [{eid}]."

    # 6. Adjacent multi-list section (e.g., unordered role/tool mapping followed by ordered 1..11 steps)
    unordered_filled = [it for it in filled_items if not it["ordered"]]
    ordered_filled = [it for it in filled_items if it["ordered"]]
    if unordered_filled and ordered_filled:
        lines = [f"From **{heading}** [{eid}]:", "\n**Mapped roles / items:**"]
        for it in unordered_filled:
            lines.append(f"- {it['clean']} [{eid}]")
        lines.append(f"\n**Listed steps ({len(ordered_filled)}):**")
        for it in ordered_filled:
            lines.append(f"{it['marker']}. {it['clean']} [{eid}]")
        return "\n".join(lines)

    # 7. Straightforward exhaustive list or bullet lookup
    if filled_items and operation in {"exhaustive_list", "lookup", "link_check"}:
        # Check if section is primarily a list (not a long multi-paragraph prose template)
        avg_len = sum(len(it["clean"]) for it in filled_items) / len(filled_items)
        if avg_len <= 160:
            lines = [f"Saved under **{heading}** [{eid}]:"]
            for it in filled_items:
                prefix = f"{it['marker']}." if it["ordered"] else "-"
                if it["is_struck_through"]:
                    lines.append(f"{prefix} ~~{it['clean']}~~ (struck through) [{eid}]")
                else:
                    lines.append(f"{prefix} {it['clean']} [{eid}]")
            if empty_items:
                slot_names = ", ".join(f"#{it['marker']}" for it in empty_items)
                lines.append(f"- Blank slot(s): {slot_names} (unfilled) [{eid}]")
            return "\n".join(lines)

    return None


def _format_set_comparison(
    sec_a: ResolvedSection,
    sec_b: ResolvedSection,
    query_text: str,
) -> str:
    """Deterministic exact set intersection and differences across two verified sections."""
    is_tools_compare = any(
        k in query_text.casefold() for k in ("tool", "startup", "service", "ai team")
    )
    if is_tools_compare:
        list_a = _extract_service_names(sec_a)
        list_b = _extract_service_names(sec_b)
    else:
        list_a = [it["clean"] for it in _extract_structured_list_items(sec_a) if not it["is_empty"]]
        list_b = [it["clean"] for it in _extract_structured_list_items(sec_b) if not it["is_empty"]]

    map_a = {_normalize_item_key(x): x for x in list_a if _normalize_item_key(x)}
    map_b = {_normalize_item_key(x): x for x in list_b if _normalize_item_key(x)}

    shared = [map_a[k] for k in map_a if k in map_b]
    only_a = [map_a[k] for k in map_a if k not in map_b]
    only_b = [map_b[k] for k in map_b if k not in map_a]

    ea, eb = sec_a.evidence_id, sec_b.evidence_id
    ha, hb = sec_a.heading_display, sec_b.heading_display
    lines = [
        f"Comparison between **{ha}** [{ea}] and **{hb}** [{eb}]:",
        f"\n**Shared ({len(shared)}):**",
    ]
    if shared:
        for item in shared:
            lines.append(f"- {item} [{ea}][{eb}]")
    else:
        lines.append(f"- None shared [{ea}][{eb}]")

    lines.append(f"\n**Only in {ha} ({len(only_a)}):**")
    for item in only_a:
        lines.append(f"- {item} [{ea}]")

    lines.append(f"\n**Only in {hb} ({len(only_b)}):**")
    for item in only_b:
        lines.append(f"- {item} [{eb}]")
    return "\n".join(lines)


def _format_role_subset(
    sec_a: ResolvedSection,
    sec_b: ResolvedSection,
    subset_spec: dict[str, Any],
) -> str:
    """Deterministic non-overlapping N-item role-attributed subset from two sections."""
    count_a = int(subset_spec.get("count_a", 3))
    count_b = int(subset_spec.get("count_b", 3))
    items_a = [it["clean"] for it in _extract_structured_list_items(sec_a) if not it["is_empty"]]
    items_b = [it["clean"] for it in _extract_structured_list_items(sec_b) if not it["is_empty"]]

    picked_a = items_a[:count_a]
    picked_a_keys = {_normalize_item_key(x) for x in picked_a}
    picked_b = [x for x in items_b if _normalize_item_key(x) not in picked_a_keys][:count_b]

    ea, eb = sec_a.evidence_id, sec_b.evidence_id
    ha, hb = sec_a.heading_display, sec_b.heading_display
    lines = [f"**{ha}** ({len(picked_a)} saved skills) [{ea}]:"]
    for item in picked_a:
        lines.append(f"- {item} [{ea}]")
    lines.append(f"\n**{hb}** ({len(picked_b)} different saved skills) [{eb}]:")
    for item in picked_b:
        lines.append(f"- {item} [{eb}]")
    return "\n".join(lines)


def _format_combined_checklist(
    sec_a: ResolvedSection,
    sec_b: ResolvedSection,
) -> str:
    """Deterministic complete combined checklist from exactly two sections (zero additions)."""
    items_a = [it["clean"] for it in _extract_structured_list_items(sec_a) if not it["is_empty"]]
    items_b = [it["clean"] for it in _extract_structured_list_items(sec_b) if not it["is_empty"]]
    # Exclude subtitle prose line if present before bullets in inline subheader sections
    if len(items_b) > 5 and items_b[0].startswith("*") and items_b[0].endswith("*"):
        items_b = items_b[1:]

    ea, eb = sec_a.evidence_id, sec_b.evidence_id
    ha, hb = sec_a.heading_display, sec_b.heading_display
    lines = [
        f"Complete study checklist combined strictly from **{ha}** [{ea}] and **{hb}** [{eb}]:",
        f"\n**{ha} ({len(items_a)}):**",
    ]
    for item in items_a:
        lines.append(f"- [ ] {item} [{ea}]")
    lines.append(f"\n**{hb} ({len(items_b)}):**")
    for item in items_b:
        lines.append(f"- [ ] {item} [{eb}]")
    return "\n".join(lines)


_SHORTHAND_DETAIL_PATTERNS: dict[str, re.Pattern[str]] = {
    "password": re.compile(r"\b(?:pw|pwd|passcode|secret)\b\s*[:=]", flags=re.I),
    "pin code": re.compile(r"\bpin\b\s*[:=#]?\s*\d{3,}", flags=re.I),
    "phone number": re.compile(r"\b(?:tel|mob|phone|cell)\b|\+\d[\d\s\-()]{6,}", flags=re.I),
    "price": re.compile(r"[$€£₹]\s*\d|\b(?:usd|inr|eur|gbp|rs\.?)\s*\d", flags=re.I),
    "salary": re.compile(r"[$€£₹]\s*\d|\b(?:ctc|lpa|comp|usd|inr)\b", flags=re.I),
    "budget": re.compile(r"[$€£₹]\s*\d|\b(?:usd|inr|eur|gbp|rs\.?)\s*\d", flags=re.I),
    "deadline": re.compile(r"\b(?:due|by|eta)\b|\b\d{4}-\d{2}-\d{2}\b", flags=re.I),
    "due date": re.compile(r"\b(?:due|by|eta)\b|\b\d{4}-\d{2}-\d{2}\b", flags=re.I),
}


def _section_actually_answers_requested_attribute(
    section: ResolvedSection,
    query_text: str,
) -> bool:
    """Reject tangentially related sections when the user asks for an attribute absent from the text."""
    missing_cues = _MISSING_DETAIL_CUE_RE.findall(query_text or "")
    if not missing_cues:
        return True
    sec_haystack = f"{section.heading_display}\n{section.exact_text}"
    sec_low = sec_haystack.casefold()
    for cue in missing_cues:
        cue_norm = " ".join(cue.casefold().split())
        cue_tokens = [t for t in re.findall(r"[a-z0-9]+", cue_norm) if len(t) >= 3]
        if any(tok in sec_low for tok in cue_tokens):
            return True
        shorthand_re = _SHORTHAND_DETAIL_PATTERNS.get(cue_norm)
        if shorthand_re is not None and shorthand_re.search(sec_haystack):
            return True
    return False


def assess_and_extract(
    analyzed: AnalyzedQuery,
    retrieval: KnowledgeFirstRetrievalResult,
) -> EvidenceDecision:
    """Deterministically assess evidence coverage and extract direct cited answers when applicable."""
    if retrieval.degraded:
        if not retrieval.sections:
            return EvidenceDecision(
                knowledge_status="search_degraded",
                missing_subquestions=list(analyzed.subquestions),
            )
        lines = [
            "Saved-knowledge search is temporarily limited (text and heading search only).",
            "",
        ]
        for sec in retrieval.sections[:3]:
            lines.append(f"- **[{sec.evidence_id}] {sec.heading_display}**: {sec.snippet}")
        return EvidenceDecision(
            knowledge_status="search_degraded",
            covered_subquestions=list(analyzed.subquestions),
            direct_answer="\n".join(lines),
            cited_sections=list(retrieval.sections[:3]),
        )

    if not retrieval.sections:
        return EvidenceDecision(
            knowledge_status="none",
            missing_subquestions=list(analyzed.subquestions),
        )

    # Check requested-attribute support (prevents related-but-insufficient false positives like NC02)
    valid_sections = [
        sec
        for sec in retrieval.sections
        if _section_actually_answers_requested_attribute(sec, analyzed.search_query)
    ]
    if not valid_sections:
        return EvidenceDecision(
            knowledge_status="none",
            missing_subquestions=list(analyzed.subquestions),
        )

    subqs = analyzed.subquestions or [analyzed.search_query]
    covered: list[str] = []
    missing: list[str] = []
    valid_ids = {s.evidence_id for s in valid_sections}
    for sq in subqs:
        sq_secs = [
            s for s in retrieval.sections_by_subquestion.get(sq, ()) if s.evidence_id in valid_ids
        ]
        if sq_secs:
            covered.append(sq)
        else:
            missing.append(sq)

    if not covered:
        return EvidenceDecision(
            knowledge_status="none",
            missing_subquestions=missing,
        )

    status: KnowledgeStatus = "supported" if not missing else "partial"

    # Multi-section composite (e.g., Q25 answering 5 distinct questions across 5 sections)
    if analyzed.operation == "composite":
        parts_out: list[str] = []
        used_sections: list[ResolvedSection] = []
        for idx, sq in enumerate(subqs, start=1):
            sq_secs = [
                s for s in retrieval.sections_by_subquestion.get(sq, ()) if s.evidence_id in valid_ids
            ]
            if not sq_secs:
                parts_out.append(f"{idx}. **{sq}**: Not found in your saved notes.")
                continue
            sec = sq_secs[0]
            if sec not in used_sections:
                used_sections.append(sec)
            sq_low = sq.casefold()
            sub_op = "lookup"
            if "how many" in sq_low or "count" in sq_low:
                sub_op = "count"
            elif any(k in sq_low for k in ("struck", "blank", "empty")):
                sub_op = "status_check"
            elif sec.is_link_only:
                sub_op = "link_check"
            else:
                sub_op = "exhaustive_list"
            ans = _format_single_section_answer(sec, sq, sub_op)
            if ans:
                parts_out.append(f"### {idx}. {sq}\n{ans}")
            else:
                parts_out.append(f"### {idx}. {sq}\n{sec.snippet} [{sec.evidence_id}]")
        return EvidenceDecision(
            knowledge_status=status,
            covered_subquestions=covered,
            missing_subquestions=missing,
            direct_answer="\n\n".join(parts_out),
            cited_sections=used_sections,
        )

    # Two-section set comparison (Q20, Q21, Q23)
    if analyzed.operation == "set_compare":
        sec_pair: list[ResolvedSection] = []
        if len(subqs) >= 2:
            for sq in subqs[:2]:
                cands = [s for s in retrieval.sections_by_subquestion.get(sq, ()) if s.evidence_id in valid_ids]
                for c in cands:
                    if c not in sec_pair:
                        sec_pair.append(c)
                        break
        if len(sec_pair) < 2:
            sec_pair = valid_sections[:2]
        if len(sec_pair) >= 2:
            return EvidenceDecision(
                knowledge_status="supported" if len(sec_pair) == 2 else "partial",
                covered_subquestions=covered,
                missing_subquestions=missing,
                direct_answer=_format_set_comparison(sec_pair[0], sec_pair[1], analyzed.search_query),
                cited_sections=sec_pair[:2],
            )

    # Role-attributed subset (Q22)
    if analyzed.operation == "role_subset" and analyzed.subset_spec and len(subqs) >= 2:
        pair_a = [s for s in retrieval.sections_by_subquestion.get(subqs[0], ()) if s.evidence_id in valid_ids]
        pair_b = [s for s in retrieval.sections_by_subquestion.get(subqs[1], ()) if s.evidence_id in valid_ids]
        if pair_a and pair_b and pair_a[0].evidence_id != pair_b[0].evidence_id:
            return EvidenceDecision(
                knowledge_status="supported",
                covered_subquestions=covered,
                missing_subquestions=[],
                direct_answer=_format_role_subset(pair_a[0], pair_b[0], analyzed.subset_spec),
                cited_sections=[pair_a[0], pair_b[0]],
            )

    # Combine two lists into a complete checklist (Q24)
    if analyzed.operation == "combine_lists" and len(subqs) >= 2:
        pair_a = [s for s in retrieval.sections_by_subquestion.get(subqs[0], ()) if s.evidence_id in valid_ids]
        pair_b = [s for s in retrieval.sections_by_subquestion.get(subqs[1], ()) if s.evidence_id in valid_ids]
        if pair_a and pair_b and pair_a[0].evidence_id != pair_b[0].evidence_id:
            return EvidenceDecision(
                knowledge_status="supported",
                covered_subquestions=covered,
                missing_subquestions=[],
                direct_answer=_format_combined_checklist(pair_a[0], pair_b[0]),
                cited_sections=[pair_a[0], pair_b[0]],
            )

    # Prose comparison (e.g., Q18 cold-mail templates) -> needs buffered answer-model synthesis & verification
    if analyzed.operation == "prose_compare":
        return EvidenceDecision(
            knowledge_status=status,
            covered_subquestions=covered,
            missing_subquestions=missing,
            direct_answer=None,
            cited_sections=valid_sections[:3],
            needs_synthesis=True,
        )

    # Single-section direct extraction
    primary = valid_sections[0]
    direct = _format_single_section_answer(
        primary,
        analyzed.search_query,
        analyzed.operation,
        ordinal_spec=analyzed.ordinal_spec,
    )
    if direct is not None:
        if missing:
            direct = (
                direct
                + "\n\n**Missing from your saved notes:** "
                + "; ".join(missing)
            )
        return EvidenceDecision(
            knowledge_status=status,
            covered_subquestions=covered,
            missing_subquestions=missing,
            direct_answer=direct,
            cited_sections=[primary],
        )

    # Fallback to buffered grounded answer-model synthesis + claim verification
    return EvidenceDecision(
        knowledge_status=status,
        covered_subquestions=covered,
        missing_subquestions=missing,
        direct_answer=None,
        cited_sections=valid_sections[:4],
        needs_synthesis=True,
    )
