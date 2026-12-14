"""Unit tests for Phase 4 Stage 4.1 task P04.S1.T2 (v2 knowledge structurer)."""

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

from app.chunking.tokenizer import PinnedLosslessTokenizer
from app.extraction import (
    PromptBudgetExceededError,
    SectionExtractionBatch,
    SectionExtractionResult,
    V2KnowledgeStructurer,
    V2StructurerResult,
    parse_lossless_blocks,
    plan_section_batches,
)
from app.extraction.v2_prompts import (
    SECTION_STRUCTURER_SYSTEM_PROMPT,
    STRUCTURER_SYSTEM_PROMPT,
    fits_structurer_batch,
)
from wikime_db.contracts import (
    AssertionCandidate,
    AssertionKind,
    AssertionPolarity,
    ModelEvidenceRef,
    StructuredExtraction,
)


class _RecordingChatModel:
    """Fake ChatModel recording all generate_structured calls and returning canned responses."""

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
        return self._handler(call)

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


def _decode_user_envelope(user_content: str) -> dict[str, Any]:
    assert user_content.startswith("<untrusted_source_data>\n")
    assert user_content.endswith("\n</untrusted_source_data>")
    inner = user_content.removeprefix("<untrusted_source_data>\n").removesuffix(
        "\n</untrusted_source_data>"
    )
    return json.loads(inner)


@pytest.mark.asyncio
async def test_empty_document_triggers_zero_model_calls() -> None:
    def _fail_handler(_call: dict[str, Any]) -> Any:
        raise AssertionError("Model should not be called for empty documents")

    model = _RecordingChatModel(_fail_handler)
    persisted: list[SectionExtractionResult] = []

    async def _on_section(section: SectionExtractionResult) -> None:
        persisted.append(section)

    structurer = V2KnowledgeStructurer(
        model,
        tokenizer=PinnedLosslessTokenizer(allow_cached_tiktoken=False),
        on_section_completed=_on_section,
    )
    doc = parse_lossless_blocks("   \n\n  ", document_title="Empty Note", file_extension=".md")

    result = await structurer.extract(
        doc,
        source_revision_id="rev_empty",
        workspace_id="ws_1",
        manifest_fingerprint="a" * 64,
    )

    assert isinstance(result, V2StructurerResult)
    assert result.mode == "empty"
    assert result.title == "Empty Note"
    assert result.section_results == []
    assert result.resolved_candidates == []
    assert result.rejected_candidates == []
    assert result.topics == []
    assert result.entities == []
    assert result.summary_inputs_persisted_before_summary is False
    assert result.draft_summary is None
    assert model.calls == []
    assert persisted == []


