"""End-to-end Phase 4 pipeline integration tests (`P04.S2.GATE`).

Exercises lossless parsing -> section-batched extraction -> revision/manifest
checkpointing -> deterministic + semantic verification -> faithful summary synthesis
and presentation summary auditing across polarity, qualifiers, dates,
attribution, mixed scripts, and proposal vs. decision regression cases.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction import (
    V2_PROMPT_VERSIONS,
    CheckpointFailureRecord,
    InMemoryExtractionCheckpointStore,
    V2AssertionVerifier,
    V2FaithfulSummarySynthesizer,
    V2KnowledgeStructurer,
    parse_lossless_blocks,
    plan_section_batches,
    reusable_cached_sections,
)
from app.extraction.v2_summary import (
    FaithfulSummaryExtraction,
    SummaryStatementCandidate,
)
from wikime_db.contracts import (
    AssertionCandidate,
    AssertionKind,
    AssertionPolarity,
    AssertionVerification,
    ModelEvidenceRef,
    ProcessingManifest,
    StructuredExtraction,
    VerificationVerdict,
)


def _manifest(source_revision_id: str, source_sha256: str) -> ProcessingManifest:
    return ProcessingManifest(
        schema_version="1.0.0",
        parser_version="lossless_v1",
        tokenizer_version="tiktoken-0.14.0:cl100k_base",
        chunker_version="v2_chunker_400_600_50",
        prompt_versions=V2_PROMPT_VERSIONS,
        model_versions={"structure": "nemotron-3.5-super", "verify": "nemotron-3.5-super"},
        embedding_dimension=2048,
        source_revision_id=source_revision_id,
        source_sha256=source_sha256,
        config_checksum="e" * 64,
    )


class _PipelineMockChatModel:
    """Deterministic multi-stage mock responding to structurer, verifier, and summary prompts."""

    def __init__(self, *, doc_blocks: list[Any], fail_second_batch_once: bool = False) -> None:
        self._blocks = doc_blocks
        self._fail_second_batch_once = fail_second_batch_once
        self.structurer_calls = 0
        self.verifier_calls = 0
        self.summary_calls = 0

    async def generate_structured(
        self,
        *,
        messages: list[dict[str, str]],
        response_model: Any,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> Any:
        del model, temperature, max_tokens
        payload_text = messages[-1]["content"]

        if response_model is StructuredExtraction:
            self.structurer_calls += 1
            if self._fail_second_batch_once and '"batch_index": 1' in payload_text:
                self._fail_second_batch_once = False
                raise RuntimeError("transient upstream timeout on batch 1")

            assertions: list[AssertionCandidate] = []
            for blk in self._blocks:
                if blk.block_id not in payload_text:
                    continue
                if "INV-4091" in blk.text:
                    assertions.append(
                        AssertionCandidate(
                            text="According to Alice, gateway latency exceeded 250 ms unless bypassed via ticket INV-4091 on 2026-11-18.",
                            kind=AssertionKind.FACT,
                            polarity=AssertionPolarity.AFFIRMATIVE,
                            conditions=["unless bypassed via ticket INV-4091"],
                            quantities_and_units=["250 ms"],
                            attribution="Alice",
                            explicit_time="2026-11-18",
                            evidence_refs=[
                                ModelEvidenceRef(block_id=blk.block_id, quotation=blk.text)
                            ],
                        )
                    )
                elif "migrating billing" in blk.text:
                    # Deliberate regression: model tries to coerce proposal into DECISION!
                    assertions.append(
                        AssertionCandidate(
                            text="We are migrating billing to eu-west-1 next quarter.",
                            kind=AssertionKind.DECISION,
                            polarity=AssertionPolarity.AFFIRMATIVE,
                            evidence_refs=[
                                ModelEvidenceRef(block_id=blk.block_id, quotation=blk.text)
                            ],
                        )
                    )
                elif "दैनिक स्नैपशॉट" in blk.text:
                    assertions.append(
                        AssertionCandidate(
                            text="दैनिक स्नैपशॉट backup did not finish before maintenance.",
                            kind=AssertionKind.FACT,
                            polarity=AssertionPolarity.NEGATIVE,
                            evidence_refs=[
                                ModelEvidenceRef(block_id=blk.block_id, quotation=blk.text)
                            ],
                        )
                    )

            return StructuredExtraction(
                title="Incident & Architecture Notes",
                summary="Batch extraction summary.",
                topics=["gateway", "billing"],
                entities=["Alice", "INV-4091"],
                assertions=assertions,
            )

        if response_model is AssertionVerification:
            self.verifier_calls += 1
            envelope_json = payload_text.split("<untrusted_source_data>\n", 1)[1].rsplit(
                "\n</untrusted_source_data>", 1
            )[0]
            parsed = json.loads(envelope_json)
            candidate = parsed["candidates"][0]
            evidence_ids = [item["span_id"] for item in parsed["evidence_spans"]]
            text = candidate["text"]
            if "migrating billing" in text:
                return AssertionVerification(
                    assertion_id=candidate["assertion_id"],
                    verdict=VerificationVerdict.NOT_SUPPORTED,
                    supporting_evidence_ids=[],
                    issue_codes=["PROPOSAL_COERCED_TO_DECISION"],
                    corrected_text=None,
                )
            return AssertionVerification(
                assertion_id=candidate["assertion_id"],
                verdict=VerificationVerdict.SUPPORTED,
                supporting_evidence_ids=evidence_ids,
                issue_codes=[],
                corrected_text=None,
            )

        if response_model is FaithfulSummaryExtraction:
            self.summary_calls += 1
            envelope_json = payload_text.split("<untrusted_source_data>\n", 1)[1].rsplit(
                "\n</untrusted_source_data>", 1
            )[0]
            parsed = json.loads(envelope_json)
            supported = parsed["supported_assertions"]
            statements: list[SummaryStatementCandidate] = []
            for item in supported:
                blk = item["evidence_refs"][0]
                statements.append(
                    SummaryStatementCandidate(
                        text=item["text"],
                        supporting_assertion_ids=[item["assertion_id"]],
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=blk["block_id"],
                                quotation=blk["quotation"],
                            )
                        ],
                    )
                )
            # Hallucinated statement referencing excluded proposal text should be stripped!
            statements.append(
                SummaryStatementCandidate(
                    text="Unverified migration cost $9999 was approved.",
                    supporting_assertion_ids=[supported[0]["assertion_id"]],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=supported[0]["evidence_refs"][0]["block_id"],
                            quotation=supported[0]["evidence_refs"][0]["quotation"],
                        )
                    ],
                )
            )
            return FaithfulSummaryExtraction(
                title="Incident & Architecture Notes",
                statements=statements,
            )

        raise AssertionError(f"Unexpected schema {json_schema_name}: {response_model}")


@pytest.mark.asyncio
async def test_end_to_end_phase4_extraction_checkpoint_verification_and_summary() -> None:
    source_text = (
        "# Incident Notes\n\n"
        "According to Alice, gateway latency exceeded 250 ms unless bypassed via ticket INV-4091 on 2026-11-18.\n\n"
        "## Future Ideas\n\n"
        "We might consider migrating billing to eu-west-1 next quarter?\n\n"
        "## Maintenance Log\n\n"
        "दैनिक स्नैपशॉट backup did not finish before maintenance.\n"
    )
    doc = parse_lossless_blocks(source_text, document_title="Incident Notes")
    manifest = _manifest("rev-p04-001", doc.source_sha256)

    # Size budget dynamically to hold one section + output reserve, forcing 2+ batches.
    from app.extraction.v2_prompts import fits_structurer_batch

    first_section_est = fits_structurer_batch(
        doc.to_source_block_spans()[:2],
        source_revision_id="rev-p04-001",
        workspace_id="ws-p04-1",
        context_window_tokens=16_384,
        reserved_output_tokens=300,
        document_title="Incident Notes",
        section_mode=True,
        response_model=StructuredExtraction,
    )
    tight_budget = first_section_est.total_prompt_tokens + 300 + 15

    batches = plan_section_batches(
        doc.to_source_block_spans(),
        source_revision_id="rev-p04-001",
        workspace_id="ws-p04-1",
        context_window_tokens=tight_budget,
        reserved_output_tokens=300,
        document_title="Incident Notes",
    )
    assert len(batches) >= 2

    store = InMemoryExtractionCheckpointStore()
    chat = _PipelineMockChatModel(doc_blocks=list(doc.blocks), fail_second_batch_once=True)
    structurer = V2KnowledgeStructurer(
        chat_model=chat,
        context_window_tokens=tight_budget,
        reserved_output_tokens=300,
    )

    async def _persist_section(sec: Any) -> None:
        await store.save_completed_section(
            job_id="job-1",
            workspace_id="ws-p04-1",
            user_id="usr-p04-1",
            source_revision_id="rev-p04-001",
            manifest_fingerprint=manifest.manifest_fingerprint,
            total_batches=len(batches),
            section_result=sec,
        )

    # First attempt fails on batch 1 after batch 0 was persisted cleanly.
    with pytest.raises(RuntimeError, match="batch 1"):
        await structurer.extract(
            doc,
            source_revision_id="rev-p04-001",
            workspace_id="ws-p04-1",
            manifest_fingerprint=manifest.manifest_fingerprint,
            document_title="Incident Notes",
            on_section_completed=_persist_section,
        )

    await store.record_failure(
        job_id="job-1",
        workspace_id="ws-p04-1",
        user_id="usr-p04-1",
        source_revision_id="rev-p04-001",
        manifest_fingerprint=manifest.manifest_fingerprint,
        failure=CheckpointFailureRecord(
            stage="section_extraction",
            batch_index=1,
            error_code="TRANSIENT_TIMEOUT",
            message="transient upstream timeout on batch 1",
            retryable=True,
            occurred_at=datetime.now(UTC),
        ),
        total_batches=len(batches),
        status="in_progress",
    )
    state = await store.load_state(
        job_id="job-1", workspace_id="ws-p04-1", user_id="usr-p04-1"
    )
    assert state is not None
    cached = reusable_cached_sections(
        state,
        source_revision_id="rev-p04-001",
        manifest_fingerprint=manifest.manifest_fingerprint,
        planned_batches=batches,
    )
    assert 0 in cached

    calls_before_retry = chat.structurer_calls
    extracted = await structurer.extract(
        doc,
        source_revision_id="rev-p04-001",
        workspace_id="ws-p04-1",
        manifest_fingerprint=manifest.manifest_fingerprint,
        document_title="Incident Notes",
        cached_section_results=cached,
        on_section_completed=_persist_section,
    )
    # Batch 0 was NOT re-executed; later batches ran cleanly with no duplicate assertions.
    assert chat.structurer_calls - calls_before_retry == len(batches) - len(cached)
    assert extracted.summary_inputs_persisted_before_summary is True
    assert len(extracted.resolved_candidates) == 3

    verifier = V2AssertionVerifier(chat_model=chat)
    verified = await verifier.verify_batch(
        extracted.resolved_candidates,
        source_revision_id="rev-p04-001",
        source_text=doc.source_text,
    )
    # Proposal coercion was caught and blocked from retrieval aids; valid attribution/date/unit + Hinglish/Devanagari negation survived!
    assert len(verified.supported_outcomes) == 2
    assert len(verified.warning_outcomes) == 1
    assert verified.warning_outcomes[0].is_retrieval_aid is False
    assert "QUESTION_COERCED_TO_FACT" in verified.warning_outcomes[0].issue_codes
    assert "PROPOSAL_COERCED_TO_DECISION" in verified.warning_outcomes[0].issue_codes

    supported_assertions = [o.assertion for o in verified.supported_outcomes]
    spans_by_id = {
        o.assertion.assertion_id: next(
            c.resolved_spans
            for c in extracted.resolved_candidates
            if c.assertion.assertion_id == o.assertion.assertion_id
        )
        for o in verified.supported_outcomes
    }
    excluded_ids = [o.assertion.assertion_id for o in verified.warning_outcomes]

    synthesizer = V2FaithfulSummarySynthesizer(chat_model=chat)
    summary = await synthesizer.generate_faithful_summary(
        doc,
        source_revision_id="rev-p04-001",
        manifest_fingerprint=manifest.manifest_fingerprint,
        supported_assertions=supported_assertions,
        resolved_spans_by_assertion_id=spans_by_id,
        document_title="Incident Notes",
        excluded_assertion_ids=excluded_ids,
    )
    assert summary.canonical_summary_is_evidence is False
    assert len(summary.verified_statements) == 2
    assert len(summary.rejected_statements) == 1
    assert "$9999" not in summary.faithful_summary
    assert "INV-4091" in summary.faithful_summary

    audit = synthesizer.audit_user_presentation_summary(
        presentation_summary=summary.faithful_summary + " Also migration cost $9999.",
        supported_assertions=supported_assertions,
        resolved_spans_by_assertion_id=spans_by_id,
        document_title="Incident Notes",
    )
    assert audit.contains_novel_claims is True
    assert audit.requires_correction_workflow is True
    assert audit.can_update_presentation_only is True
