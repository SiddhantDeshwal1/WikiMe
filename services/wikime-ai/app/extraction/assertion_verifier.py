"""Hybrid deterministic + semantic assertion verifier for v2 extraction.

Implements Phase 4 Stage 4.2 task P04.S2.T2:
- Runs deterministic support checks (:func:`check_assertion_deterministically`)
  before invoking ``VERIFY_MODEL`` so deterministic failures ALWAYS veto
  optimistic ``SUPPORTED`` verdicts.
- Supports deterministic-only mode when ``chat_model is None``.
- Validates that ``AssertionVerification.assertion_id`` matches the candidate
  and that every ``supporting_evidence_id`` exists in the resolved evidence
  spans for the current ``source_revision_id``.
- Implements a bounded one-step correction acceptance loop: a suggested
  ``corrected_text`` is promoted ONLY if it passes deterministic support checks
  AND passes one bounded ``VERIFY_MODEL`` re-verification as ``SUPPORTED`` with
  valid ``supporting_evidence_ids``; otherwise it is rejected cleanly without
  promoting unverified text.
- Marks ``is_retrieval_aid=True`` ONLY for ``VerificationVerdict.SUPPORTED``
  and sets ``review_warning=True`` for all non-supported outcomes.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import ConfigDict, Field, model_validator
from wikime_db.contracts import (
    Assertion,
    AssertionVerification,
    IdentifierStr,
    ResolvedEvidenceSpan,
    StrictContractModel,
    VerificationVerdict,
)

from app.extraction.deterministic_support import (
    DeterministicSupportResult,
    check_assertion_deterministically,
)
from app.extraction.v2_prompts import build_assertion_verifier_messages
from app.extraction.v2_span_resolver import ResolvedAssertionCandidate
from app.nvidia.protocols import ChatModel


def _validate_identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise ValueError(f"{field_name} must be non-empty and contain no whitespace.")
    return value


def _dedupe_str(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(values))


class VerifiedAssertionOutcome(StrictContractModel):
    """Final verification outcome for a single candidate assertion."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assertion: Assertion
    original_text: str
    final_verdict: VerificationVerdict
    deterministic_result: DeterministicSupportResult
    semantic_verification: AssertionVerification | None = None
    correction_attempted: bool = False
    correction_verified: bool = False
    accepted_corrected_text: str | None = None
    rejected_correction_text: str | None = None
    is_retrieval_aid: bool
    review_warning: bool
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    issue_codes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_outcome_invariants(self) -> VerifiedAssertionOutcome:
        is_supported = self.final_verdict == VerificationVerdict.SUPPORTED
        if self.is_retrieval_aid != is_supported:
            raise ValueError(
                "is_retrieval_aid must be True if and only if final_verdict is SUPPORTED."
            )
        if self.review_warning == is_supported:
            raise ValueError(
                "review_warning must be True if and only if final_verdict is not SUPPORTED."
            )
        if is_supported and not self.deterministic_result.passed:
            raise ValueError(
                "SUPPORTED outcome requires deterministic_result.passed to be True."
            )
        return self


