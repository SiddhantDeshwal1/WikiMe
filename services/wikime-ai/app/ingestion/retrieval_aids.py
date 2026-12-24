"""Layer 3 retrieval-only aids (summaries and suggested tags) for V1_053.

Invariants:
- Section summaries are generated only when ``total_tokens > 1500 or section_count >= 4``.
- Every section summary record enforces ``is_retrieval_aid=True`` unconditionally
  (matching migration ``0013`` CHECK constraint ``chk_kss_retrieval_aid_only``).
- Suggested tags are normalized (lowercase, strip, collapse spaces, dedupe, max 5).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Any

_WHITESPACE_RE = re.compile(r"\s+")
_LEADING_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)*[.):\-\s]+")
_SLUG_EDGE_RE = re.compile(r"^[\s\-_.,:;!?]+|[\s\-_.,:;!?]+$")

DEFAULT_MAX_TAGS = 5
SUMMARY_TOKEN_THRESHOLD = 1500
SUMMARY_SECTION_THRESHOLD = 4


def should_generate_section_summary(total_tokens: int, section_count: int) -> bool:
    """Return ``True`` when a document is large/structured enough for Layer 3 summaries."""
    return total_tokens > SUMMARY_TOKEN_THRESHOLD or section_count >= SUMMARY_SECTION_THRESHOLD


def normalize_suggested_tags(
    raw_tags: Iterable[str],
    *,
    max_tags: int = DEFAULT_MAX_TAGS,
) -> list[str]:
    """Normalize, deduplicate, and cap suggested tags (default max 5)."""
    if max_tags <= 0:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_tags:
        if not isinstance(raw, str):
            continue
        cleaned = unicodedata.normalize("NFKC", raw).strip().casefold()
        if any(unicodedata.category(ch).startswith("C") for ch in cleaned):
            cleaned = "".join(ch for ch in cleaned if not unicodedata.category(ch).startswith("C"))
        cleaned = _WHITESPACE_RE.sub(" ", cleaned)
        cleaned = _SLUG_EDGE_RE.sub("", cleaned)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if len(result) >= max_tags:
            break
    return result


def extract_deterministic_tags(
    heading_paths: Iterable[Sequence[str]],
    *,
    max_tags: int = DEFAULT_MAX_TAGS,
) -> list[str]:
    """Extract normalized deterministic tag candidates from section ``heading_path`` lists."""
    candidates: list[str] = []
    for path in heading_paths:
        for segment in path:
            if not isinstance(segment, str):
                continue
            cleaned = _LEADING_NUMBER_RE.sub("", segment.strip())
            if cleaned:
                candidates.append(cleaned)
    return normalize_suggested_tags(candidates, max_tags=max_tags)


def build_section_summary_record(
    *,
    summary_text: str,
    source_spans: Sequence[dict[str, Any]] = (),
    build_id: str | None = None,
    item_id: str | None = None,
    source_revision_id: str | None = None,
    section_id: str | None = None,
    section_order: int | None = None,
    is_retrieval_aid: bool = True,
) -> dict[str, Any]:
    """Build a Layer 3 ``knowledge_section_summaries`` record strictly marked retrieval-only."""
    if is_retrieval_aid is not True:
        raise ValueError(
            "Section summaries must ALWAYS have is_retrieval_aid=True (never citable evidence)."
        )
    text = (summary_text or "").strip()
    if not text:
        raise ValueError("summary_text must be non-empty.")

    record: dict[str, Any] = {
        "summary_text": text,
        "source_spans": [dict(span) for span in source_spans],
        "is_retrieval_aid": True,
    }
    if build_id is not None:
        record["build_id"] = build_id
    if item_id is not None:
        record["item_id"] = item_id
    if source_revision_id is not None:
        record["source_revision_id"] = source_revision_id
    if section_id is not None:
        record["section_id"] = section_id
    if section_order is not None:
        record["section_order"] = section_order
    return record


__all__ = [
    "DEFAULT_MAX_TAGS",
    "SUMMARY_SECTION_THRESHOLD",
    "SUMMARY_TOKEN_THRESHOLD",
    "build_section_summary_record",
    "extract_deterministic_tags",
    "normalize_suggested_tags",
    "should_generate_section_summary",
]
