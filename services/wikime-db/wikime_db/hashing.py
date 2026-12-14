"""Shared exact source SHA-256 hashing and approximate normalized fingerprinting."""

from __future__ import annotations

import hashlib


def compute_exact_source_sha256(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of exact UTF-8 source text.

    Preserves case, symbols, indentation, Unicode accents, line breaks, and all
    whitespace. Rejects ``None`` and non-``str`` inputs with ``TypeError``.
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_approx_fingerprint(text: str) -> str:
    """Return the approximate SHA-256 fingerprint of normalized, case-folded text.

    Explicitly separate from exact source hashing: trims surrounding whitespace,
    collapses internal whitespace runs to single spaces, and applies Unicode
    ``casefold()`` before hashing.
    """
    if text is not None and not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    normalized = " ".join((text or "").strip().split()).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


__all__ = [
    "compute_approx_fingerprint",
    "compute_exact_source_sha256",
]
