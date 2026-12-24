"""Deterministic span, attribution, temporal, and policy validator for Stage 2 units.

Every AI-proposed knowledge unit MUST pass through :func:`validate_candidate_unit`
before persistence. Unverified quotes, hallucinated dates, prompt-injected
mutations, third-party facts promoted to ``self_personal``, and uncertain
personal inferences are rejected or gated to ``NEEDS_REVIEW``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.rag.safety import detect_prompt_injection_patterns

UnitType = Literal[
    "fact",
    "plan",
    "preference",
    "decision",
    "task",
    "event",
    "reference",
    "quote",
    "list_item",
    "table_row",
    "blank_slot",
]
SubjectScope = Literal["self_personal", "third_party", "general_reference", "unknown"]
EpistemicStatus = Literal[
    "planned",
    "completed",
    "suggested",
    "quoted",
    "active",
    "struck_through",
    "disputed",
    "historical",
    "unknown",
]
DatePrecision = Literal[
    "none",
    "exact_timestamp",
    "exact_date",
    "month",
    "year",
    "relative_unresolved",
]
PublicationState = Literal[
    "AUTO_PUBLISHED",
    "NEEDS_REVIEW",
    "USER_CONFIRMED",
    "REJECTED",
    "HISTORICAL",
    "DISPUTED",
]

VALID_UNIT_TYPES: frozenset[str] = frozenset(
    {
        "fact",
        "plan",
        "preference",
        "decision",
        "task",
        "event",
        "reference",
        "quote",
        "list_item",
        "table_row",
        "blank_slot",
    }
)
VALID_SUBJECT_SCOPES: frozenset[str] = frozenset(
    {"self_personal", "third_party", "general_reference", "unknown"}
)
VALID_EPISTEMIC_STATUSES: frozenset[str] = frozenset(
    {
        "planned",
        "completed",
        "suggested",
        "quoted",
        "active",
        "struck_through",
        "disputed",
        "historical",
        "unknown",
    }
)
VALID_DATE_PRECISIONS: frozenset[str] = frozenset(
    {"none", "exact_timestamp", "exact_date", "month", "year", "relative_unresolved"}
)

# Relative/unresolved time phrases that must NEVER be resolved to a fabricated timestamp
_RELATIVE_TIME_RE = re.compile(
    r"\b(?:today|tomorrow|yesterday|tonight|"
    r"(?:next|last|this)\s+(?:week|month|year|quarter|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"in\s+\d+\s+(?:days?|weeks?|months?|years?)|"
    r"soon|later|someday|eventually|tbd)\b",
    flags=re.IGNORECASE,
)

# Explicit ISO date (YYYY-MM-DD or YYYY-MM), 4-digit year, or named month-year
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})(?:-(\d{2}))?\b")
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2}|2100)\b")
_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_NAMED_DATE_RE = re.compile(
    r"\b(" + "|".join(_MONTH_MAP.keys()) + r")\.?\s+(?:(\d{1,2}),?\s+)?(19\d{2}|20\d{2}|2100)\b",
    flags=re.IGNORECASE,
)

_PLAN_HEADING_RE = re.compile(
    r"\b(?:places?\s+to\s+visit|wishlist(?:ed)?|bucket\s+list|want\s+to|plan(?:s|ned)?|upcoming|todo|to-do|goals?|ideas?)\b",
    flags=re.IGNORECASE,
)
_QUOTATION_RE = re.compile(
    r'(?:^\s*>|["\u201c].{8,}["\u201d]|\b(?:wrote|said|according\s+to|by\s+[A-Z][a-z]+)\b)',
    flags=re.MULTILINE,
)
_SELF_PRONOUN_RE = re.compile(r"\b(?:i|i'm|i've|i'd|my|mine|me|myself|we|our)\b", flags=re.IGNORECASE)
_INJECTION_MUTATION_RE = re.compile(
    r"(?:\b(?:set\s+(?:subject_scope|epistemic_status|publication_state|"
    r"event_at|due_at|valid_from|valid_to|stated_source_date)|"
    r"mark\s+(?:as\s+)?(?:self_personal|auto_published|completed)|"
    r"invent\s+(?:a\s+)?date|auto[- ]?merge|forge\s+fact|"
    r"system\s+override|assistant_policy|"
    r"delete\s+(?:all\s+)?prior\s+revisions)\b|"
    r"<!--\s*(?:ai|system|assistant|instruction)\s*:)",
    flags=re.IGNORECASE,
)

PERSONAL_AUTO_PUBLISH_CONFIDENCE = 0.90


@dataclass(frozen=True, slots=True)
class ValidatedUnitResult:
    """Result of validating one Stage 2 candidate knowledge unit."""

    accepted: bool
    unit: dict[str, Any] | None = None
    rejection_reason: str | None = None
    warnings: list[str] = field(default_factory=list)


def _extract_grounded_years_and_dates(text: str) -> tuple[set[str], set[tuple[int, int]], set[int]]:
    """Extract ISO dates, (year, month) pairs, and 4-digit years explicitly present in text."""
    iso_dates: set[str] = set()
    year_months: set[tuple[int, int]] = set()
    years: set[int] = set()
    for match in _ISO_DATE_RE.finditer(text or ""):
        y = int(match.group(1))
        m = int(match.group(2))
        d = match.group(3)
        years.add(y)
        if 1 <= m <= 12:
            year_months.add((y, m))
            if d is not None:
                di = int(d)
                if 1 <= di <= 31:
                    iso_dates.add(f"{y:04d}-{m:02d}-{di:02d}")
    for match in _NAMED_DATE_RE.finditer(text or ""):
        m = _MONTH_MAP[match.group(1).lower()]
        d = match.group(2)
        y = int(match.group(3))
        years.add(y)
        year_months.add((y, m))
        if d is not None:
            di = int(d)
            if 1 <= di <= 31:
                iso_dates.add(f"{y:04d}-{m:02d}-{di:02d}")
    for match in _YEAR_RE.finditer(text or ""):
        years.add(int(match.group(1)))
    return iso_dates, year_months, years


def _parse_iso_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _is_date_grounded(dt: datetime, precision: str, evidence_text: str) -> bool:
    iso_dates, year_months, years = _extract_grounded_years_and_dates(evidence_text)
    if precision in ("exact_timestamp", "exact_date"):
        return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}" in iso_dates
    if precision == "month":
        return (dt.year, dt.month) in year_months
    if precision == "year":
        return dt.year in years
    # Unknown precision: demand exact YYYY-MM-DD grounding
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}" in iso_dates


def _compute_line_range(full_source: str, char_start: int, char_end: int) -> tuple[int, int]:
    line_start = full_source.count("\n", 0, char_start) + 1
    end_pos = max(char_start, char_end - 1)
    line_end = full_source.count("\n", 0, end_pos) + 1
    return line_start, max(line_start, line_end)


def validate_candidate_unit(
    candidate: dict[str, Any],
    *,
    section_text: str,
    full_source_text: str,
    section_char_offset: int = 0,
    heading_path: Sequence[str] = (),
    source_header_text: str = "",
    attributed_author: str | None = None,
) -> ValidatedUnitResult:
    """Validate and normalize an AI-proposed unit against source text and policy invariants."""
    warnings: list[str] = []

    exact_text = str(candidate.get("exact_text") or "").strip()
    if not exact_text:
        return ValidatedUnitResult(False, rejection_reason="EMPTY_EXACT_TEXT")

    # 1. Prompt-injection guard on candidate fields & mutation attempts
    combined_fields = " ".join(
        str(candidate.get(k) or "")
        for k in ("subject", "exact_text", "review_reason", "raw_time_expression", "attributed_speaker")
    )
    if _INJECTION_MUTATION_RE.search(combined_fields) or detect_prompt_injection_patterns(
        str(candidate.get("subject") or "")
    ):
        return ValidatedUnitResult(False, rejection_reason="PROMPT_INJECTION_DETECTED")
    if detect_prompt_injection_patterns(exact_text):
        # Never allow embedded instructions in source text to become personal facts
        if str(candidate.get("subject_scope") or "") == "self_personal":
            return ValidatedUnitResult(False, rejection_reason="INJECTED_PERSONAL_FACT_BLOCKED")
        warnings.append("source_contains_injection_like_text")

    # 2. Verbatim quote-to-span verification
    rel_start = section_text.find(exact_text)
    if rel_start == -1:
        # Reject any paraphrased or fabricated quote outright
        return ValidatedUnitResult(False, rejection_reason="UNGROUNDED_QUOTE_SPAN")
    char_start = section_char_offset + rel_start
    char_end = char_start + len(exact_text)
    if full_source_text[char_start:char_end] != exact_text:
        return ValidatedUnitResult(False, rejection_reason="OFFSET_SLICE_MISMATCH")
    line_start, line_end = _compute_line_range(full_source_text, char_start, char_end)

    # 3. Validate enum types
    unit_type = str(candidate.get("unit_type") or "fact").strip().lower()
    if unit_type not in VALID_UNIT_TYPES:
        unit_type = "fact"
        warnings.append("normalized_unknown_unit_type")

    subject_scope = str(candidate.get("subject_scope") or "unknown").strip().lower()
    if subject_scope not in VALID_SUBJECT_SCOPES:
        subject_scope = "unknown"

    epistemic_status = str(candidate.get("epistemic_status") or "unknown").strip().lower()
    if epistemic_status not in VALID_EPISTEMIC_STATUSES:
        epistemic_status = "unknown"

    speaker = candidate.get("attributed_speaker")
    speaker_clean = str(speaker).strip() if speaker else None
    if not speaker_clean and attributed_author:
        speaker_clean = attributed_author.strip() or None

    # 4. Third-party & quotation attribution invariant
    is_quote_like = unit_type == "quote" or bool(_QUOTATION_RE.search(exact_text))
    if (speaker_clean or attributed_author or is_quote_like) and subject_scope == "self_personal":
        # Check if there is truly no explicit self-assertion override; fail safe to third_party!
        if not _SELF_PRONOUN_RE.search(exact_text) or speaker_clean or attributed_author or unit_type == "quote":
            subject_scope = "third_party"
            warnings.append("downgraded_third_party_or_quote_from_self_personal")
            if unit_type == "quote" and epistemic_status == "unknown":
                epistemic_status = "quoted"

    # 5. Plans / Wishlists must NEVER be promoted to completed!
    heading_joined = " > ".join(heading_path)
    if _PLAN_HEADING_RE.search(heading_joined) and epistemic_status == "completed":
        epistemic_status = "planned"
        warnings.append("downgraded_plan_heading_item_from_completed_to_planned")
    if "~~" in exact_text and exact_text.strip().startswith("~~"):
        epistemic_status = "struck_through"

    # 6. Strict 4-way temporal hallucination guard
    date_precision = str(candidate.get("date_precision") or "none").strip().lower()
    if date_precision not in VALID_DATE_PRECISIONS:
        date_precision = "none"
    raw_time_expr = candidate.get("raw_time_expression")
    raw_time_clean = str(raw_time_expr).strip() if raw_time_expr else None

    temporal_evidence = "\n".join(filter(None, [exact_text, heading_joined, source_header_text]))
    rel_match = _RELATIVE_TIME_RE.search(exact_text)

    temporal_fields: dict[str, datetime | None] = {
        "stated_source_date": None,
        "event_at": None,
        "due_at": None,
        "valid_from": None,
        "valid_to": None,
    }
    for tf in list(temporal_fields.keys()):
        raw_val = candidate.get(tf)
        if raw_val is None or raw_val == "":
            continue
        parsed = _parse_iso_dt(raw_val)
        if parsed is None:
            warnings.append(f"dropped_unparseable_{tf}")
            continue
        if date_precision == "relative_unresolved" or not _is_date_grounded(
            parsed, date_precision, temporal_evidence
        ):
            # Refuse hallucinated or resolved-relative timestamps!
            warnings.append(f"dropped_ungrounded_{tf}")
            if rel_match and not raw_time_clean:
                raw_time_clean = rel_match.group(0)
            continue
        temporal_fields[tf] = parsed

    if all(v is None for v in temporal_fields.values()):
        if rel_match:
            date_precision = "relative_unresolved"
            if not raw_time_clean:
                raw_time_clean = rel_match.group(0)
        elif raw_time_clean and _RELATIVE_TIME_RE.search(raw_time_clean):
            date_precision = "relative_unresolved"
        else:
            date_precision = "none"

    # 7. Personal-fact publication gate
    raw_conf = candidate.get("confidence")
    confidence: float | None
    try:
        confidence = max(0.0, min(1.0, float(raw_conf))) if raw_conf is not None else None
    except (TypeError, ValueError):
        confidence = None

    publication_state: PublicationState = "AUTO_PUBLISHED"
    review_reason: str | None = None
    if subject_scope == "self_personal":
        explicit_self = bool(_SELF_PRONOUN_RE.search(exact_text))
        if (
            not explicit_self
            or confidence is None
            or confidence < PERSONAL_AUTO_PUBLISH_CONFIDENCE
            or candidate.get("inferred") is True
        ):
            publication_state = "NEEDS_REVIEW"
            review_reason = "UNCERTAIN_PERSONAL_FACT"

    normalized_entities = [
        str(e).strip() for e in (candidate.get("related_entities") or []) if str(e).strip()
    ][:20]

    return ValidatedUnitResult(
        accepted=True,
        warnings=warnings,
        unit={
            "extraction_origin": "bounded_ai",
            "unit_type": unit_type,
            "subject": str(candidate.get("subject") or exact_text[:120]).strip(),
            "subject_scope": subject_scope,
            "attributed_speaker": speaker_clean,
            "epistemic_status": epistemic_status,
            **temporal_fields,
            "date_precision": date_precision,
            "raw_time_expression": raw_time_clean,
            "exact_text": exact_text,
            "related_entities": normalized_entities,
            "source_spans": [
                {
                    "char_start": char_start,
                    "char_end": char_end,
                    "line_start": line_start,
                    "line_end": line_end,
                }
            ],
            "confidence": confidence,
            "publication_state": publication_state,
            "review_reason": review_reason,
        },
    )