class AssertionVerificationBatchResult(StrictContractModel):
    """Ordered verification outcomes partitioned into retrieval aids and review warnings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_revision_id: IdentifierStr
    outcomes: list[VerifiedAssertionOutcome] = Field(default_factory=list)
    supported_outcomes: list[VerifiedAssertionOutcome] = Field(default_factory=list)
    warning_outcomes: list[VerifiedAssertionOutcome] = Field(default_factory=list)


class V2AssertionVerifier:
    """Two-stage deterministic + semantic assertion verifier with bounded correction loop."""

    def __init__(
        self,
        chat_model: ChatModel | None = None,
        model: str | None = None,
        max_tokens: int = 1024,
    ) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1.")
        self._chat_model = chat_model
        self._model = model
        self._max_tokens = max_tokens

    async def _invoke_verifier_model(
        self,
        assertion: Assertion,
        resolved_spans: Sequence[ResolvedEvidenceSpan],
        *,
        source_revision_id: str,
    ) -> AssertionVerification:
        assert self._chat_model is not None
        messages = build_assertion_verifier_messages(
            [assertion.model_dump(mode="json")],
            resolved_spans,
            source_revision_id=source_revision_id,
        )
        raw_result = await self._chat_model.generate_structured(
            messages=messages,
            response_model=AssertionVerification,
            model=self._model,
            temperature=0.0,
            max_tokens=self._max_tokens,
            json_schema_name="assertion_verification",
        )
        if isinstance(raw_result, AssertionVerification):
            return raw_result
        return AssertionVerification.model_validate(raw_result)

    async def _attempt_bounded_correction(
        self,
        *,
        assertion: Assertion,
        corrected_text: str,
        resolved_spans: Sequence[ResolvedEvidenceSpan],
        valid_span_ids: set[str],
        source_revision_id: str,
        source_text: str | None,
    ) -> tuple[
        Assertion | None,
        DeterministicSupportResult | None,
        AssertionVerification | None,
        list[str],
    ]:
        """Validate a suggested correction deterministically and via one bounded model call."""
        corrected_assertion = assertion.model_copy(update={"text": corrected_text})
        corr_det = check_assertion_deterministically(
            corrected_assertion,
            resolved_spans,
            source_text=source_text,
        )
        if not corr_det.passed:
            return None, None, None, [*corr_det.issue_codes, "CORRECTION_REJECTED"]

        try:
            corr_sem = await self._invoke_verifier_model(
                corrected_assertion,
                resolved_spans,
                source_revision_id=source_revision_id,
            )
        except Exception:  # noqa: BLE001
            return None, None, None, ["VERIFIER_MODEL_ERROR", "CORRECTION_REJECTED"]

        if corr_sem.assertion_id != corrected_assertion.assertion_id:
            return (
                None,
                None,
                None,
                [*corr_sem.issue_codes, "ASSERTION_ID_MISMATCH", "CORRECTION_REJECTED"],
            )

        invalid_corr_ids = [
            sid for sid in corr_sem.supporting_evidence_ids if sid not in valid_span_ids
        ]
        if invalid_corr_ids:
            return (
                None,
                None,
                None,
                [
                    *corr_sem.issue_codes,
                    "INVALID_SUPPORTING_EVIDENCE_ID",
                    "CORRECTION_REJECTED",
                ],
            )

        if (
            corr_sem.verdict != VerificationVerdict.SUPPORTED
            or not corr_sem.supporting_evidence_ids
        ):
            return None, None, None, [*corr_sem.issue_codes, "CORRECTION_REJECTED"]

        return corrected_assertion, corr_det, corr_sem, []

    async def verify_assertion(
        self,
        assertion: Assertion,
        resolved_spans: Sequence[ResolvedEvidenceSpan],
        *,
        source_revision_id: str,
        source_text: str | None = None,
    ) -> VerifiedAssertionOutcome:
        """Verify a single assertion against its resolved evidence spans."""
        rev_id = _validate_identifier(source_revision_id, "source_revision_id")
        for idx, span in enumerate(resolved_spans):
            if span.source_revision_id != rev_id:
                raise ValueError(
                    f"resolved_spans[{idx}].source_revision_id {span.source_revision_id!r} "
                    f"does not match {rev_id!r}."
                )

        original_text = assertion.text
        det = check_assertion_deterministically(
            assertion,
            resolved_spans,
            source_text=source_text,
        )
        ordered_valid_ids = _dedupe_str([span.span_id for span in resolved_spans])
        valid_span_ids = set(ordered_valid_ids)

        if self._chat_model is None:
            if det.passed:
                return VerifiedAssertionOutcome(
                    assertion=assertion,
                    original_text=original_text,
                    final_verdict=VerificationVerdict.SUPPORTED,
                    deterministic_result=det,
                    semantic_verification=None,
                    is_retrieval_aid=True,
                    review_warning=False,
                    supporting_evidence_ids=ordered_valid_ids,
                    issue_codes=list(det.issue_codes),
                )
            return VerifiedAssertionOutcome(
                assertion=assertion,
                original_text=original_text,
                final_verdict=VerificationVerdict.NOT_SUPPORTED,
                deterministic_result=det,
                semantic_verification=None,
                is_retrieval_aid=False,
                review_warning=True,
                supporting_evidence_ids=[],
                issue_codes=list(det.issue_codes),
            )

        try:
            sem = await self._invoke_verifier_model(
                assertion,
                resolved_spans,
                source_revision_id=rev_id,
            )
        except Exception:  # noqa: BLE001
            return VerifiedAssertionOutcome(
                assertion=assertion,
                original_text=original_text,
                final_verdict=VerificationVerdict.NOT_SUPPORTED,
                deterministic_result=det,
                semantic_verification=None,
                is_retrieval_aid=False,
                review_warning=True,
                supporting_evidence_ids=[],
                issue_codes=_dedupe_str([*det.issue_codes, "VERIFIER_MODEL_ERROR"]),
            )

        corrected_candidate_text = (
            sem.corrected_text.strip()
            if isinstance(sem.corrected_text, str) and sem.corrected_text.strip()
            else None
        )

        if sem.assertion_id != assertion.assertion_id:
            return VerifiedAssertionOutcome(
                assertion=assertion,
                original_text=original_text,
                final_verdict=VerificationVerdict.NOT_SUPPORTED,
                deterministic_result=det,
                semantic_verification=sem,
                rejected_correction_text=corrected_candidate_text,
                is_retrieval_aid=False,
                review_warning=True,
                supporting_evidence_ids=[],
                issue_codes=_dedupe_str(
                    [*det.issue_codes, *sem.issue_codes, "ASSERTION_ID_MISMATCH"]
                ),
            )

        invalid_ids = [
            sid for sid in sem.supporting_evidence_ids if sid not in valid_span_ids
        ]
        if invalid_ids:
            return VerifiedAssertionOutcome(
                assertion=assertion,
                original_text=original_text,
                final_verdict=VerificationVerdict.NOT_SUPPORTED,
                deterministic_result=det,
                semantic_verification=sem,
                rejected_correction_text=corrected_candidate_text,
                is_retrieval_aid=False,
                review_warning=True,
                supporting_evidence_ids=[],
                issue_codes=_dedupe_str(
                    [*det.issue_codes, *sem.issue_codes, "INVALID_SUPPORTING_EVIDENCE_ID"]
                ),
            )

        valid_sem_evidence_ids = _dedupe_str(sem.supporting_evidence_ids)
        should_attempt_correction = corrected_candidate_text is not None and (
            not det.passed
            or sem.verdict != VerificationVerdict.SUPPORTED
            or corrected_candidate_text != assertion.text.strip()
        )

        if should_attempt_correction and corrected_candidate_text is not None:
            (
                accepted_assertion,
                corr_det,
                corr_sem,
                corr_rejection_codes,
            ) = await self._attempt_bounded_correction(
                assertion=assertion,
                corrected_text=corrected_candidate_text,
                resolved_spans=resolved_spans,
                valid_span_ids=valid_span_ids,
                source_revision_id=rev_id,
                source_text=source_text,
            )
            if (
                accepted_assertion is not None
                and corr_det is not None
                and corr_sem is not None
            ):
                return VerifiedAssertionOutcome(
                    assertion=accepted_assertion,
                    original_text=original_text,
                    final_verdict=VerificationVerdict.SUPPORTED,
                    deterministic_result=corr_det,
                    semantic_verification=corr_sem,
                    correction_attempted=True,
                    correction_verified=True,
                    accepted_corrected_text=accepted_assertion.text,
                    rejected_correction_text=None,
                    is_retrieval_aid=True,
                    review_warning=False,
                    supporting_evidence_ids=_dedupe_str(
                        corr_sem.supporting_evidence_ids
                    ),
                    issue_codes=_dedupe_str(corr_sem.issue_codes),
                )

            rejected_verdict = (
                VerificationVerdict.NOT_SUPPORTED
                if sem.verdict == VerificationVerdict.SUPPORTED
                else sem.verdict
            )
            rejected_supporting_ids = (
                []
                if rejected_verdict == VerificationVerdict.NOT_SUPPORTED
                else valid_sem_evidence_ids
            )
            return VerifiedAssertionOutcome(
                assertion=assertion,
                original_text=original_text,
                final_verdict=rejected_verdict,
                deterministic_result=det,
                semantic_verification=sem,
                correction_attempted=True,
                correction_verified=False,
                accepted_corrected_text=None,
                rejected_correction_text=corrected_candidate_text,
                is_retrieval_aid=False,
                review_warning=True,
                supporting_evidence_ids=rejected_supporting_ids,
                issue_codes=_dedupe_str(
                    [*det.issue_codes, *sem.issue_codes, *corr_rejection_codes]
                ),
            )

        if (
            det.passed
            and sem.verdict == VerificationVerdict.SUPPORTED
            and valid_sem_evidence_ids
        ):
            return VerifiedAssertionOutcome(
                assertion=assertion,
                original_text=original_text,
                final_verdict=VerificationVerdict.SUPPORTED,
                deterministic_result=det,
                semantic_verification=sem,
                is_retrieval_aid=True,
                review_warning=False,
                supporting_evidence_ids=valid_sem_evidence_ids,
                issue_codes=_dedupe_str(sem.issue_codes),
            )

        downgraded_verdict = (
            VerificationVerdict.NOT_SUPPORTED
            if sem.verdict == VerificationVerdict.SUPPORTED
            else sem.verdict
        )
        final_supporting_ids = (
            []
            if downgraded_verdict == VerificationVerdict.NOT_SUPPORTED
            else valid_sem_evidence_ids
        )
        return VerifiedAssertionOutcome(
            assertion=assertion,
            original_text=original_text,
            final_verdict=downgraded_verdict,
            deterministic_result=det,
            semantic_verification=sem,
            is_retrieval_aid=False,
            review_warning=True,
            supporting_evidence_ids=final_supporting_ids,
            issue_codes=_dedupe_str([*det.issue_codes, *sem.issue_codes]),
        )

    async def verify_batch(
        self,
        candidates: Sequence[ResolvedAssertionCandidate],
        *,
        source_revision_id: str,
        source_text: str | None = None,
    ) -> AssertionVerificationBatchResult:
        """Verify an ordered batch of resolved assertion candidates."""
        rev_id = _validate_identifier(source_revision_id, "source_revision_id")
        outcomes: list[VerifiedAssertionOutcome] = []
        supported_outcomes: list[VerifiedAssertionOutcome] = []
        warning_outcomes: list[VerifiedAssertionOutcome] = []

        for candidate in candidates:
            outcome = await self.verify_assertion(
                candidate.assertion,
                candidate.resolved_spans,
                source_revision_id=rev_id,
                source_text=source_text,
            )
            outcomes.append(outcome)
            if outcome.is_retrieval_aid:
                supported_outcomes.append(outcome)
            else:
                warning_outcomes.append(outcome)

        return AssertionVerificationBatchResult(
            source_revision_id=rev_id,
            outcomes=outcomes,
            supported_outcomes=supported_outcomes,
            warning_outcomes=warning_outcomes,
        )


__all__ = [
    "AssertionVerificationBatchResult",
    "V2AssertionVerifier",
    "VerifiedAssertionOutcome",
]
