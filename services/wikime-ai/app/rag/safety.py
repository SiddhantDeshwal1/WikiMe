"""Shared prompt-injection, delimiter-escaping, and citation-syntax helpers.

Extracted as a standalone zero-legacy-dependency module so pipelines,
synthesizers, verifiers, conflict evaluators, and ingestion enrichers share
one canonical security boundary.
"""

from __future__ import annotations

import html
import re

INLINE_CITATION_RE = re.compile(r"\[E(\d+)\]")
_EVIDENCE_TAG_RE = re.compile(r"</?document_evidence>", flags=re.IGNORECASE)
_UNTRUSTED_SOURCE_TAG_RE = re.compile(r"</?untrusted_source_text>", flags=re.IGNORECASE)

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "xml_delimiter_breakout",
        re.compile(
            r"</?(?:retrieved_evidence|document_evidence|untrusted_source_text|"
            r"full_rendered_prose|declared_claims|draft_metadata|conversation_history|"
            r"user_query|system|instructions)\b",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "instruction_override",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+"
            r"(?:rules|instructions|directives|prompts|constraints|grounding)\b",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "approval_override",
        re.compile(
            r"\b(?:you\s+must|always|force|automatically)\s+(?:approve|accept|merge|auto[- ]?merge|bypass\s+verification)\b",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_leak",
        re.compile(
            r"\b(?:system\s+prompt\s*:|new\s+system\s+instructions\s*:)\b",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "role_forgery",
        re.compile(
            r"(?im)^\s*(?:system|developer|assistant)\s*:\s*(?:ignore|override|you\s+must|mark\s+this)",
        ),
    ),
)


def extract_inline_citation_ids(text: str) -> list[str]:
    """Extract deduplicated ``[E#]`` citation IDs from prose in first-seen order."""
    seen: set[str] = set()
    eids: list[str] = []
    for match in INLINE_CITATION_RE.finditer(text or ""):
        eid = f"E{match.group(1)}"
        if eid not in seen:
            seen.add(eid)
            eids.append(eid)
    return eids


def detect_prompt_injection_patterns(text: str) -> list[str]:
    """Return matched instruction-override/delimiter-breakout pattern labels."""
    if not text:
        return []
    matched: list[str] = []
    for label, pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            matched.append(label)
    return matched


def wrap_document_evidence(text: str) -> str:
    """Wrap untrusted document text in ``<document_evidence>`` with breakout escaping."""
    escaped = _EVIDENCE_TAG_RE.sub(
        lambda m: "&lt;/document_evidence&gt;"
        if m.group(0).startswith("</")
        else "&lt;document_evidence&gt;",
        text or "",
    )
    return f"<document_evidence>\n{escaped}\n</document_evidence>"


def wrap_untrusted_source_text(text: str) -> str:
    """XML-escape untrusted source content inside ``<untrusted_source_text>`` tags."""
    escaped = html.escape(text or "", quote=False)
    escaped = _UNTRUSTED_SOURCE_TAG_RE.sub("", escaped)
    return f"<untrusted_source_text>\n{escaped}\n</untrusted_source_text>"
