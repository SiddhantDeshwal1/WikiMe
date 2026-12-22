"""Zero-LLM deterministic review summary & overlap analyzer for lossless ingestion.

Replaces generation-model summarization and conflict commentary on the
knowledge-first ingestion path with strictly source-derived headings,
structural counts, exact links/status markers, and deterministic hash or
embedding-similarity overlap checks.
"""

from __future__ import annotations

import pathlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.extraction.deterministic_support import extract_identifiers
from app.extraction.lossless_parser import LosslessParsedDocument, parse_lossless_blocks


@dataclass(slots=True, frozen=True)
class DeterministicReviewSummary:
    """Source-derived review card fields generated with zero LLM calls."""

    title: str
    summary: str
    topics: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    claims: list[str] = field(default_factory=list)
    heading_paths: list[list[str]] = field(default_factory=list)
    link_count: int = 0
    strikethrough_count: int = 0
    empty_list_slot_count: int = 0


def _derive_title(
    parsed_doc: LosslessParsedDocument,
    *,
    filename: str = "",
) -> str:
    clean_name = pathlib.Path(filename).stem.strip() if filename else ""
    for block in parsed_doc.blocks:
        if block.block_type == "heading" and int(block.metadata.get("level", 2)) == 1:
            heading_title = str(block.metadata.get("title") or "").strip()
            if heading_title and not clean_name:
                return heading_title[:200]
            break
    if clean_name:
        return clean_name[:200]
    for block in parsed_doc.blocks:
        first_line = next((ln.strip().lstrip("#*- ") for ln in block.text.splitlines() if ln.strip()), "")
        if first_line:
            return first_line[:200]
    return "Untitled Note"


def build_deterministic_review_summary(
    source_text: str,
    *,
    filename: str = "",
    file_extension: str | None = None,
    parsed_doc: LosslessParsedDocument | None = None,
) -> DeterministicReviewSummary:
    """Build deterministic title, outline summary, topics, and entities without LLM calls."""
    doc = parsed_doc or parse_lossless_blocks(
        source_text,
        document_title=filename or None,
        file_extension=file_extension,
    )
    title = _derive_title(doc, filename=filename)

    heading_paths: list[list[str]] = []
    topics: list[str] = []
    seen_topics: set[str] = set()
    link_count = 0
    strikethrough_count = 0
    empty_slot_count = 0
    list_block_count = 0

    for block in doc.blocks:
        if block.block_type == "heading":
            hp = list(block.heading_path)
            heading_paths.append(hp)
            leaf = hp[-1].strip() if hp else ""
            if leaf and leaf.casefold() not in seen_topics:
                seen_topics.add(leaf.casefold())
                topics.append(leaf[:80])
        elif block.block_type == "list":
            list_block_count += 1
        elif block.metadata.get("is_inline_subheader"):
            sub_title = str(block.metadata.get("inline_subheader_title") or "").strip()
            if sub_title and sub_title.casefold() not in seen_topics:
                seen_topics.add(sub_title.casefold())
                topics.append(sub_title[:80])

        link_count += len(block.metadata.get("links") or ())
        strikethrough_count += len(block.metadata.get("strikethrough_spans") or ())
        empty_slot_count += len(block.metadata.get("empty_slot_markers") or ())

    entities: list[str] = []
    seen_entities: set[str] = set()
    for ident in extract_identifiers(source_text[:40_000]):
        cleaned = ident.strip()
        if cleaned and cleaned.casefold() not in seen_entities:
            seen_entities.add(cleaned.casefold())
            entities.append(cleaned[:80])
            if len(entities) >= 25:
                break

    # Compose deterministic, non-speculative review summary
    line_count = len(source_text.splitlines())
    stats_parts = [f"{len(doc.blocks)} structural blocks", f"{line_count} lines"]
    if heading_paths:
        stats_parts.append(f"{len(heading_paths)} headings")
    if list_block_count:
        stats_parts.append(f"{list_block_count} lists")
    if link_count:
        stats_parts.append(f"{link_count} links")

    summary_lines = [f"Deterministic lossless parse ({', '.join(stats_parts)})."]
    if topics:
        preview_topics = topics[:12]
        suffix = f" (+{len(topics) - len(preview_topics)} more)" if len(topics) > len(preview_topics) else ""
        summary_lines.append(f"Sections: {', '.join(preview_topics)}{suffix}.")
    else:
        opening = " ".join(source_text.split())[:280].strip()
        if opening:
            summary_lines.append(f"Excerpt: {opening}")

    return DeterministicReviewSummary(
        title=title,
        summary=" ".join(summary_lines)[:1200],
        topics=topics[:15],
        entities=entities,
        claims=[],
        heading_paths=heading_paths,
        link_count=link_count,
        strikethrough_count=strikethrough_count,
        empty_list_slot_count=empty_slot_count,
    )


def build_deterministic_overlap_result(
    *,
    exact_matches: Sequence[dict[str, Any]],
    similar_matches: Sequence[dict[str, Any]] = (),
    summary_embedding: list[float] | None = None,
) -> dict[str, Any]:
    """Assemble deterministic conflict/warning payloads with zero LLM comparator calls."""
    warnings: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for item in exact_matches:
        eid = str(item["id"])
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        conflicts.append(
            {
                "existing_item_id": eid,
                "existing_version_id": str(item["current_version_id"])
                if item.get("current_version_id") is not None
                else None,
                "existing_title": item.get("title") or "Untitled Memory",
                "existing_summary": item.get("summary") or "",
                "match_kind": "EXACT_HASH_DUPLICATE",
                "similarity_score": 1.0,
                "requires_resolution": True,
                "claim_comparison": {
                    "relationship": "DUPLICATE",
                    "reason": "Identical normalized content hash detected deterministically.",
                },
            }
        )

    for hit in similar_matches:
        eid = str(hit.get("existing_item_id") or "")
        if not eid or eid in seen_ids:
            continue
        seen_ids.add(eid)
        score = float(hit.get("similarity_score") or 0.0)
        if score >= 0.90:
            conflicts.append(
                {
                    "existing_item_id": eid,
                    "existing_version_id": hit.get("existing_version_id"),
                    "existing_title": hit.get("existing_title") or "Untitled Memory",
                    "existing_summary": hit.get("existing_summary") or "",
                    "match_kind": "HIGH_SIMILARITY",
                    "similarity_score": round(score, 4),
                    "requires_resolution": True,
                    "claim_comparison": {
                        "relationship": "HIGH_SIMILARITY",
                        "reason": "High semantic embedding similarity (>= 0.90) detected deterministically.",
                    },
                }
            )
        elif score >= 0.80:
            warnings.append(
                {
                    "existing_item_id": eid,
                    "existing_title": hit.get("existing_title") or "Untitled Memory",
                    "existing_summary": hit.get("existing_summary") or "",
                    "similarity_score": round(score, 4),
                    "match_kind": "SIMILARITY_WARNING",
                    "reason": "Moderate semantic overlap (0.80-0.90) detected deterministically.",
                }
            )

    return {
        "warnings": warnings,
        "conflicts": conflicts,
        "summary_embedding": list(summary_embedding or ()),
    }