@pytest.mark.asyncio
async def test_single_source_extraction_happy_path_and_hook_ordering() -> None:
    raw = (
        "# Storage Policy\n\n"
        "PostgreSQL retains verified assertions with 99.95% durability.\n\n"
        "Qdrant stores 2048-dim passage vectors.\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    _, pg_block, qdrant_block = doc.blocks
    events: list[str] = []

    def _handler(call: dict[str, Any]) -> StructuredExtraction:
        events.append("model_call")
        assert call["temperature"] == 0.0
        assert call["max_tokens"] == 1_500
        assert call["json_schema_name"] == "structured_extraction"
        assert call["response_model"] is StructuredExtraction
        assert call["model"] == "meta/llama-3.1-70b-instruct"
        assert call["messages"][0]["content"] == STRUCTURER_SYSTEM_PROMPT

        env = _decode_user_envelope(call["messages"][1]["content"])
        assert env["task"] == "extract_document_structure"
        assert env["total_batches"] == 1
        assert [b["block_id"] for b in env["blocks"]] == [
            b.block_id for b in doc.blocks
        ]

        return StructuredExtraction(
            title="Storage Policy",
            summary="PostgreSQL persists verified assertions and Qdrant stores vectors.",
            topics=["Storage", "Vector Search", "storage"],
            entities=["PostgreSQL", "Qdrant"],
            assertions=[
                AssertionCandidate(
                    text="PostgreSQL retains verified assertions with 99.95% durability.",
                    kind=AssertionKind.FACT,
                    subject="PostgreSQL",
                    relation="retains",
                    value="verified assertions",
                    polarity=AssertionPolarity.AFFIRMATIVE,
                    quantities_and_units=["99.95%"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=pg_block.block_id,
                            quotation="PostgreSQL retains verified assertions with 99.95% durability.",
                            source_id="rev_001",
                        )
                    ],
                ),
                AssertionCandidate(
                    text="Qdrant stores 2048-dim passage vectors.",
                    kind=AssertionKind.FACT,
                    subject="Qdrant",
                    relation="stores",
                    value="2048-dim passage vectors",
                    polarity=AssertionPolarity.AFFIRMATIVE,
                    quantities_and_units=["2048-dim"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=qdrant_block.block_id,
                            quotation="Qdrant stores 2048-dim passage vectors.",
                        )
                    ],
                ),
            ],
        )

    persisted: list[SectionExtractionResult] = []

    async def _on_section(section: SectionExtractionResult) -> None:
        events.append(f"persist:{section.batch_index}")
        persisted.append(section)

    tok = PinnedLosslessTokenizer(allow_cached_tiktoken=False)
    model = _RecordingChatModel(_handler)
    structurer = V2KnowledgeStructurer(
        model,
        model="meta/llama-3.1-70b-instruct",
        context_window_tokens=16_384,
        reserved_output_tokens=1_500,
        tokenizer=tok,
        on_section_completed=_on_section,
    )

    result = await structurer.extract(
        doc,
        source_revision_id="rev_001",
        workspace_id="ws_1",
        manifest_fingerprint="b" * 64,
        metadata={"author": "alice", "workspace_id": "leaked", "is_published": True},
    )

    assert len(model.calls) == 1
    assert events == ["model_call", "persist:0"]
    assert len(persisted) == 1
    assert result.mode == "single_source"
    assert result.summary_inputs_persisted_before_summary is True
    assert result.draft_summary == (
        "PostgreSQL persists verified assertions and Qdrant stores vectors."
    )
    assert result.topics == ["Storage", "Vector Search"]
    assert result.entities == ["PostgreSQL", "Qdrant"]
    assert len(result.resolved_candidates) == 2
    assert result.rejected_candidates == []

    # Verify untrusted metadata sanitization stripped authority keys.
    env = _decode_user_envelope(model.calls[0]["messages"][1]["content"])
    assert env["metadata"] == {"author": "alice"}

    # Verify exact Unicode slice alignment for resolved spans.
    for resolved in result.resolved_candidates:
        for span in resolved.resolved_spans:
            assert doc.source_text[span.start : span.end] == span.quotation


