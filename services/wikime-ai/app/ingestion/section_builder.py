"""Deterministic section builder and Layer 2 structural unit extractor (V1_053).

Pure, zero-LLM transformation from raw ``source_text`` (via
:func:`app.extraction.lossless_parser.parse_lossless_blocks`) into:
- Canonical ``knowledge_sections`` dicts matching migration ``0012``.
- Deterministic ``knowledge_units`` dicts (``extraction_origin="deterministic_structural"``)
  matching migration ``0013``: ``list_item``, ``table_row``, ``reference``,
  and ``blank_slot``.

Every section strictly satisfies ``source_text[char_start:char_end] == exact_text``,
and every structural unit carries exact character/line provenance back to the
unmodified source text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.extraction.lossless_parser import (
    LosslessBlock,
    LosslessParsedDocument,
    parse_lossless_blocks,
)

_PLAN_HEADING_RE = re.compile(
    r"\b(?:places?\s+to\s+visit|wishlist(?:ed)?|bucket\s+list|want\s+to|"
    r"plan(?:s|ned)?|upcoming|todo|to-do|goals?|ideas?)\b",
    flags=re.IGNORECASE,
)
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<!\()(https?://[^\s<>)\]]+)")
_LIST_MARKER_RE = re.compile(r"^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]*")


@dataclass(frozen=True, slots=True)
class SectionBuildResult:
    """Output of deterministic section grouping and structural unit extraction."""

    source_text: str
    source_sha256: str
    document_title: str | None
    file_extension: str | None
    blocks: tuple[LosslessBlock, ...]
    sections: tuple[dict[str, Any], ...]
    structural_units: tuple[dict[str, Any], ...]
    total_tokens_est: int
    page_map: tuple[dict[str, Any], ...] = ()


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _compute_line_range(full_source: str, char_start: int, char_end: int) -> tuple[int, int]:
    line_start = full_source.count("\n", 0, char_start) + 1
    end_pos = max(char_start, char_end - 1)
    line_end = full_source.count("\n", 0, end_pos) + 1
    return line_start, max(line_start, line_end)


def _trim_trailing_newlines(full_source: str, start: int, end: int) -> int:
    """Trim only CR/LF characters from ``end``, preserving spaces (e.g. ``'6. '``)."""
    while end > start and full_source[end - 1] in ("\r", "\n"):
        end -= 1
    return end


def _extract_line_links(text: str, base_offset: int) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []
    for match in _MD_LINK_RE.finditer(text):
        s, e = match.span()
        occupied.append((s, e))
        links.append(
            {
                "label": match.group(1).strip() or None,
                "url": match.group(2).strip(),
                "start": base_offset + s,
                "end": base_offset + e,
            }
        )
    for match in _BARE_URL_RE.finditer(text):
        s, e = match.span()
        if any(os_ <= s and e <= oe for os_, oe in occupied):
            continue
        url = match.group(1).rstrip(".,;:!?")
        links.append(
            {
                "label": None,
                "url": url,
                "start": base_offset + s,
                "end": base_offset + s + len(url),
            }
        )
    links.sort(key=lambda item: item["start"])
    return links


def _is_link_only_fragment(text: str, links: Sequence[Mapping[str, Any]]) -> bool:
    if not links:
        return False
    stripped = _MD_LINK_RE.sub("", text)
    stripped = _BARE_URL_RE.sub("", stripped)
    stripped = _LIST_MARKER_RE.sub("", stripped)
    stripped = re.sub(r"[\s\-:|()\[\]]+", "", stripped)
    return stripped == ""


def _lookup_page_number(
    char_start: int,
    page_map: Sequence[Mapping[str, Any]],
) -> int | None:
    for entry in page_map:
        p_start = entry.get("char_start")
        p_end = entry.get("char_end")
        p_num = entry.get("page_number")
        if (
            p_start is not None
            and p_end is not None
            and p_num is not None
            and int(p_start) <= char_start < int(p_end)
        ):
            return int(p_num)
    return None


def _make_span(
    full_source: str,
    char_start: int,
    char_end: int,
    page_map: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    line_start, line_end = _compute_line_range(full_source, char_start, char_end)
    span: dict[str, Any] = {
        "char_start": char_start,
        "char_end": char_end,
        "line_start": line_start,
        "line_end": line_end,
    }
    page_number = _lookup_page_number(char_start, page_map)
    if page_number is not None:
        span["page_number"] = page_number
    return span


def _make_structural_unit(
    *,
    full_source: str,
    section_order: int,
    heading_display: str,
    unit_type: str,
    subject: str,
    subject_scope: str,
    epistemic_status: str,
    char_start: int,
    char_end: int,
    page_map: Sequence[Mapping[str, Any]],
    related_entities: Sequence[str] = (),
    context_hint: str | None = None,
) -> dict[str, Any]:
    exact_text = full_source[char_start:char_end]
    prefix_parts: list[str] = []
    if heading_display:
        prefix_parts.append(heading_display)
    if context_hint:
        prefix_parts.append(context_hint)
    contextual_prefix = f"[{' | '.join(prefix_parts)}] " if prefix_parts else ""
    retrieval_text = f"{contextual_prefix}{exact_text}".strip()

    return {
        "section_order": section_order,
        "extraction_origin": "deterministic_structural",
        "unit_type": unit_type,
        "subject": subject,
        "subject_scope": subject_scope,
        "attributed_speaker": None,
        "epistemic_status": epistemic_status,
        "stated_source_date": None,
        "event_at": None,
        "due_at": None,
        "valid_from": None,
        "valid_to": None,
        "date_precision": "none",
        "raw_time_expression": None,
        "exact_text": exact_text,
        "related_entities": list(related_entities),
        "source_spans": [_make_span(full_source, char_start, char_end, page_map)],
        "confidence": 1.0,
        "publication_state": "AUTO_PUBLISHED",
        "review_reason": None,
        "contextual_prefix": contextual_prefix,
        "retrieval_text": retrieval_text,
    }


def _group_blocks_into_sections(
    blocks: Sequence[LosslessBlock],
) -> list[tuple[int | None, list[str], list[LosslessBlock]]]:
    """Group parsed blocks into ordered section buckets.

    Returns tuples of ``(parent_section_index, heading_path, group_blocks)``.
    Each heading starts a new section; heading-free content creates a single root section.
    """
    if not blocks:
        return []

    groups: list[tuple[int | None, list[str], list[LosslessBlock]]] = []
    heading_stack: list[tuple[int, int]] = []  # (heading_level, section_index)
    current_blocks: list[LosslessBlock] = []
    current_parent: int | None = None
    current_heading_path: list[str] = []

    def _flush() -> None:
        if current_blocks:
            groups.append((current_parent, list(current_heading_path), list(current_blocks)))

    for block in blocks:
        if block.block_type == "heading":
            _flush()
            level = int(block.metadata.get("level") or len(block.heading_path) or 1)
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            parent_idx = heading_stack[-1][1] if heading_stack else None
            sec_idx = len(groups)
            heading_stack.append((level, sec_idx))
            current_parent = parent_idx
            current_heading_path = list(block.heading_path)
            current_blocks = [block]
        else:
            if not current_blocks:
                # Preamble or heading-free document root section
                current_parent = None
                current_heading_path = list(block.heading_path)
            current_blocks.append(block)

    _flush()
    return groups


def _extract_table_row_units(
    block: LosslessBlock,
    *,
    full_source: str,
    section_order: int,
    heading_display: str,
    page_map: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    columns = [str(c).strip() for c in (block.metadata.get("columns") or []) if str(c).strip()]
    context_hint = f"columns: {', '.join(columns)}" if columns else None

    cursor = block.start
    for line_idx, raw_line in enumerate(block.text.splitlines(keepends=True)):
        line_start = cursor
        cursor += len(raw_line)
        if line_idx < 2:
            # Skip pipe-table header and delimiter rows
            continue
        line_end = _trim_trailing_newlines(full_source, line_start, cursor)
        if line_end <= line_start or not full_source[line_start:line_end].strip():
            continue
        subject = f"Table row {line_idx - 1}"
        units.append(
            _make_structural_unit(
                full_source=full_source,
                section_order=section_order,
                heading_display=heading_display,
                unit_type="table_row",
                subject=subject,
                subject_scope="general_reference",
                epistemic_status="active",
                char_start=line_start,
                char_end=line_end,
                page_map=page_map,
                context_hint=context_hint,
            )
        )
    return units


def _extract_list_units(
    block: LosslessBlock,
    *,
    full_source: str,
    section_order: int,
    heading_display: str,
    is_plan_section: bool,
    page_map: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(units, list_items_json, empty_slots_json)`` for a list block."""
    units: list[dict[str, Any]] = []
    list_items_out: list[dict[str, Any]] = []
    empty_slots_out: list[dict[str, Any]] = []

    raw_items = block.metadata.get("list_items") or []
    for item in raw_items:
        item_start = int(item["start"])
        item_end = _trim_trailing_newlines(full_source, item_start, int(item["end"]))
        if item_end <= item_start:
            continue
        line_start, line_end = _compute_line_range(full_source, item_start, item_end)
        raw_text = str(item.get("raw_text") or "")
        is_empty = bool(item.get("is_empty"))
        is_struck = bool(item.get("is_struck_through"))
        item_links = list(item.get("links") or [])
        marker = str(item.get("marker") or "")
        ordered = bool(item.get("ordered"))

        enriched_item = {
            **item,
            "start": item_start,
            "end": item_end,
            "line_start": line_start,
            "line_end": line_end,
        }
        list_items_out.append(enriched_item)

        if is_empty:
            empty_slots_out.append(
                {
                    "marker": marker,
                    "ordered": ordered,
                    "char_start": item_start,
                    "char_end": item_end,
                    "line_start": line_start,
                    "line_end": line_end,
                }
            )
            units.append(
                _make_structural_unit(
                    full_source=full_source,
                    section_order=section_order,
                    heading_display=heading_display,
                    unit_type="blank_slot",
                    subject=f"Blank list slot {marker}".strip(),
                    subject_scope="unknown",
                    epistemic_status="unknown",
                    char_start=item_start,
                    char_end=item_end,
                    page_map=page_map,
                )
            )
            continue

        if is_struck:
            epistemic_status = "struck_through"
        elif is_plan_section:
            epistemic_status = "planned"
        else:
            epistemic_status = "unknown"

        if item_links and _is_link_only_fragment(raw_text, item_links):
            unit_type = "reference"
            subject_scope = "general_reference"
            related = [str(lnk["url"]) for lnk in item_links if lnk.get("url")]
            if not is_struck and not is_plan_section:
                epistemic_status = "active"
            subject = f"Reference link: {related[0]}" if related else "Reference link"
        else:
            unit_type = "list_item"
            subject_scope = "unknown"
            related = [str(lnk["url"]) for lnk in item_links if lnk.get("url")]
            clean_label = str(item.get("clean_text") or raw_text).strip()
            subject = clean_label[:120] if clean_label else f"List item {marker}".strip()

        units.append(
            _make_structural_unit(
                full_source=full_source,
                section_order=section_order,
                heading_display=heading_display,
                unit_type=unit_type,
                subject=subject,
                subject_scope=subject_scope,
                epistemic_status=epistemic_status,
                char_start=item_start,
                char_end=item_end,
                page_map=page_map,
                related_entities=related,
            )
        )

    return units, list_items_out, empty_slots_out


