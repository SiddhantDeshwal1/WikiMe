"""Unit tests for Phase 4 Stage 4.2 task P04.S2.T1 (deterministic support checks)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction.deterministic_support import (
    DeterministicSupportIssue,
    DeterministicSupportResult,
    check_assertion_deterministically,
    extract_identifiers,
)
from wikime_db.contracts import (
    Assertion,
    AssertionKind,
    AssertionPolarity,
    EvidenceRef,
    ResolvedEvidenceSpan,
)


def _make_span(
    quotation: str,
    *,
    span_id: str = "span-1",
    block_id: str = "blk-1",
    start: int = 0,
    source_revision_id: str = "rev-1",
) -> ResolvedEvidenceSpan:
    return ResolvedEvidenceSpan(
        span_id=span_id,
        source_revision_id=source_revision_id,
        block_id=block_id,
        start=start,
        end=start + len(quotation),
        quotation=quotation,
        heading_path=["Overview"],
    )


def _make_assertion(
    *,
    text: str,
    kind: AssertionKind = AssertionKind.FACT,
    polarity: AssertionPolarity = AssertionPolarity.AFFIRMATIVE,
    spans: list[ResolvedEvidenceSpan] | None = None,
    evidence_refs: list[ResolvedEvidenceSpan | EvidenceRef] | None = None,
    subject: str | None = None,
    relation: str | None = None,
    value: str | None = None,
    conditions: list[str] | None = None,
    quantities_and_units: list[str] | None = None,
    attribution: str | None = None,
    explicit_time: str | None = None,
) -> Assertion:
    refs: list[ResolvedEvidenceSpan | EvidenceRef]
    if evidence_refs is not None:
        refs = evidence_refs
    elif spans:
        refs = list(spans)
    else:
        refs = [EvidenceRef(block_id="blk-1", quotation="placeholder")]

    return Assertion(
        assertion_id="asrt-001",
        text=text,
        kind=kind,
        subject=subject,
        relation=relation,
        value=value,
        polarity=polarity,
        conditions=conditions or [],
        quantities_and_units=quantities_and_units or [],
        attribution=attribution,
        explicit_time=explicit_time,
        evidence_refs=refs,
    )


# ---------------------------------------------------------------------------
# Clean passing cases
# ---------------------------------------------------------------------------


def test_clean_pass_facts_preferences_decisions_identifiers_and_units() -> None:
    source_text = (
        "Invoice INV-1042 for PROJ_99 uses api_v2 and endpoint "
        "https://api.example.com/v2/items?active=true (owner: alice@example.com, "
        "trace c7f1c2e4-8b9a-4f10-9c71-2a5e3f9d8b10, digest sha256:9f86d081884c, "
        "release v2.1.0). Latency is 500 ms with 2.5 GB cache, 99.9% uptime, "
        "$42 monthly budget, 1000 req/s cap, and cutover on 2026-12-10."
    )
    span = _make_span(source_text)
    assertion = _make_assertion(
        text=(
            "Invoice INV-1042 for PROJ_99 uses api_v2 at "
            "https://api.example.com/v2/items?active=true with owner alice@example.com, "
            "trace c7f1c2e4-8b9a-4f10-9c71-2a5e3f9d8b10, sha256:9f86d081884c, and v2.1.0; "
            "latency is 500ms, cache is 2.5 GB, uptime is 99.9%, budget is $42, "
            "cap is 1,000 req/s, and cutover is 2026-12-10."
        ),
        kind=AssertionKind.FACT,
        subject="INV-1042",
        relation="uses_endpoint",
        value="api_v2",
        quantities_and_units=["500 ms", "2.5 GB", "99.9%", "$42", "1,000 req/s"],
        explicit_time="2026-12-10",
        spans=[span],
    )

    result = check_assertion_deterministically(assertion, [span], source_text=source_text)
    assert isinstance(result, DeterministicSupportResult)
    assert result.passed is True
    assert result.issues == []
    assert result.issue_codes == []
    assert "INV-1042" in result.checked_identifiers
    assert "PROJ_99" in result.checked_identifiers
    assert "v2.1.0" in result.checked_identifiers
    assert "500ms" in result.checked_numbers
    assert "2026-12-10" in result.checked_numbers


def test_clean_pass_preference_and_confirmed_decision() -> None:
    pref_quote = "The team prefers dark mode and camelCase naming for helperFunctions."
    pref_span = _make_span(pref_quote)
    pref_assertion = _make_assertion(
        text="The team prefers camelCase naming for helperFunctions.",
        kind=AssertionKind.PREFERENCE,
        spans=[pref_span],
    )
    assert check_assertion_deterministically(
        pref_assertion, [pref_span], source_text=pref_quote
    ).passed is True

    dec_quote = "We considered Redis, and finalized and approved PostgreSQL for S3_QUEUE_MAX."
    dec_span = _make_span(dec_quote)
    dec_assertion = _make_assertion(
        text="The team approved PostgreSQL for S3_QUEUE_MAX.",
        kind=AssertionKind.DECISION,
        spans=[dec_span],
    )
    assert check_assertion_deterministically(
        dec_assertion, [dec_span], source_text=dec_quote
    ).passed is True


def test_clean_pass_attribution_condition_and_unicode_devanagari_hinglish() -> None:
    attr_quote = "According to Alice, p99 latency reached 500 ms."
    attr_span = _make_span(attr_quote)
    attr_with_field = _make_assertion(
        text="p99 latency reached 500 ms.",
        attribution="Alice",
        spans=[attr_span],
    )
    attr_in_text = _make_assertion(
        text="According to Alice, p99 latency reached 500 ms.",
        spans=[attr_span],
    )
    assert check_assertion_deterministically(attr_with_field, [attr_span]).passed is True
    assert check_assertion_deterministically(attr_in_text, [attr_span]).passed is True

    cond_quote = "Auto-deploy runs only if canary checks pass."
    cond_span = _make_span(cond_quote)
    cond_with_field = _make_assertion(
        text="Auto-deploy runs.",
        conditions=["canary checks pass"],
        spans=[cond_span],
    )
    cond_in_text = _make_assertion(
        text="Auto-deploy runs only if canary checks pass.",
        spans=[cond_span],
    )
    assert check_assertion_deterministically(cond_with_field, [cond_span]).passed is True
    assert check_assertion_deterministically(cond_in_text, [cond_span]).passed is True

    hi_quote = "सर्वर v2.1.0 मुंबई क्षेत्र में port 8080 पर चलता है और latency 50 ms है।"
    hi_span = _make_span(hi_quote)
    hi_assertion = _make_assertion(
        text="सर्वर v2.1.0 port 8080 पर चलता है और latency 50 ms है।",
        quantities_and_units=["50 ms"],
        spans=[hi_span],
    )
    assert check_assertion_deterministically(
        hi_assertion, [hi_span], source_text=hi_quote
    ).passed is True

    hinglish_quote = "Service svc_alpha port 9090 par chalta hai aur retry_count 3 hai."
    hinglish_span = _make_span(hinglish_quote)
    hinglish_assertion = _make_assertion(
        text="Service svc_alpha port 9090 par chalta hai with retry_count 3.",
        spans=[hinglish_span],
    )
    assert check_assertion_deterministically(hinglish_assertion, [hinglish_span]).passed is True


def test_clean_pass_negative_polarity_and_preserved_negative_state() -> None:
    quote = "Backup verification did not pass on shard_01."
    span = _make_span(quote)
    neg_assertion = _make_assertion(
        text="Backup verification did not pass on shard_01.",
        polarity=AssertionPolarity.NEGATIVE,
        spans=[span],
    )
    assert check_assertion_deterministically(neg_assertion, [span]).passed is True

    disabled_quote = "Legacy sync is disabled on shard_01."
    disabled_span = _make_span(disabled_quote)
    disabled_assertion = _make_assertion(
        text="Legacy sync is disabled on shard_01.",
        polarity=AssertionPolarity.AFFIRMATIVE,
        spans=[disabled_span],
    )
    assert check_assertion_deterministically(disabled_assertion, [disabled_span]).passed is True


# ---------------------------------------------------------------------------
# Identifier extraction & exact case-sensitive failures
# ---------------------------------------------------------------------------


def test_extract_identifiers_captures_distinctive_tokens_without_plain_compounds() -> None:
    text = (
        "Auto-deploy uses INV-1042, PROJ_99, v2.1.0, snake_case, camelCase, "
        "SCREAMING_SNAKE, 500ms, 2.5 GB, and alice@example.com."
    )
    extracted = extract_identifiers(text)
    assert "INV-1042" in extracted
    assert "PROJ_99" in extracted
    assert "v2.1.0" in extracted
    assert "snake_case" in extracted
    assert "camelCase" in extracted
    assert "SCREAMING_SNAKE" in extracted
    assert "alice@example.com" in extracted
    assert "Auto-deploy" not in extracted
    assert "500ms" not in extracted


@pytest.mark.parametrize(
    ("evidence_quote", "bad_text", "subject", "value"),
    [
        ("Invoice INV-1042 was paid.", "Invoice inv-1042 was paid.", None, None),
        ("Service uses api_v2.", "Service uses api_v3.", None, None),
        ("Service uses api_v2.", "Service uses api_v2.", "api_v2", "api_v3"),
        ("Service uses api_v20.", "Service uses api_v2.", None, None),
        ("Handler uses camelCaseId.", "Handler uses camelcaseId.", None, None),
        ("Release v2.1.0 shipped.", "Release v2.1.1 shipped.", None, None),
    ],
)
def test_failure_on_altered_or_case_folded_identifier(
    evidence_quote: str,
    bad_text: str,
    subject: str | None,
    value: str | None,
) -> None:
    span = _make_span(evidence_quote)
    assertion = _make_assertion(
        text=bad_text,
        subject=subject,
        value=value,
        spans=[span],
    )
    result = check_assertion_deterministically(assertion, [span], source_text=evidence_quote)
    assert result.passed is False
    assert "UNSUPPORTED_IDENTIFIER" in result.issue_codes


# ---------------------------------------------------------------------------
# Number, date, and unit mismatch failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("evidence_quote", "bad_text", "quantities"),
    [
        ("Launched in 2025.", "Launched in 2026.", []),
        ("Availability is 99.5%.", "Availability is 99.9%.", []),
        ("Timeout is 10 s.", "Timeout is 10 ms.", []),
        ("Storage quota is 50 MB.", "Storage quota is 50 GB.", []),
        ("Budget is $42.", "Budget is €42.", []),
        ("Budget is $42.", "Budget is 42.", []),
        ("Latency is 10 ms.", "Latency is 10.", []),
        ("Cutover scheduled for 2026-12-10.", "Cutover scheduled for 2026-12-11.", []),
        ("Latency is 200 ms.", "Latency is low.", ["500 ms"]),
        ("Storage is 50 MB.", "Storage is capped.", ["50 GB"]),
    ],
)
def test_failure_on_mutated_number_date_or_unit(
    evidence_quote: str,
    bad_text: str,
    quantities: list[str],
) -> None:
    span = _make_span(evidence_quote)
    assertion = _make_assertion(
        text=bad_text,
        quantities_and_units=quantities,
        spans=[span],
    )
    result = check_assertion_deterministically(assertion, [span], source_text=evidence_quote)
    assert result.passed is False
    assert "NUMBER_OR_UNIT_MISMATCH" in result.issue_codes


# ---------------------------------------------------------------------------
# Proposal / hypothesis / question coercion guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [AssertionKind.FACT, AssertionKind.DECISION])
@pytest.mark.parametrize(
    "evidence_quote",
    [
        "We might migrate to Qdrant Cloud next quarter.",
        "Proposal: replace cron jobs with workers.",
        "The team is considering dropping legacy support.",
        "Draft plan to move staging to a new cluster.",
        "Hypothesis: batching reduces tail latency.",
        "The proposal was not approved yet.",
    ],
)
def test_failure_when_proposal_or_hypothesis_coerced_to_fact_or_decision(
    kind: AssertionKind,
    evidence_quote: str,
) -> None:
    span = _make_span(evidence_quote)
    assertion = _make_assertion(
        text="The team will migrate or change the system.",
        kind=kind,
        polarity=AssertionPolarity.AFFIRMATIVE,
        spans=[span],
    )
    result = check_assertion_deterministically(assertion, [span])
    assert result.passed is False
    assert "PROPOSAL_COERCED_TO_FACT_OR_DECISION" in result.issue_codes


@pytest.mark.parametrize("kind", [AssertionKind.FACT, AssertionKind.DECISION])
def test_failure_when_question_coerced_to_fact_or_decision(kind: AssertionKind) -> None:
    quote = "Should we rotate keys monthly?"
    span = _make_span(quote)
    assertion = _make_assertion(
        text="Keys are rotated monthly.",
        kind=kind,
        polarity=AssertionPolarity.AFFIRMATIVE,
        spans=[span],
    )
    result = check_assertion_deterministically(assertion, [span])
    assert result.passed is False
    assert "QUESTION_COERCED_TO_FACT" in result.issue_codes


def test_hypothesis_and_question_kinds_do_not_trigger_coercion_failure() -> None:
    prop_span = _make_span("We might migrate to Qdrant Cloud next quarter.")
    hyp_assertion = _make_assertion(
        text="The team might migrate to Qdrant Cloud next quarter.",
        kind=AssertionKind.HYPOTHESIS,
        polarity=AssertionPolarity.UNCERTAIN,
        spans=[prop_span],
    )
    assert check_assertion_deterministically(hyp_assertion, [prop_span]).passed is True

    q_span = _make_span("Should we rotate keys monthly?")
    q_assertion = _make_assertion(
        text="Should keys be rotated monthly?",
        kind=AssertionKind.QUESTION,
        polarity=AssertionPolarity.UNCERTAIN,
        spans=[q_span],
    )
    assert check_assertion_deterministically(q_assertion, [q_span]).passed is True


# ---------------------------------------------------------------------------
# Polarity / attribution / condition guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("evidence_quote", "bad_text", "polarity"),
    [
        ("Backup verification did not pass.", "Backup verification passed.", AssertionPolarity.AFFIRMATIVE),
        ("Key rotation never ran.", "Key rotation ran.", AssertionPolarity.AFFIRMATIVE),
        ("Auto-deploy is disabled.", "Auto-deploy is enabled.", AssertionPolarity.AFFIRMATIVE),
        ("बैकअप जांच पास नहीं हुई।", "बैकअप जांच पास हुई।", AssertionPolarity.AFFIRMATIVE),
        ("Backup pass nahi hua.", "Backup pass hua.", AssertionPolarity.AFFIRMATIVE),
        ("Backup verification passed.", "Backup verification did not pass.", AssertionPolarity.NEGATIVE),
    ],
)
def test_failure_on_polarity_mismatch(
    evidence_quote: str,
    bad_text: str,
    polarity: AssertionPolarity,
) -> None:
    span = _make_span(evidence_quote)
    assertion = _make_assertion(
        text=bad_text,
        polarity=polarity,
        spans=[span],
    )
    result = check_assertion_deterministically(assertion, [span])
    assert result.passed is False
    assert "POLARITY_MISMATCH" in result.issue_codes


@pytest.mark.parametrize(
    ("evidence_quote", "bad_text"),
    [
        ("According to Alice, latency spiked.", "Latency spiked."),
        ("Bob reported that the queue stalled.", "The queue stalled."),
        ("Alice wrote that retries exhausted.", "Retries exhausted."),
    ],
)
def test_failure_when_attribution_dropped(evidence_quote: str, bad_text: str) -> None:
    span = _make_span(evidence_quote)
    assertion = _make_assertion(text=bad_text, spans=[span])
    result = check_assertion_deterministically(assertion, [span])
    assert result.passed is False
    assert "ATTRIBUTION_DROPPED" in result.issue_codes


@pytest.mark.parametrize(
    ("evidence_quote", "bad_text"),
    [
        ("Auto-deploy runs only if canary checks pass.", "Auto-deploy runs."),
        ("Cache refreshes unless lock is held.", "Cache refreshes."),
        ("Access works provided that MFA is enabled.", "Access works."),
        ("Jobs pause except when priority is high.", "Jobs pause."),
        ("Throughput doubles assuming sharding is active.", "Throughput doubles."),
    ],
)
def test_failure_when_condition_dropped(evidence_quote: str, bad_text: str) -> None:
    span = _make_span(evidence_quote)
    assertion = _make_assertion(text=bad_text, spans=[span])
    result = check_assertion_deterministically(assertion, [span])
    assert result.passed is False
    assert "CONDITION_DROPPED" in result.issue_codes


# ---------------------------------------------------------------------------
# Span validity failures
# ---------------------------------------------------------------------------


def test_failure_on_empty_resolved_spans() -> None:
    assertion = _make_assertion(
        text="Postgres stores assertions.",
        evidence_refs=[EvidenceRef(block_id="blk-1", quotation="Postgres stores assertions.")],
    )
    result = check_assertion_deterministically(assertion, [])
    assert result.passed is False
    assert result.issue_codes == ["MISSING_EVIDENCE_SPANS"]
    assert isinstance(result.issues[0], DeterministicSupportIssue)


def test_failure_on_source_text_mismatch() -> None:
    span = _make_span("Postgres stores assertions.", start=0)
    assertion = _make_assertion(text="Postgres stores assertions.", spans=[span])
    result = check_assertion_deterministically(
        assertion,
        [span],
        source_text="Modified source text here.",
    )
    assert result.passed is False
    assert "SPAN_TEXT_MISMATCH" in result.issue_codes


def test_failure_on_mismatched_evidence_ref_span_ids() -> None:
    span_a = _make_span("Postgres stores assertions.", span_id="span-a")
    span_b = _make_span("Postgres stores assertions.", span_id="span-b")
    assertion = _make_assertion(
        text="Postgres stores assertions.",
        evidence_refs=[span_a],
    )
    result = check_assertion_deterministically(assertion, [span_b])
    assert result.passed is False
    assert "EVIDENCE_REF_SPAN_MISMATCH" in result.issue_codes