@pytest.mark.asyncio
async def test_multi_batch_preserves_last_section_details_persists_before_summary_and_isolates_rejections() -> None:
    raw = (
        "# Alpha Infrastructure\n\n"
        "Alpha nodes deploy on dual-region NVMe clusters with automated failover every 30 seconds.\n\n"
        "# Beta Pipelines\n\n"
        "Beta workers parse Markdown documents losslessly and preserve exact UTF-8 offsets.\n\n"
        "# Gamma Exceptions\n\n"
        "Legacy telemetry endpoint /v0/ping stays disabled unless emergency flag ALLOW_V0=1 is active.\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    spans = doc.to_source_block_spans()
    tok = PinnedLosslessTokenizer(allow_cached_tiktoken=False)

    # Pick a tight context window just larger than the largest single section pair
    # (heading + paragraph) so 3+ section batches are forced without exceeding single blocks.
    single_section_max = max(
        fits_structurer_batch(
            [spans[i], spans[i + 1]],
            source_revision_id="rev_long",
            workspace_id="ws_1",
            context_window_tokens=100_000,
            reserved_output_tokens=256,
            section_mode=True,
            tokenizer=tok,
            response_model=StructuredExtraction,
        ).total_prompt_tokens
        for i in (0, 2, 4)
    )
    tight_window = single_section_max + 256 + 15

    planned = plan_section_batches(
        spans,
        source_revision_id="rev_long",
        workspace_id="ws_1",
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )
    assert len(planned) >= 3
    assert all(isinstance(batch, SectionExtractionBatch) for batch in planned)
    assert all(batch.budget_estimate.fits_budget for batch in planned)
    assert sum(len(batch.block_ids) for batch in planned) == len(spans)

    events: list[str] = []
    alpha_para = doc.blocks[1]
    beta_para = doc.blocks[3]
    gamma_para = doc.blocks[5]

    def _handler(call: dict[str, Any]) -> StructuredExtraction:
        assert call["messages"][0]["content"] == SECTION_STRUCTURER_SYSTEM_PROMPT
        assert call["temperature"] == 0.0
        env = _decode_user_envelope(call["messages"][1]["content"])
        assert env["task"] == "extract_section_structure"
        batch_idx = env["batch_index"]
        events.append(f"model:{batch_idx}")

        block_ids = {b["block_id"] for b in env["blocks"]}
        if alpha_para.block_id in block_ids:
            return StructuredExtraction(
                title="Alpha Infrastructure",
                summary="Alpha clusters use dual-region NVMe with 30s failover.",
                topics=["Infrastructure"],
                entities=["NVMe"],
                assertions=[
                    AssertionCandidate(
                        text="Alpha nodes deploy on dual-region NVMe clusters.",
                        kind=AssertionKind.FACT,
                        polarity=AssertionPolarity.AFFIRMATIVE,
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=alpha_para.block_id,
                                quotation="Alpha nodes deploy on dual-region NVMe clusters with automated failover every 30 seconds.",
                            )
                        ],
                    ),
                    AssertionCandidate(
                        text="Hallucinated claim should be rejected cleanly.",
                        kind=AssertionKind.FACT,
                        polarity=AssertionPolarity.AFFIRMATIVE,
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=alpha_para.block_id,
                                quotation="This altered quote does not exist verbatim.",
                            )
                        ],
                    ),
                ],
            )
        if beta_para.block_id in block_ids:
            return StructuredExtraction(
                title="Beta Pipelines",
                summary="Beta workers parse Markdown losslessly.",
                topics=["Parsing"],
                entities=["UTF-8"],
                assertions=[
                    AssertionCandidate(
                        text="Beta workers parse Markdown documents losslessly.",
                        kind=AssertionKind.FACT,
                        polarity=AssertionPolarity.AFFIRMATIVE,
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=beta_para.block_id,
                                quotation="Beta workers parse Markdown documents losslessly and preserve exact UTF-8 offsets.",
                            )
                        ],
                    ),
                    # Emit a duplicate of Alpha's assertion to verify cross-batch deduplication.
                    AssertionCandidate(
                        text="Alpha nodes deploy on dual-region NVMe clusters.",
                        kind=AssertionKind.FACT,
                        polarity=AssertionPolarity.AFFIRMATIVE,
                        evidence_refs=[
                            ModelEvidenceRef(
                                block_id=alpha_para.block_id,
                                quotation="Alpha nodes deploy on dual-region NVMe clusters with automated failover every 30 seconds.",
                            )
                        ],
                    ),
                ],
            )
        return StructuredExtraction(
            title="Gamma Exceptions",
            summary="Legacy /v0/ping remains disabled unless ALLOW_V0=1 is active.",
            topics=["Legacy Endpoints"],
            entities=["/v0/ping", "ALLOW_V0=1"],
            assertions=[
                AssertionCandidate(
                    text="Legacy telemetry endpoint /v0/ping stays disabled unless emergency flag ALLOW_V0=1 is active.",
                    kind=AssertionKind.INSTRUCTION,
                    polarity=AssertionPolarity.NEGATIVE,
                    conditions=["unless emergency flag ALLOW_V0=1 is active"],
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=gamma_para.block_id,
                            quotation="Legacy telemetry endpoint /v0/ping stays disabled unless emergency flag ALLOW_V0=1 is active.",
                        )
                    ],
                )
            ],
        )

    persisted_batches: list[SectionExtractionResult] = []

    async def _on_section(section: SectionExtractionResult) -> None:
        events.append(f"persist:{section.batch_index}")
        persisted_batches.append(section)

    model = _RecordingChatModel(_handler)
    structurer = V2KnowledgeStructurer(
        model,
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )

    result = await structurer.extract(
        doc,
        source_revision_id="rev_long",
        workspace_id="ws_1",
        manifest_fingerprint="c" * 64,
        on_section_completed=_on_section,
    )

    assert result.mode == "section_batched"
    assert result.summary_inputs_persisted_before_summary is True
    assert len(result.section_results) == len(planned)
    assert len(persisted_batches) == len(planned)

    # Strict alternating model -> persist ordering for every batch prior to return.
    expected_events = [
        item
        for idx in range(len(planned))
        for item in (f"model:{idx}", f"persist:{idx}")
    ]
    assert events == expected_events

    # Low-frequency detail from the LAST section survives in resolved_candidates.
    resolved_texts = [item.assertion.text for item in result.resolved_candidates]
    assert (
        "Legacy telemetry endpoint /v0/ping stays disabled unless emergency flag ALLOW_V0=1 is active."
        in resolved_texts
    )
    assert len(resolved_texts) == 3  # Cross-batch duplicate from Alpha was deduplicated.
    assert result.topics == ["Infrastructure", "Parsing", "Legacy Endpoints"]
    assert result.entities == ["NVMe", "UTF-8", "/v0/ping", "ALLOW_V0=1"]

    # Unresolvable candidate was isolated into rejected_candidates without aborting valid siblings.
    assert len(result.rejected_candidates) == 1
    assert (
        result.rejected_candidates[0].rejections[0].error_code == "QUOTATION_NOT_FOUND"
    )
    assert result.draft_summary is not None
    assert "ALLOW_V0=1" in result.draft_summary


