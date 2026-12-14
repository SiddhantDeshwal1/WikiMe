"""Deterministic support checks for extracted v2 assertions.

Implements Phase 4 Stage 4.2 task P04.S2.T1:
- Validates resolved evidence spans against ``Assertion.evidence_refs`` and
  optional unmodified ``source_text`` Unicode code-point slices.
- Extracts and enforces exact case-sensitive verbatim support for distinctive
  technical/code identifiers (ticket IDs, semver strings, UUIDs, emails, URLs,
  ``snake_case``, ``camelCase``, ``SCREAMING_SNAKE``, hashed codes, and paths).
- Extracts and verifies typed numeric tokens, ISO dates, currencies,
  percentages, and numeric+unit pairs across ``Assertion.text`` and
  ``Assertion.quantities_and_units`` without silently dropping or mutating units.
- Prevents proposals, hypotheses, and questions from being coerced into
  affirmative ``FACT`` or ``DECISION`` assertions without completed-decision
  confirmation.
- Enforces polarity/negation preservation (English, curated negative-state
  adjectives, Devanagari, and Hinglish) as well as attribution and conditional
  marker preservation.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from pydantic import ConfigDict, Field
from wikime_db.contracts import (
    Assertion,
    AssertionKind,
    AssertionPolarity,
    ResolvedEvidenceSpan,
    StrictContractModel,
)

# ---------------------------------------------------------------------------
# Public contracts
# ---------------------------------------------------------------------------


class DeterministicSupportIssue(StrictContractModel):
    """Typed deterministic validation failure recorded for an assertion."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    message: str
    detail: str | None = None