def _extract_reference_line_units(
    block: LosslessBlock,
    *,
    full_source: str,
    section_order: int,
    heading_display: str,
    page_map: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    cursor = block.start
    for raw_line in block.text.splitlines(keepends=True):
        line_start = cursor
        cursor += len(raw_line)
        line_end = _trim_trailing_newlines(full_source, line_start, cursor)
        if line_end <= line_start:
            continue
        line_text = full_source[line_start:line_end]
        line_links = _extract_line_links(line_text, line_start)
        if not line_links:
            continue
        urls = [str(lnk["url"]) for lnk in line_links if lnk.get("url")]
        label = next((str(lnk["label"]) for lnk in line_links if lnk.get("label")), None)
        subject = f"Reference: {label}" if label else f"Reference: {urls[0]}"
        units.append(
            _make_structural_unit(
                full_source=full_source,
                section_order=section_order,
                heading_display=heading_display,
                unit_type="reference",
                subject=subject[:160],
                subject_scope="general_reference",
                epistemic_status="active",
                char_start=line_start,
                char_end=line_end,
                page_map=page_map,
                related_entities=urls,
            )
        )
    return units


def build_sections_and_structural_units(
    source_text: str,
    *,
    document_title: str | None = None,
    file_extension: str | None = None,
    page_map: Sequence[Mapping[str, Any]] | None = None,
) -> SectionBuildResult:
    """Build canonical ``knowledge_sections`` and deterministic Layer 2 units (0 LLM calls).

    Invariants guaranteed on return:
    - Every section matches ``source_text[sec["char_start"]:sec["char_end"]] == sec["exact_text"]``.
    - Heading-free bare text or mixed lists produce exactly one root section.
    - ``~~struck~~`` items preserve ``epistemic_status="struck_through"``.
    - Items under wishlist/plan/places-to-visit headings use ``epistemic_status="planned"``
      (never ``"completed"``).
    - Blank list slots (e.g. ``"6. "``) emit ``unit_type="blank_slot"`` and populate ``empty_slots_json``.
    - All unknown dates remain ``None`` with ``date_precision="none"``.
    """
    parsed: LosslessParsedDocument = parse_lossless_blocks(
        source_text,
        document_title=document_title,
        file_extension=file_extension,
    )
    normalized_page_map = tuple(dict(entry) for entry in (page_map or ()))
    if not parsed.blocks:
        return SectionBuildResult(
            source_text=source_text,
            source_sha256=parsed.source_sha256,
            document_title=document_title,
            file_extension=file_extension,
            blocks=(),
            sections=(),
            structural_units=(),
            total_tokens_est=0,
            page_map=normalized_page_map,
        )

    groups = _group_blocks_into_sections(parsed.blocks)
    sections: list[dict[str, Any]] = []
    structural_units: list[dict[str, Any]] = []

    for section_order, (parent_idx, heading_path, group_blocks) in enumerate(groups):
        char_start = group_blocks[0].start
        char_end = group_blocks[-1].end
        exact_text = source_text[char_start:char_end]
        if char_start >= char_end or source_text[char_start:char_end] != exact_text:
            raise ValueError(
                f"Section {section_order} span invariant failed for [{char_start}:{char_end}]."
            )

        line_start, line_end = _compute_line_range(source_text, char_start, char_end)
        heading_display = " > ".join(heading_path) if heading_path else (document_title or "")
        is_plan_section = bool(heading_path and _PLAN_HEADING_RE.search(" > ".join(heading_path)))

        links_json: list[dict[str, Any]] = []
        strikethrough_json: list[dict[str, Any]] = []
        empty_slots_json: list[dict[str, Any]] = []
        list_items_json: list[dict[str, Any]] = []

        non_heading_blocks = [b for b in group_blocks if b.block_type != "heading"]
        is_link_only = bool(
            non_heading_blocks
            and all(bool(b.metadata.get("is_link_only")) for b in non_heading_blocks)
        )

        for block in group_blocks:
            links_json.extend(block.metadata.get("links") or [])
            strikethrough_json.extend(block.metadata.get("strikethrough_spans") or [])

            if block.block_type == "list":
                units, items_meta, empty_meta = _extract_list_units(
                    block,
                    full_source=source_text,
                    section_order=section_order,
                    heading_display=heading_display,
                    is_plan_section=is_plan_section,
                    page_map=normalized_page_map,
                )
                structural_units.extend(units)
                list_items_json.extend(items_meta)
                empty_slots_json.extend(empty_meta)
            elif block.block_type == "table":
                structural_units.extend(
                    _extract_table_row_units(
                        block,
                        full_source=source_text,
                        section_order=section_order,
                        heading_display=heading_display,
                        page_map=normalized_page_map,
                    )
                )
            elif block.block_type in ("paragraph", "plain") and block.metadata.get("links"):
                structural_units.extend(
                    _extract_reference_line_units(
                        block,
                        full_source=source_text,
                        section_order=section_order,
                        heading_display=heading_display,
                        page_map=normalized_page_map,
                    )
                )

        if is_link_only and not links_json:
            is_link_only = False

        sections.append(
            {
                "section_order": section_order,
                "parent_section_index": parent_idx,
                "heading_path": heading_path,
                "sibling_headings": [],  # Filled in post-pass below
                "heading_display": heading_display,
                "char_start": char_start,
                "char_end": char_end,
                "line_start": line_start,
                "line_end": line_end,
                "exact_text": exact_text,
                "block_count": len(group_blocks),
                "is_link_only": is_link_only,
                "links_json": links_json,
                "strikethrough_json": strikethrough_json,
                "empty_slots_json": empty_slots_json,
                "list_items_json": list_items_json,
            }
        )

    # Populate sibling_headings for sections sharing the same parent_section_index
    by_parent: dict[int | None, list[dict[str, Any]]] = {}
    for sec in sections:
        if sec["heading_path"]:
            by_parent.setdefault(sec["parent_section_index"], []).append(sec)
    for siblings in by_parent.values():
        if len(siblings) <= 1:
            continue
        for sec in siblings:
            own_leaf = sec["heading_path"][-1]
            sec["sibling_headings"] = [
                other["heading_path"][-1]
                for other in siblings
                if other["section_order"] != sec["section_order"]
                and other["heading_path"][-1] != own_leaf
            ]

    return SectionBuildResult(
        source_text=source_text,
        source_sha256=parsed.source_sha256,
        document_title=document_title,
        file_extension=file_extension,
        blocks=parsed.blocks,
        sections=tuple(sections),
        structural_units=tuple(structural_units),
        total_tokens_est=_estimate_tokens(source_text),
        page_map=normalized_page_map,
    )


__all__ = [
    "SectionBuildResult",
    "build_sections_and_structural_units",
]