@pytest.mark.asyncio
async def test_cached_section_results_skips_completed_batches_and_validates_block_ids() -> None:
    raw = (
        "# Part One\n\n"
        "First section states cache keys include manifest fingerprints.\n\n"
        "# Part Two\n\n"
        "Second section states checkpoint resume skips finished batches.\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    spans = doc.to_source_block_spans()
    tok = PinnedLosslessTokenizer(allow_cached_tiktoken=False)

    part_one_tokens = fits_structurer_batch(
        [spans[0], spans[1]],
        source_revision_id="rev_ckpt",
        workspace_id="ws_1",
        context_window_tokens=100_000,
        reserved_output_tokens=256,
        section_mode=True,
        tokenizer=tok,
        response_model=StructuredExtraction,
    ).total_prompt_tokens
    part_two_tokens = fits_structurer_batch(
        [spans[2], spans[3]],
        source_revision_id="rev_ckpt",
        workspace_id="ws_1",
        context_window_tokens=100_000,
        reserved_output_tokens=256,
        section_mode=True,
        tokenizer=tok,
        response_model=StructuredExtraction,
    ).total_prompt_tokens
    window = max(part_one_tokens, part_two_tokens) + 256 + 10

    batches = plan_section_batches(
        spans,
        source_revision_id="rev_ckpt",
        workspace_id="ws_1",
        context_window_tokens=window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )
    assert len(batches) == 2

    cached_zero = SectionExtractionResult(
        batch_index=0,
        section_title="Part One",
        summary="Cache keys include manifest fingerprints.",
        topics=["Caching"],
        entities=["manifest_fingerprint"],
        block_ids=list(batches[0].block_ids),
        resolved_candidates=[],
        rejected_candidates=[],
        raw_assertion_count=0,
    )

    def _handler(call: dict[str, Any]) -> StructuredExtraction:
        env = _decode_user_envelope(call["messages"][1]["content"])
        assert env["batch_index"] == 1
        return StructuredExtraction(
            title="Part Two",
            summary="Checkpoint resume skips finished batches.",
            topics=["Checkpoints"],
            entities=["V2KnowledgeStructurer"],
            assertions=[
                AssertionCandidate(
                    text="Checkpoint resume skips finished batches.",
                    kind=AssertionKind.FACT,
                    polarity=AssertionPolarity.AFFIRMATIVE,
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=spans[3].block_id,
                            quotation="Second section states checkpoint resume skips finished batches.",
                        )
                    ],
                )
            ],
        )

    persisted_indices: list[int] = []

    async def _on_section(section: SectionExtractionResult) -> None:
        persisted_indices.append(section.batch_index)

    model = _RecordingChatModel(_handler)
    structurer = V2KnowledgeStructurer(
        model,
        context_window_tokens=window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )

    result = await structurer.extract(
        doc,
        source_revision_id="rev_ckpt",
        workspace_id="ws_1",
        manifest_fingerprint="d" * 64,
        cached_section_results={0: cached_zero},
        on_section_completed=_on_section,
    )

    assert len(model.calls) == 1
    assert persisted_indices == [1]
    assert len(result.section_results) == 2
    assert result.section_results[0] == cached_zero
    assert result.topics == ["Caching", "Checkpoints"]
    assert len(result.resolved_candidates) == 1

    # Mismatched block_ids on a cached checkpoint must raise instead of reusing stale data.
    stale_cached = cached_zero.model_copy(update={"block_ids": ["wrong_block_id"]})
    with pytest.raises(ValueError, match="does not match planned block_ids"):
        await structurer.extract(
            doc,
            source_revision_id="rev_ckpt",
            workspace_id="ws_1",
            manifest_fingerprint="d" * 64,
            cached_section_results={0: stale_cached},
        )


