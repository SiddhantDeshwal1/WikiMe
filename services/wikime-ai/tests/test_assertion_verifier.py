"""Unit tests for Phase 4 Stage 4.2 task P04.S2.T2 (hybrid assertion verifier)."""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction.assertion_verifier import (
    AssertionVerificationBatchResult,
    V2AssertionVerifier,
    VerifiedAssertionOutcome,
)
from app.extraction.deterministic_support import check_assertion_deterministically
from app.extraction.v2_span_resolver import ResolvedAssertionCandidate
from wikime_db.contracts import (
    Assertion,
    AssertionKind,
    AssertionPolarity,
    AssertionVerification,
    ResolvedEvidenceSpan,
    VerificationVerdict,
)


class _RecordingChatModel:
    """Fake ChatModel recording structured calls and returning scripted responses."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[Any],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> Any:
        call = {
            "messages": list(messages),
            "response_model": response_model,
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "json_schema_name": json_schema_name,
        }
        self.calls.append(call)
        return self._handler(call, len(self.calls))

    def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> AsyncIterator[str]:
        raise NotImplementedError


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
    assertion_id: str = "asrt-001",
    text: str,
    spans: list[ResolvedEvidenceSpan],
    kind: AssertionKind = AssertionKind.FACT,
    polarity: AssertionPolarity = AssertionPolarity.AFFIRMATIVE,
    quantities_and_units: list[str] | None = None,
) -> Assertion:
    return Assertion(
        assertion_id=assertion_id,
        text=text,
        kind=kind,
        polarity=polarity,
        quantities_and_units=quantities_and_units or [],
        evidence_refs=list(spans),
    )


def _decode_envelope(messages: Sequence[dict[str, Any]]) -> dict[str, Any]:
    user_content = messages[1]["content"]
    assert user_content.startswith("<untrusted_source_data>\n")
    assert user_content.endswith("\n</untrusted_source_data>")
    inner = user_content.removeprefix("<untrusted_source_data>\n").removesuffix(
        "\n</untrusted_source_data>"
    )
    return json.loads(inner)


@pytest.mark.asyncio
async def test_deterministic_only_mode_supported_and_unsupported() -> None:
    source_text = "Service SVC-101 runs with 250 ms timeout."
    span = _make_span(source_text, span_id="span-det-1")

    passing = _make_assertion(
        assertion_id="asrt-pass",
        text="Service SVC-101 runs with 250 ms timeout.",
        spans=[span],
    )
    failing = _make_assertion(
        assertion_id="asrt-fail",
        text="Service SVC-101 runs with 500 ms timeout.",
        spans=[span],
    )

    verifier = V2AssertionVerifier(chat_model=None)

    pass_outcome = await verifier.verify_assertion(
        passing, [span], source_revision_id="rev-1", source_text=source_text
    )
    assert pass_outcome.final_verdict == VerificationVerdict.SUPPORTED
    assert pass_outcome.is_retrieval_aid is True
    assert pass_outcome.review_warning is False
    assert pass_outcome.supporting_evidence_ids == ["span-det-1"]
    assert pass_outcome.semantic_verification is None
    assert pass_outcome.issue_codes == []

    fail_outcome = await verifier.verify_assertion(
        failing, [span], source_revision_id="rev-1", source_text=source_text
    )
    assert fail_outcome.final_verdict == VerificationVerdict.NOT_SUPPORTED
    assert fail_outcome.is_retrieval_aid is False
    assert fail_outcome.review_warning is True
    assert fail_outcome.supporting_evidence_ids == []
    assert "NUMBER_OR_UNIT_MISMATCH" in fail_outcome.issue_codes


@pytest.mark.asyncio
async def test_deterministic_failure_vetoes_optimistic_supported_verdict() -> None:
    source_text = "Deployment uses v2.1.0 with 250 ms timeout."
    span = _make_span(source_text, span_id="span-1")
    assertion = _make_assertion(
        assertion_id="asrt-opt",
        text="Deployment uses v2.1.0 with 500 ms timeout.",
        spans=[span],
    )

    def _handler(_call: dict[str, Any], _idx: int) -> AssertionVerification:
        return AssertionVerification(
            assertion_id="asrt-opt",
            verdict=VerificationVerdict.SUPPORTED,
            supporting_evidence_ids=["span-1"],
            issue_codes=[],
            corrected_text=None,
        )

    model = _RecordingChatModel(_handler)
    verifier = V2AssertionVerifier(chat_model=model, model="verify-v1", max_tokens=512)

    outcome = await verifier.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )

    assert len(model.calls) == 1
    assert model.calls[0]["model"] == "verify-v1"
    assert model.calls[0]["temperature"] == 0.0
    assert model.calls[0]["max_tokens"] == 512
    assert model.calls[0]["json_schema_name"] == "assertion_verification"

    assert outcome.deterministic_result.passed is False
    assert outcome.final_verdict == VerificationVerdict.NOT_SUPPORTED
    assert outcome.is_retrieval_aid is False
    assert outcome.review_warning is True
    assert outcome.supporting_evidence_ids == []
    assert "NUMBER_OR_UNIT_MISMATCH" in outcome.issue_codes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "evidence_ids", "expected_aid", "expected_warning"),
    [
        (VerificationVerdict.SUPPORTED, ["span-1"], True, False),
        (VerificationVerdict.PARTIALLY_SUPPORTED, ["span-1"], False, True),
        (VerificationVerdict.CONTRADICTED, ["span-1"], False, True),
        (VerificationVerdict.NOT_SUPPORTED, [], False, True),
    ],
)
async def test_verdict_sets_retrieval_aid_and_review_warning_strictly(
    verdict: VerificationVerdict,
    evidence_ids: list[str],
    expected_aid: bool,
    expected_warning: bool,
) -> None:
    source_text = "Cache TTL is 60 s for read replicas."
    span = _make_span(source_text, span_id="span-1")
    assertion = _make_assertion(
        assertion_id="asrt-v",
        text="Cache TTL is 60 s for read replicas.",
        spans=[span],
    )

    model = _RecordingChatModel(
        lambda _call, _idx: AssertionVerification(
            assertion_id="asrt-v",
            verdict=verdict,
            supporting_evidence_ids=evidence_ids,
            issue_codes=[] if verdict == VerificationVerdict.SUPPORTED else ["QUALIFIER_ISSUE"],
        )
    )
    verifier = V2AssertionVerifier(chat_model=model)

    outcome = await verifier.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )

    assert outcome.final_verdict == verdict
    assert outcome.is_retrieval_aid is expected_aid
    assert outcome.review_warning is expected_warning
    assert outcome.supporting_evidence_ids == evidence_ids


def test_verified_assertion_outcome_enforces_invariants() -> None:
    source_text = "Cache TTL is 60 s."
    span = _make_span(source_text)
    assertion = _make_assertion(text=source_text, spans=[span])
    det = check_assertion_deterministically(assertion, [span], source_text=source_text)

    with pytest.raises(ValueError, match="is_retrieval_aid"):
        VerifiedAssertionOutcome(
            assertion=assertion,
            original_text=assertion.text,
            final_verdict=VerificationVerdict.PARTIALLY_SUPPORTED,
            deterministic_result=det,
            is_retrieval_aid=True,
            review_warning=True,
        )

    with pytest.raises(ValueError, match="review_warning"):
        VerifiedAssertionOutcome(
            assertion=assertion,
            original_text=assertion.text,
            final_verdict=VerificationVerdict.SUPPORTED,
            deterministic_result=det,
            is_retrieval_aid=True,
            review_warning=True,
        )


@pytest.mark.asyncio
async def test_correction_accepted_when_det_and_reverification_pass() -> None:
    source_text = "Service api_v2 has 250 ms latency SLA."
    span = _make_span(source_text, span_id="span-corr-1")
    assertion = _make_assertion(
        assertion_id="asrt-corr",
        text="Service api_v2 has 500 ms latency SLA.",
        spans=[span],
    )
    fixed_text = "Service api_v2 has 250 ms latency SLA."

    def _handler(call: dict[str, Any], call_idx: int) -> AssertionVerification:
        env = _decode_envelope(call["messages"])
        candidate_text = env["candidates"][0]["text"]
        if call_idx == 1:
            assert candidate_text == assertion.text
            return AssertionVerification(
                assertion_id="asrt-corr",
                verdict=VerificationVerdict.CONTRADICTED,
                supporting_evidence_ids=["span-corr-1"],
                issue_codes=["NUMBER_MISMATCH"],
                corrected_text=fixed_text,
            )
        assert call_idx == 2
        assert candidate_text == fixed_text
        return AssertionVerification(
            assertion_id="asrt-corr",
            verdict=VerificationVerdict.SUPPORTED,
            supporting_evidence_ids=["span-corr-1"],
            issue_codes=[],
            corrected_text=None,
        )

    model = _RecordingChatModel(_handler)
    verifier = V2AssertionVerifier(chat_model=model)

    outcome = await verifier.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )

    assert len(model.calls) == 2
    assert outcome.original_text == "Service api_v2 has 500 ms latency SLA."
    assert outcome.assertion.text == fixed_text
    assert outcome.final_verdict == VerificationVerdict.SUPPORTED
    assert outcome.deterministic_result.passed is True
    assert outcome.correction_attempted is True
    assert outcome.correction_verified is True
    assert outcome.accepted_corrected_text == fixed_text
    assert outcome.rejected_correction_text is None
    assert outcome.is_retrieval_aid is True
    assert outcome.review_warning is False
    assert outcome.supporting_evidence_ids == ["span-corr-1"]
    assert outcome.issue_codes == []


@pytest.mark.asyncio
async def test_correction_rejected_when_it_fails_deterministic_check() -> None:
    source_text = "Service api_v2 has 250 ms latency SLA."
    span = _make_span(source_text, span_id="span-1")
    assertion = _make_assertion(
        assertion_id="asrt-bad-corr",
        text="Service api_v2 has 500 ms latency SLA.",
        spans=[span],
    )
    bad_correction = "Service api_v3 has 250 ms latency SLA."

    model = _RecordingChatModel(
        lambda _call, _idx: AssertionVerification(
            assertion_id="asrt-bad-corr",
            verdict=VerificationVerdict.CONTRADICTED,
            supporting_evidence_ids=["span-1"],
            issue_codes=["NUMBER_MISMATCH"],
            corrected_text=bad_correction,
        )
    )
    verifier = V2AssertionVerifier(chat_model=model)

    outcome = await verifier.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )

    # Deterministic check rejects bad_correction before spending a second model call.
    assert len(model.calls) == 1
    assert outcome.assertion.text == assertion.text
    assert outcome.original_text == assertion.text
    assert outcome.correction_attempted is True
    assert outcome.correction_verified is False
    assert outcome.accepted_corrected_text is None
    assert outcome.rejected_correction_text == bad_correction
    assert outcome.final_verdict == VerificationVerdict.CONTRADICTED
    assert outcome.is_retrieval_aid is False
    assert outcome.review_warning is True
    assert "UNSUPPORTED_IDENTIFIER" in outcome.issue_codes
    assert "CORRECTION_REJECTED" in outcome.issue_codes


@pytest.mark.asyncio
async def test_correction_rejected_when_semantic_reverification_does_not_support() -> None:
    source_text = "Service api_v2 may target 250 ms latency SLA."
    span = _make_span(source_text, span_id="span-1")
    assertion = _make_assertion(
        assertion_id="asrt-sem-reject",
        text="Service api_v2 has 500 ms latency SLA.",
        spans=[span],
    )
    candidate_correction = "Service api_v2 targets 250 ms latency SLA."

    def _handler(_call: dict[str, Any], call_idx: int) -> AssertionVerification:
        if call_idx == 1:
            return AssertionVerification(
                assertion_id="asrt-sem-reject",
                verdict=VerificationVerdict.PARTIALLY_SUPPORTED,
                supporting_evidence_ids=["span-1"],
                issue_codes=["CERTAINTY_OVERSTATED"],
                corrected_text=candidate_correction,
            )
        return AssertionVerification(
            assertion_id="asrt-sem-reject",
            verdict=VerificationVerdict.PARTIALLY_SUPPORTED,
            supporting_evidence_ids=["span-1"],
            issue_codes=["STILL_UNCERTAIN"],
            corrected_text="Should not trigger a third call.",
        )

    model = _RecordingChatModel(_handler)
    verifier = V2AssertionVerifier(chat_model=model)

    outcome = await verifier.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )

    # Bounded to exactly one re-verification call.
    assert len(model.calls) == 2
    assert outcome.assertion.text == assertion.text
    assert outcome.correction_attempted is True
    assert outcome.correction_verified is False
    assert outcome.accepted_corrected_text is None
    assert outcome.rejected_correction_text == candidate_correction
    assert outcome.final_verdict == VerificationVerdict.PARTIALLY_SUPPORTED
    assert outcome.is_retrieval_aid is False
    assert outcome.review_warning is True
    assert "CORRECTION_REJECTED" in outcome.issue_codes
    assert "STILL_UNCERTAIN" in outcome.issue_codes


@pytest.mark.asyncio
async def test_invented_supporting_evidence_id_and_assertion_id_mismatch_rejected() -> None:
    source_text = "Service api_v2 is active."
    span = _make_span(source_text, span_id="span-real")
    assertion = _make_assertion(
        assertion_id="asrt-id-check",
        text="Service api_v2 is active.",
        spans=[span],
    )

    bad_span_model = _RecordingChatModel(
        lambda _call, _idx: AssertionVerification(
            assertion_id="asrt-id-check",
            verdict=VerificationVerdict.SUPPORTED,
            supporting_evidence_ids=["span-real", "span-invented"],
            corrected_text="Service api_v2 is active.",
        )
    )
    verifier_bad_span = V2AssertionVerifier(chat_model=bad_span_model)
    outcome_bad_span = await verifier_bad_span.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )
    assert outcome_bad_span.final_verdict == VerificationVerdict.NOT_SUPPORTED
    assert outcome_bad_span.is_retrieval_aid is False
    assert outcome_bad_span.review_warning is True
    assert outcome_bad_span.supporting_evidence_ids == []
    assert "INVALID_SUPPORTING_EVIDENCE_ID" in outcome_bad_span.issue_codes

    wrong_asrt_model = _RecordingChatModel(
        lambda _call, _idx: AssertionVerification(
            assertion_id="asrt-wrong-id",
            verdict=VerificationVerdict.SUPPORTED,
            supporting_evidence_ids=["span-real"],
        )
    )
    verifier_wrong_asrt = V2AssertionVerifier(chat_model=wrong_asrt_model)
    outcome_wrong_asrt = await verifier_wrong_asrt.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )
    assert outcome_wrong_asrt.final_verdict == VerificationVerdict.NOT_SUPPORTED
    assert outcome_wrong_asrt.is_retrieval_aid is False
    assert outcome_wrong_asrt.review_warning is True
    assert outcome_wrong_asrt.supporting_evidence_ids == []
    assert "ASSERTION_ID_MISMATCH" in outcome_wrong_asrt.issue_codes


@pytest.mark.asyncio
async def test_model_error_or_malformed_response_downgrades_safely() -> None:
    source_text = "Service api_v2 is active."
    span = _make_span(source_text, span_id="span-1")
    assertion = _make_assertion(
        assertion_id="asrt-err",
        text="Service api_v2 is active.",
        spans=[span],
    )

    def _raise_error(_call: dict[str, Any], _idx: int) -> Any:
        raise RuntimeError("upstream timeout")

    verifier_err = V2AssertionVerifier(chat_model=_RecordingChatModel(_raise_error))
    outcome_err = await verifier_err.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )
    assert outcome_err.final_verdict == VerificationVerdict.NOT_SUPPORTED
    assert outcome_err.is_retrieval_aid is False
    assert outcome_err.review_warning is True
    assert outcome_err.supporting_evidence_ids == []
    assert outcome_err.issue_codes == ["VERIFIER_MODEL_ERROR"]

    def _malformed(_call: dict[str, Any], _idx: int) -> Any:
        return {"unexpected": "payload"}

    verifier_malformed = V2AssertionVerifier(chat_model=_RecordingChatModel(_malformed))
    outcome_malformed = await verifier_malformed.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )
    assert outcome_malformed.final_verdict == VerificationVerdict.NOT_SUPPORTED
    assert outcome_malformed.is_retrieval_aid is False
    assert outcome_malformed.review_warning is True
    assert outcome_malformed.issue_codes == ["VERIFIER_MODEL_ERROR"]


@pytest.mark.asyncio
async def test_correction_reverification_model_error_rejects_cleanly() -> None:
    source_text = "Service api_v2 has 250 ms latency SLA."
    span = _make_span(source_text, span_id="span-1")
    assertion = _make_assertion(
        assertion_id="asrt-reverify-err",
        text="Service api_v2 has 500 ms latency SLA.",
        spans=[span],
    )
    suggested_fix = "Service api_v2 has 250 ms latency SLA."

    def _handler(_call: dict[str, Any], call_idx: int) -> AssertionVerification:
        if call_idx == 1:
            return AssertionVerification(
                assertion_id="asrt-reverify-err",
                verdict=VerificationVerdict.CONTRADICTED,
                supporting_evidence_ids=["span-1"],
                issue_codes=["NUMBER_MISMATCH"],
                corrected_text=suggested_fix,
            )
        raise RuntimeError("re-verification timeout")

    verifier = V2AssertionVerifier(chat_model=_RecordingChatModel(_handler))
    outcome = await verifier.verify_assertion(
        assertion, [span], source_revision_id="rev-1", source_text=source_text
    )

    assert outcome.assertion.text == assertion.text
    assert outcome.correction_attempted is True
    assert outcome.correction_verified is False
    assert outcome.rejected_correction_text == suggested_fix
    assert outcome.final_verdict == VerificationVerdict.CONTRADICTED
    assert outcome.is_retrieval_aid is False
    assert outcome.review_warning is True
    assert "VERIFIER_MODEL_ERROR" in outcome.issue_codes
    assert "CORRECTION_REJECTED" in outcome.issue_codes


@pytest.mark.asyncio
async def test_verify_batch_preserves_order_and_partitions_outcomes() -> None:
    source_text = "Alpha uses v1.0.0. Beta costs $10."
    span_a = _make_span("Alpha uses v1.0.0.", span_id="span-a", start=0)
    span_b = _make_span("Beta costs $10.", span_id="span-b", block_id="blk-2", start=19)

    cand_a = ResolvedAssertionCandidate(
        candidate_index=0,
        assertion=_make_assertion(
            assertion_id="asrt-a", text="Alpha uses v1.0.0.", spans=[span_a]
        ),
        resolved_spans=[span_a],
    )
    cand_b = ResolvedAssertionCandidate(
        candidate_index=1,
        assertion=_make_assertion(
            assertion_id="asrt-b", text="Beta costs $20.", spans=[span_b]
        ),
        resolved_spans=[span_b],
    )
    cand_c = ResolvedAssertionCandidate(
        candidate_index=2,
        assertion=_make_assertion(
            assertion_id="asrt-c", text="Beta costs $10.", spans=[span_b]
        ),
        resolved_spans=[span_b],
    )

    def _handler(call: dict[str, Any], _idx: int) -> AssertionVerification:
        env = _decode_envelope(call["messages"])
        asrt_id = env["candidates"][0]["assertion_id"]
        if asrt_id == "asrt-a":
            return AssertionVerification(
                assertion_id="asrt-a",
                verdict=VerificationVerdict.SUPPORTED,
                supporting_evidence_ids=["span-a"],
            )
        if asrt_id == "asrt-b":
            return AssertionVerification(
                assertion_id="asrt-b",
                verdict=VerificationVerdict.SUPPORTED,  # Optimistic; vetoed by det check
                supporting_evidence_ids=["span-b"],
            )
        raise RuntimeError("transient error on asrt-c")

    verifier = V2AssertionVerifier(chat_model=_RecordingChatModel(_handler))
    batch = await verifier.verify_batch(
        [cand_a, cand_b, cand_c],
        source_revision_id="rev-1",
        source_text=source_text,
    )

    assert isinstance(batch, AssertionVerificationBatchResult)
    assert batch.source_revision_id == "rev-1"
    assert [o.assertion.assertion_id for o in batch.outcomes] == [
        "asrt-a",
        "asrt-b",
        "asrt-c",
    ]
    assert [o.assertion.assertion_id for o in batch.supported_outcomes] == ["asrt-a"]
    assert [o.assertion.assertion_id for o in batch.warning_outcomes] == [
        "asrt-b",
        "asrt-c",
    ]
    assert batch.warning_outcomes[1].issue_codes == ["VERIFIER_MODEL_ERROR"]


@pytest.mark.asyncio
async def test_cross_revision_span_raises_value_error() -> None:
    span_other = _make_span("Alpha uses v1.0.0.", source_revision_id="rev-other")
    assertion = _make_assertion(text="Alpha uses v1.0.0.", spans=[span_other])
    verifier = V2AssertionVerifier(chat_model=None)

    with pytest.raises(ValueError, match="source_revision_id"):
        await verifier.verify_assertion(
            assertion, [span_other], source_revision_id="rev-1"
        )
