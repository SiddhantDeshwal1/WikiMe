"""Canonical tag normalization shared by repositories and API layers."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

MAX_TAGS_PER_ITEM = 32
MAX_TAG_LENGTH = 64
_WHITESPACE_RE = re.compile(r"\s+")


class InvalidTagError(ValueError):
    """Raised when a tag set violates normalization limits."""


def normalize_tags(
    tags: Iterable[str],
    *,
    max_tags: int = MAX_TAGS_PER_ITEM,
    max_length: int = MAX_TAG_LENGTH,
) -> list[str]:
    """Return sorted, de-duplicated, NFKC-casefolded tags; reject oversize input."""
    normalized: set[str] = set()
    for raw in tags:
        if not isinstance(raw, str):
            raise InvalidTagError("Tags must be strings.")
        tag = _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", raw)).strip().casefold()
        if not tag:
            continue
        if len(tag) > max_length:
            raise InvalidTagError(f"Tag exceeds {max_length} characters.")
        if any(unicodedata.category(ch).startswith("C") for ch in tag):
            raise InvalidTagError("Tags must not contain control characters.")
        normalized.add(tag)
    if len(normalized) > max_tags:
        raise InvalidTagError(f"At most {max_tags} distinct tags are allowed.")
    return sorted(normalized)