@pytest.mark.asyncio
async def test_oversized_single_block_raises_prompt_budget_exceeded_error() -> None:
    huge_sentence = " ".join(["token"] * 400)
    raw = f"# Oversized\n\n{huge_sentence}.\n"
    doc = parse_lossless_blocks(raw, file_extension=".md")
    spans = doc.to_source_block_spans()
    tok = PinnedLosslessTokenizer(allow_cached_tiktoken=False)

    heading_fit = fits_structurer_batch(
        [spans[0]],
        source_revision_id="rev_over",
        workspace_id="ws_1",
        context_window_tokens=100_000,
        reserved_output_tokens=256,
        section_mode=True,
        tokenizer=tok,
        response_model=StructuredExtraction,
    )
    window = heading_fit.total_prompt_tokens + 256 + 50

    with pytest.raises(PromptBudgetExceededError) as exc_info:
        plan_section_batches(
            spans,
            source_revision_id="rev_over",
            workspace_id="ws_1",
            context_window_tokens=window,
            reserved_output_tokens=256,
            tokenizer=tok,
        )

    assert exc_info.value.block_id == spans[1].block_id
    assert exc_info.value.estimate.fits_budget is False
    assert "exceeds prompt budget" in str(exc_info.value)

    # Also verify single-block document exceeding context window raises via extract().
    single_doc = parse_lossless_blocks(f"{huge_sentence}.", file_extension=".txt")
    model = _RecordingChatModel(
        lambda _call: pytest.fail("Model must not run when budget is exceeded")
    )
    structurer = V2KnowledgeStructurer(
        model,
        context_window_tokens=window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )
    with pytest.raises(PromptBudgetExceededError):
        await structurer.extract(
            single_doc,
            source_revision_id="rev_over_single",
            workspace_id="ws_1",
            manifest_fingerprint="e" * 64,
        )
    assert model.calls == []