class DeterministicSupportResult(StrictContractModel):
    """Deterministic support validation outcome for a single Assertion."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assertion_id: str
    passed: bool
    issues: list[DeterministicSupportIssue] = Field(default_factory=list)
    issue_codes: list[str] = Field(default_factory=list)
    checked_identifiers: list[str] = Field(default_factory=list)
    checked_numbers: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Identifier extraction
# ---------------------------------------------------------------------------

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_PREF_HASH_RE = re.compile(r"\b(?:sha256|sha1|sha512|md5):[0-9a-fA-F]{6,}\b|\b0x[0-9a-fA-F]{4,}\b")
_LONG_HEX_RE = re.compile(r"\b(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{12,}\b")
_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.:/])/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_{}.-]+)+")
_VERSION_RE = re.compile(r"\bv\d+(?:\.\d+)*(?:-[A-Za-z0-9._-]+)?\b")
_DOTTED_IDENT_RE = re.compile(
    r"\b(?:"
    r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)+"
    r"|[A-Za-z0-9_-]+\.[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*"
    r"|\d+(?:\.\d+){2,}(?:-[A-Za-z0-9._-]+)?"
    r")\b"
)
_SNAKE_IDENT_RE = re.compile(r"\b[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b")
_HYPHEN_CODE_RE = re.compile(
    r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+\b"
)
_CAMEL_OR_PASCAL_RE = re.compile(
    r"\b(?:[a-z][a-z0-9]*[A-Z][A-Za-z0-9]*|[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*)\b"
)
_ALNUM_CODE_RE = re.compile(r"\b[A-Za-z]+[0-9]+[A-Za-z0-9]*\b")

# Ordered from most specific/longest to smallest so overlapping tokens mask cleanly.
_IDENTIFIER_PATTERNS: tuple[re.Pattern[str], ...] = (
    _URL_RE,
    _EMAIL_RE,
    _UUID_RE,
    _PREF_HASH_RE,
    _LONG_HEX_RE,
    _PATH_RE,
    _VERSION_RE,
    _DOTTED_IDENT_RE,
    _SNAKE_IDENT_RE,
    _HYPHEN_CODE_RE,
    _CAMEL_OR_PASCAL_RE,
    _ALNUM_CODE_RE,
)

_COMMON_ABBREVIATIONS = frozenset({"e.g", "i.e", "etc", "vs", "u.s", "u.k"})


def _is_technical_hyphen_token(token: str) -> bool:
    """Keep technical hyphenated codes while ignoring plain English compounds like 'auto-deploy'."""
    if any(ch.isdigit() for ch in token) or "_" in token:
        return True
    segments = token.split("-")
    for seg in segments:
        if len(seg) >= 2 and seg.isupper():
            return True
        if _CAMEL_OR_PASCAL_RE.fullmatch(seg):
            return True
    return False


def _trim_url_trailing_punctuation(token: str) -> str:
    while token and token[-1] in ".,;:!?)":
        if token[-1] == ")" and token.count("(") >= token.count(")"):
            break
        token = token[:-1]
    return token


def _find_identifier_spans(text: str) -> list[tuple[int, int, str]]:
    """Locate non-overlapping distinctive identifier spans in source order."""
    if not text:
        return []

    occupied = [False] * len(text)
    found: list[tuple[int, int, str]] = []

    for pattern in _IDENTIFIER_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span()
            token = match.group(0)
            if pattern is _URL_RE:
                token = _trim_url_trailing_punctuation(token)
                end = start + len(token)
                if not token:
                    continue
            if any(occupied[start:end]):
                continue
            if pattern is _DOTTED_IDENT_RE and token.lower() in _COMMON_ABBREVIATIONS:
                continue
            if pattern is _HYPHEN_CODE_RE and not _is_technical_hyphen_token(token):
                continue
            for idx in range(start, end):
                occupied[idx] = True
            found.append((start, end, token))

    found.sort(key=lambda item: item[0])
    return found


def extract_identifiers(text: str) -> list[str]:
    """Extract distinctive technical/code identifiers in first-seen order."""
    seen: set[str] = set()
    identifiers: list[str] = []
    for _, _, token in _find_identifier_spans(text):
        if token not in seen:
            seen.add(token)
            identifiers.append(token)
    return identifiers


def _mask_ranges(text: str, ranges: Sequence[tuple[int, int]]) -> str:
    if not ranges:
        return text
    chars = list(text)
    for start, end in ranges:
        for idx in range(start, end):
            chars[idx] = " "
    return "".join(chars)


def _identifier_supported_in_evidence(
    ident: str,
    evidence_text: str,
    evidence_identifiers: set[str],
) -> bool:
    if ident in evidence_identifiers:
        return True
    pattern = re.compile(
        r"(?<![A-Za-z0-9_])"
        + re.escape(ident)
        + r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])"
    )
    return bool(pattern.search(evidence_text))


# ---------------------------------------------------------------------------
# Typed numbers, ISO dates, and units
# ---------------------------------------------------------------------------

_UNIT_ALIASES: dict[str, str] = {
    # Time
    "ns": "ns",
    "nanosecond": "ns",
    "nanoseconds": "ns",
    "us": "us",
    "µs": "us",
    "microsecond": "us",
    "microseconds": "us",
    "ms": "ms",
    "millisecond": "ms",
    "milliseconds": "ms",
    "s": "s",
    "sec": "s",
    "secs": "s",
    "second": "s",
    "seconds": "s",
    "min": "min",
    "mins": "min",
    "minute": "min",
    "minutes": "min",
    "h": "h",
    "hr": "h",
    "hrs": "h",
    "hour": "h",
    "hours": "h",
    "d": "day",
    "day": "day",
    "days": "day",
    "wk": "week",
    "wks": "week",
    "week": "week",
    "weeks": "week",
    "mo": "month",
    "mos": "month",
    "month": "month",
    "months": "month",
    "yr": "year",
    "yrs": "year",
    "year": "year",
    "years": "year",
    # Data sizes & throughput
    "b": "B",
    "byte": "B",
    "bytes": "B",
    "bit": "bit",
    "bits": "bit",
    "kb": "KB",
    "kib": "KiB",
    "mb": "MB",
    "mib": "MiB",
    "gb": "GB",
    "gib": "GiB",
    "tb": "TB",
    "tib": "TiB",
    "pb": "PB",
    "pib": "PiB",
    "bps": "bps",
    "kbps": "kbps",
    "mbps": "mbps",
    "gbps": "gbps",
    # Percentage & multipliers
    "%": "%",
    "percent": "%",
    "pct": "%",
    "x": "x",
    "times": "x",
    # Currency
    "$": "$",
    "€": "€",
    "£": "£",
    "₹": "₹",
    "¥": "¥",
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "gbp": "GBP",
    "pound": "GBP",
    "pounds": "GBP",
    "inr": "INR",
    "rupee": "INR",
    "rupees": "INR",
    "jpy": "JPY",
    "cad": "CAD",
    "aud": "AUD",
    # Frequency / rates / compute
    "hz": "Hz",
    "khz": "kHz",
    "mhz": "MHz",
    "ghz": "GHz",
    "rps": "rps",
    "qps": "qps",
    "rpm": "rpm",
    "req/s": "req/s",
    "ops/s": "ops/s",
    "tok/s": "tok/s",
    "vcpu": "vCPU",
    "vcpus": "vCPU",
    "cpu": "CPU",
    "cpus": "CPU",
    "core": "core",
    "cores": "core",
    # Physical / display
    "mm": "mm",
    "cm": "cm",
    "m": "m",
    "km": "km",
    "mg": "mg",
    "g": "g",
    "kg": "kg",
    "lb": "lb",
    "lbs": "lb",
    "ml": "mL",
    "l": "L",
    "w": "W",
    "kw": "kW",
    "mw": "MW",
    "v": "V",
    "mv": "mV",
    "a": "A",
    "ma": "mA",
    "px": "px",
    "em": "em",
    "rem": "rem",
    "pt": "pt",
    # Scale words
    "thousand": "thousand",
    "million": "million",
    "billion": "billion",
    "trillion": "trillion",
}

_UNIT_PATTERN_PART = "|".join(
    sorted((re.escape(key) for key in _UNIT_ALIASES if key not in {"$", "€", "£", "₹", "¥", "%"}), key=len, reverse=True)
)

_ISO_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(\d{4}-\d{2}-\d{2})(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?(?![A-Za-z0-9_-])"
)
_CURRENCY_SYMBOL_PREFIX_RE = re.compile(
    r"(?<!\w)([$€£₹¥])\s*(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?:\s+(thousand|million|billion|trillion))?(?!\.\d|\w)",
    flags=re.IGNORECASE,
)
_CURRENCY_CODE_PREFIX_RE = re.compile(
    r"\b(USD|EUR|GBP|INR|JPY|CAD|AUD)\s+(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?:\s+(thousand|million|billion|trillion))?(?!\.\d|\w)",
    flags=re.IGNORECASE,
)
_NUMBER_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_.,-])"
    r"(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?:\s*(%|" + _UNIT_PATTERN_PART + r")(?![A-Za-z0-9_]))?"
    r"(?!\.\d|\w)",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class _NumericToken:
    kind: str  # "iso_date" | "number"
    raw: str
    value: str
    unit: str | None = None


def _normalize_decimal(raw_num: str) -> str:
    cleaned = raw_num.replace(",", "")
    try:
        dec = Decimal(cleaned).normalize()
    except InvalidOperation:
        return cleaned
    text = format(dec, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _canonical_unit(unit_raw: str | None) -> str | None:
    if not unit_raw:
        return None
    return _UNIT_ALIASES.get(unit_raw.lower(), unit_raw)


def _extract_numeric_tokens(text: str) -> list[_NumericToken]:
    """Extract ISO dates, currency amounts, percentages, numeric+unit pairs, and numbers."""
    if not text:
        return []

    ident_ranges = [(start, end) for start, end, _ in _find_identifier_spans(text)]
    masked = _mask_ranges(text, ident_ranges)
    occupied = [False] * len(masked)
    extracted: list[tuple[int, _NumericToken]] = []

    def _mark(start: int, end: int) -> bool:
        if any(occupied[start:end]):
            return False
        for idx in range(start, end):
            occupied[idx] = True
        return True

    for match in _ISO_DATE_RE.finditer(masked):
        start, end = match.span()
        if _mark(start, end):
            extracted.append(
                (start, _NumericToken(kind="iso_date", raw=match.group(0), value=match.group(1), unit="iso_date"))
            )

    for match in _CURRENCY_SYMBOL_PREFIX_RE.finditer(masked):
        start, end = match.span()
        if _mark(start, end):
            curr = _canonical_unit(match.group(1))
            scale = _canonical_unit(match.group(3))
            unit = f"{curr}+{scale}" if scale else curr
            extracted.append(
                (
                    start,
                    _NumericToken(
                        kind="number",
                        raw=match.group(0),
                        value=_normalize_decimal(match.group(2)),
                        unit=unit,
                    ),
                )
            )

    for match in _CURRENCY_CODE_PREFIX_RE.finditer(masked):
        start, end = match.span()
        if _mark(start, end):
            curr = _canonical_unit(match.group(1))
            scale = _canonical_unit(match.group(3))
            unit = f"{curr}+{scale}" if scale else curr
            extracted.append(
                (
                    start,
                    _NumericToken(
                        kind="number",
                        raw=match.group(0),
                        value=_normalize_decimal(match.group(2)),
                        unit=unit,
                    ),
                )
            )

    for match in _NUMBER_UNIT_RE.finditer(masked):
        start, end = match.span()
        num_str = match.group(1)
        unit_str = match.group(2)
        # Ensure '-' is a unary minus sign, not a range separator like '10-20'
        if num_str.startswith("-") and start > 0 and masked[start - 1].isdigit():
            num_str = num_str[1:]
            start += 1
        if _mark(start, end):
            extracted.append(
                (
                    start,
                    _NumericToken(
                        kind="number",
                        raw=match.group(0).strip(),
                        value=_normalize_decimal(num_str),
                        unit=_canonical_unit(unit_str),
                    ),
                )
            )

    extracted.sort(key=lambda item: item[0])
    return [tok for _, tok in extracted]


def _numeric_token_supported(token: _NumericToken, evidence_tokens: Sequence[_NumericToken]) -> bool:
    if token.kind == "iso_date":
        return any(ev.kind == "iso_date" and ev.value == token.value for ev in evidence_tokens)

    for ev in evidence_tokens:
        if ev.kind != "number" or ev.value != token.value:
            continue
        if token.unit is None and ev.unit is None:
            return True
        if token.unit is not None and ev.unit == token.unit:
            return True
    return False


# ---------------------------------------------------------------------------
# Speculative / proposal / question coercion guard
# ---------------------------------------------------------------------------

_SPECULATIVE_PROPOSAL_RE = re.compile(
    r"\b(?:"
    r"maybe|might|could|perhaps|possibly|potentially"
    r"|consider|considering|propose|proposed|proposes|proposing|proposal|proposals"
    r"|plans?\s+to|planning\s+to"
    r"|draft|drafting|hypothesis|hypothesize|hypothesized|tentative|tentatively"
    r")\b",
    flags=re.IGNORECASE,
)

_COMPLETED_DECISION_RE = re.compile(
    r"\b(?:"
    r"decided|agreed|approved|confirmed|finalized|ratified|adopted|selected"
    r"|chose|chosen|signed\s+off|resolved\s+to|accepted|completed|shipped|merged|implemented"
    r")\b",
    flags=re.IGNORECASE,
)

_NEGATED_DECISION_RE = re.compile(
    r"\b(?:not|never|no\s+longer|not\s+yet|un|pending|rejected|failed\s+to)\s+"
    r"(?:decided|agreed|approved|confirmed|finalized|ratified|adopted|selected|accepted)\b",
    flags=re.IGNORECASE,
)


def _has_unnegated_decision_confirmation(evidence_text: str) -> bool:
    for match in _COMPLETED_DECISION_RE.finditer(evidence_text):
        prefix = evidence_text[max(0, match.start() - 24) : match.start() + len(match.group(0))]
        if _NEGATED_DECISION_RE.search(prefix):
            continue
        return True
    return False


def _has_non_url_question_mark(evidence_text: str) -> bool:
    masked = _URL_RE.sub(" ", evidence_text)
    return "?" in masked


# ---------------------------------------------------------------------------
# Polarity / negation guard
# ---------------------------------------------------------------------------

_NOT_ONLY_RE = re.compile(r"\bnot\s+only\b", flags=re.IGNORECASE)

_ENGLISH_NEGATION_RE = re.compile(
    r"\b(?:"
    r"not|never|no\s+longer|no\s+more|neither|nor|none|nothing|nowhere|nobody"
    r"|didn['’]t|doesn['’]t|don['’]t|wasn['’]t|weren['’]t|isn['’]t|aren['’]t"
    r"|hasn['’]t|haven['’]t|hadn['’]t|won['’]t|wouldn['’]t|couldn['’]t|shouldn['’]t|mustn['’]t"
    r"|cannot|can['’]t|without|excluded|excludes|disabled|disables"
    r"|failed\s+to|fails\s+to|fail\s+to|rejected|rejects|refused|denied"
    r"|unavailable|unsupported|unverified|unauthorized|unauthenticated|unable"
    r"|inactive|invalid|incomplete|impossible|unconfirmed|untested"
    r"|disallowed|prohibited|forbidden"
    r")\b"
    r"|\bno\s+(?!longer\b|more\b)[A-Za-z]+",
    flags=re.IGNORECASE,
)

_HINGLISH_NEGATION_RE = re.compile(r"\b(?:nahi|nahin|mat)\b", flags=re.IGNORECASE)
_DEVANAGARI_NEGATION_RE = re.compile(r"(?:(?<=^)|(?<=[\s(\"'“‘]))(?:नहीं|मत)(?=$|[\s.,!?;:।\"'”’)])")


def _extract_negation_markers(text: str) -> list[str]:
    cleaned = _NOT_ONLY_RE.sub(" ", text)
    markers: list[str] = []
    for pattern in (_ENGLISH_NEGATION_RE, _HINGLISH_NEGATION_RE, _DEVANAGARI_NEGATION_RE):
        for match in pattern.finditer(cleaned):
            markers.append(match.group(0).strip().lower())
    return markers


# ---------------------------------------------------------------------------
# Attribution & condition preservation guards
# ---------------------------------------------------------------------------

_ATTRIBUTION_ACCORDING_RE = re.compile(
    r"\baccording\s+to\s+([^\n,.;:]+)", flags=re.IGNORECASE
)
_ATTRIBUTION_SPEAKER_VERB_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9_.-]+(?:\s+[A-Z][A-Za-z0-9_.-]+){0,2})\s+"
    r"(said|reported|claimed|believes|believed|wrote|noted|stated|argued|warned)\b"
)
_ATTRIBUTION_REPORTED_BY_RE = re.compile(
    r"\b(?:reported|claimed|stated|noted|authored|written)\s+by\s+([^\n,.;:]+)",
    flags=re.IGNORECASE,
)
_ATTRIBUTION_THAT_RE = re.compile(
    r"\b(?:said|reported|claimed|believes|believed|wrote|noted|stated)\s+that\b",
    flags=re.IGNORECASE,
)
_ATTRIBUTION_ANY_MARKER_RE = re.compile(
    r"\b(?:according\s+to|said|reported|claimed|believes|believed|wrote|noted|stated|argued|warned)\b",
    flags=re.IGNORECASE,
)

_CONDITIONAL_MARKER_RE = re.compile(
    r"\b(?:if\s+and\s+only\s+if|only\s+if|unless|provided\s+that|except\s+when|except\s+if|assuming|as\s+long\s+as|so\s+long\s+as|on\s+condition\s+that)\b",
    flags=re.IGNORECASE,
)


def _extract_attribution_cues(text: str) -> tuple[list[str], list[str]]:
    """Return (markers, speakers) detected in evidence."""
    markers: list[str] = []
    speakers: list[str] = []

    for match in _ATTRIBUTION_ACCORDING_RE.finditer(text):
        markers.append("according to")
        speaker = match.group(1).strip()
        if speaker:
            speakers.append(speaker)

    for match in _ATTRIBUTION_SPEAKER_VERB_RE.finditer(text):
        speakers.append(match.group(1).strip())
        markers.append(match.group(2).lower())

    for match in _ATTRIBUTION_REPORTED_BY_RE.finditer(text):
        markers.append(match.group(0).split()[0].lower())
        speaker = match.group(1).strip()
        if speaker:
            speakers.append(speaker)

    for match in _ATTRIBUTION_THAT_RE.finditer(text):
        markers.append(match.group(0).lower())

    return markers, speakers


# ---------------------------------------------------------------------------
# Public validation entry point
# ---------------------------------------------------------------------------


def check_assertion_deterministically(
    assertion: Assertion,
    resolved_spans: Sequence[ResolvedEvidenceSpan],
    *,
    source_text: str | None = None,
) -> DeterministicSupportResult:
    """Run deterministic grounding checks on an Assertion against resolved evidence spans."""
    issues: list[DeterministicSupportIssue] = []

    def _add_issue(code: str, message: str, detail: str | None = None) -> None:
        issues.append(DeterministicSupportIssue(code=code, message=message, detail=detail))

    # Extract checked identifiers and numbers up front for auditability.
    ident_texts = [assertion.text]
    if assertion.subject:
        ident_texts.append(assertion.subject)
    if assertion.value:
        ident_texts.append(assertion.value)
    checked_identifiers = extract_identifiers("\n".join(ident_texts))

    num_tokens_from_text = _extract_numeric_tokens(assertion.text)
    num_tokens_from_qau: list[tuple[str, list[_NumericToken]]] = [
        (item, _extract_numeric_tokens(item)) for item in assertion.quantities_and_units
    ]
    all_checked_num_tokens = list(num_tokens_from_text)
    for _, tokens in num_tokens_from_qau:
        all_checked_num_tokens.extend(tokens)

    checked_numbers: list[str] = []
    seen_num_raw: set[str] = set()
    for tok in all_checked_num_tokens:
        if tok.raw not in seen_num_raw:
            seen_num_raw.add(tok.raw)
            checked_numbers.append(tok.raw)

    # 1. Span validity
    if not resolved_spans:
        _add_issue(
            "MISSING_EVIDENCE_SPANS",
            "Assertion has no resolved evidence spans.",
        )
        return DeterministicSupportResult(
            assertion_id=assertion.assertion_id,
            passed=False,
            issues=issues,
            issue_codes=list(dict.fromkeys(issue.code for issue in issues)),
            checked_identifiers=checked_identifiers,
            checked_numbers=checked_numbers,
        )

    span_by_id = {span.span_id: span for span in resolved_spans}
    ref_resolved_spans = [
        ref for ref in assertion.evidence_refs if isinstance(ref, ResolvedEvidenceSpan)
    ]
    if ref_resolved_spans:
        ref_ids = {ref.span_id for ref in ref_resolved_spans}
        provided_ids = set(span_by_id.keys())
        if ref_ids != provided_ids:
            _add_issue(
                "EVIDENCE_REF_SPAN_MISMATCH",
                "Assertion evidence_refs span IDs do not match resolved_spans.",
                detail=f"assertion_span_ids={sorted(ref_ids)}, provided_span_ids={sorted(provided_ids)}",
            )
        else:
            for ref in ref_resolved_spans:
                target = span_by_id.get(ref.span_id)
                if target is not None and (
                    target.block_id != ref.block_id
                    or target.start != ref.start
                    or target.end != ref.end
                    or target.quotation != ref.quotation
                    or target.source_revision_id != ref.source_revision_id
                ):
                    _add_issue(
                        "EVIDENCE_REF_SPAN_MISMATCH",
                        "Assertion evidence_refs span metadata differs from resolved_spans.",
                        detail=f"span_id={ref.span_id}",
                    )
                    break

    if source_text is not None:
        source_len = len(source_text)
        for span in resolved_spans:
            if (
                span.start < 0
                or span.end > source_len
                or source_text[span.start : span.end] != span.quotation
            ):
                _add_issue(
                    "SPAN_TEXT_MISMATCH",
                    "Resolved evidence span does not match source_text slice.",
                    detail=f"span_id={span.span_id}, range=[{span.start}, {span.end})",
                )
                break

    combined_evidence = "\n".join(span.quotation for span in resolved_spans)
    evidence_lower = combined_evidence.lower()

    # 2. Exact case-sensitive identifier check
    evidence_identifiers = set(extract_identifiers(combined_evidence))
    unsupported_idents = [
        ident
        for ident in checked_identifiers
        if not _identifier_supported_in_evidence(ident, combined_evidence, evidence_identifiers)
    ]
    if unsupported_idents:
        _add_issue(
            "UNSUPPORTED_IDENTIFIER",
            "Asserted identifier(s) do not appear verbatim in cited evidence.",
            detail=", ".join(unsupported_idents),
        )

    # 3. Typed numbers, ISO dates, and units check
    evidence_num_tokens = _extract_numeric_tokens(combined_evidence)
    number_mismatches: list[str] = []

    for tok in num_tokens_from_text:
        if not _numeric_token_supported(tok, evidence_num_tokens):
            number_mismatches.append(tok.raw)

    for raw_item, item_tokens in num_tokens_from_qau:
        if item_tokens:
            for tok in item_tokens:
                if not _numeric_token_supported(tok, evidence_num_tokens):
                    number_mismatches.append(raw_item)
                    break
            else:
                # If the quantity string carries a descriptive unit word not in _UNIT_ALIASES,
                # verify that non-numeric words also appear in the cited evidence.
                if all(tok.unit is None for tok in item_tokens):
                    alpha_words = [
                        word.lower()
                        for word in re.findall(r"[A-Za-z]{2,}", raw_item)
                    ]
                    if any(
                        not re.search(rf"\b{re.escape(word)}\b", evidence_lower)
                        for word in alpha_words
                    ):
                        number_mismatches.append(raw_item)
        else:
            if raw_item.strip().lower() not in evidence_lower:
                number_mismatches.append(raw_item)

    if number_mismatches:
        dedup_mismatches = list(dict.fromkeys(number_mismatches))
        _add_issue(
            "NUMBER_OR_UNIT_MISMATCH",
            "Asserted number, date, or unit does not match cited evidence.",
            detail=", ".join(dedup_mismatches),
        )

    # 4. Proposal / hypothesis / question -> FACT / DECISION coercion guard
    if (
        assertion.kind in (AssertionKind.FACT, AssertionKind.DECISION)
        and assertion.polarity == AssertionPolarity.AFFIRMATIVE
        and not _has_unnegated_decision_confirmation(combined_evidence)
    ):
        has_question = _has_non_url_question_mark(combined_evidence)
        has_proposal = bool(_SPECULATIVE_PROPOSAL_RE.search(combined_evidence))
        if has_question:
            _add_issue(
                "QUESTION_COERCED_TO_FACT",
                "Question in cited evidence cannot be coerced into an affirmative FACT or DECISION.",
            )
        elif has_proposal:
            _add_issue(
                "PROPOSAL_COERCED_TO_FACT_OR_DECISION",
                "Speculative or proposed statement in cited evidence cannot be coerced into an affirmative FACT or DECISION.",
            )

    # 5. Polarity / negation preservation guard
    evidence_negations = _extract_negation_markers(combined_evidence)
    assertion_negations = _extract_negation_markers(assertion.text)

    if evidence_negations:
        if (
            assertion.polarity == AssertionPolarity.AFFIRMATIVE
            and not assertion_negations
        ):
            _add_issue(
                "POLARITY_MISMATCH",
                "Cited evidence contains explicit negation omitted by affirmative assertion.",
                detail=", ".join(dict.fromkeys(evidence_negations)),
            )
    else:
        if assertion.polarity == AssertionPolarity.NEGATIVE:
            _add_issue(
                "POLARITY_MISMATCH",
                "Assertion has NEGATIVE polarity while cited evidence contains no negation marker.",
            )

    # 6. Attribution preservation guard
    attr_markers, attr_speakers = _extract_attribution_cues(combined_evidence)
    if (attr_markers or attr_speakers) and not (
        assertion.attribution and assertion.attribution.strip()
    ):
        assertion_lower = assertion.text.lower()
        has_marker_in_text = bool(_ATTRIBUTION_ANY_MARKER_RE.search(assertion.text))
        has_speaker_in_text = any(
            re.search(rf"\b{re.escape(speaker.lower())}\b", assertion_lower)
            for speaker in attr_speakers
        )
        if not has_marker_in_text and not has_speaker_in_text:
            _add_issue(
                "ATTRIBUTION_DROPPED",
                "Cited evidence includes explicit attribution omitted from assertion.attribution and assertion.text.",
                detail=", ".join(dict.fromkeys(attr_speakers or attr_markers)),
            )

    # 7. Condition preservation guard
    cond_matches = [m.group(0).lower() for m in _CONDITIONAL_MARKER_RE.finditer(combined_evidence)]
    if cond_matches and not assertion.conditions and not _CONDITIONAL_MARKER_RE.search(assertion.text):
        _add_issue(
            "CONDITION_DROPPED",
            "Cited evidence includes explicit conditional qualification omitted from assertion.conditions and assertion.text.",
            detail=", ".join(dict.fromkeys(cond_matches)),
        )

    issue_codes = list(dict.fromkeys(issue.code for issue in issues))
    return DeterministicSupportResult(
        assertion_id=assertion.assertion_id,
        passed=not issues,
        issues=issues,
        issue_codes=issue_codes,
        checked_identifiers=checked_identifiers,
        checked_numbers=checked_numbers,
    )
