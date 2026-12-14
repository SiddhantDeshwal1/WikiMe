"""Budget-aware section-batched v2 knowledge structurer.

Implements Phase 4 Stage 4.1 task P04.S1.T2:
- Plans real-token-budgeted structurer batches via :func:`fits_structurer_batch`
  and :class:`PinnedLosslessTokenizer`, preserving section boundaries along
  ``heading`` / ``heading_path`` transitions without truncating oversized blocks.
- Runs single-source extraction when the full document fits within the active
  context window, or sequential section-batched extraction when it exceeds it.
- Resolves every candidate assertion's ``evidence_refs`` strictly against the
  unmodified :class:`LosslessParsedDocument` immediately per section and invokes
  the ``on_section_completed`` persistence hook before any document-level
  summary/topic/entity aggregation occurs.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from wikime_db.contracts import (
    IdentifierStr,
    SourceBlockSpan,
    SourceBlockType,
    StrictContractModel,
    StructuredExtraction,
)

from app.chunking.tokenizer import PinnedLosslessTokenizer
from app.extraction.lossless_parser import LosslessParsedDocument
from app.extraction.v2_prompts import (
    MIN_RESERVED_OUTPUT_TOKENS,
    PromptBudgetEstimate,
    build_structurer_messages,
    fits_structurer_batch,
)
from app.extraction.v2_span_resolver import (
    RejectedAssertionCandidate,
    ResolvedAssertionCandidate,
    resolve_assertion_candidates,
)
from app.nvidia.protocols import ChatModel

SectionCompletedHook = Callable[["SectionExtractionResult"], Awaitable[None]]


class PromptBudgetExceededError(ValueError):
    """Raised when a single block cannot fit inside the configured context window."""

    def __init__(self, *, block_id: str, estimate: PromptBudgetEstimate) -> None:
        self.block_id = block_id
        self.estimate = estimate
        super().__init__(
            f"Single block {block_id!r} exceeds prompt budget: "
            f"prompt_tokens={estimate.total_prompt_tokens}, "
            f"reserved_output_tokens={estimate.reserved_output_tokens}, "
            f"context_window_tokens={estimate.context_window_tokens}."
        )


class SectionExtractionBatch(StrictContractModel):
    """One section-aligned prompt batch of source blocks within context budget."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    batch_index: int = Field(ge=0)
    section_title: str | None = None
    blocks: list[SourceBlockSpan] = Field(min_length=1)
    block_ids: list[IdentifierStr] = Field(min_length=1)
    heading_paths: list[list[str]] = Field(default_factory=list)
    budget_estimate: PromptBudgetEstimate


class SectionExtractionResult(StrictContractModel):
    """Extraction and strict span-resolution outcome for a single batch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    batch_index: int = Field(ge=0)
    section_title: str | None = None
    summary: str
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    block_ids: list[IdentifierStr] = Field(default_factory=list)
    resolved_candidates: list[ResolvedAssertionCandidate] = Field(default_factory=list)
    rejected_candidates: list[RejectedAssertionCandidate] = Field(default_factory=list)
    raw_assertion_count: int = Field(default=0, ge=0)


class V2StructurerResult(StrictContractModel):
    """Full v2 knowledge extraction output across single-source or section-batched runs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_revision_id: IdentifierStr
    workspace_id: IdentifierStr
    manifest_fingerprint: IdentifierStr
    mode: Literal["single_source", "section_batched", "empty"]
    title: str | None = None
    section_results: list[SectionExtractionResult] = Field(default_factory=list)
    resolved_candidates: list[ResolvedAssertionCandidate] = Field(default_factory=list)
    rejected_candidates: list[RejectedAssertionCandidate] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    summary_inputs_persisted_before_summary: bool = False
    draft_summary: str | None = None


def _validate_identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise ValueError(f"{field_name} must be non-empty and contain no whitespace.")
    return value


def _validate_budget_params(
    *,
    context_window_tokens: int,
    reserved_output_tokens: int,
) -> None:
    if context_window_tokens < 1:
        raise ValueError("context_window_tokens must be >= 1.")
    if reserved_output_tokens < MIN_RESERVED_OUTPUT_TOKENS:
        raise ValueError(
            f"reserved_output_tokens must be >= {MIN_RESERVED_OUTPUT_TOKENS}."
        )


def _extract_block_heading_paths(blocks: Sequence[SourceBlockSpan]) -> list[list[str]]:
    heading_paths: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for block in blocks:
        if not block.heading_path:
            continue
        key = tuple(block.heading_path)
        if key not in seen:
            seen.add(key)
            heading_paths.append(list(block.heading_path))
    return heading_paths


def _derive_section_title(blocks: Sequence[SourceBlockSpan]) -> str | None:
    heading_paths = _extract_block_heading_paths(blocks)
    if not heading_paths:
        return None
    if len(heading_paths) == 1:
        return " > ".join(heading_paths[0])
    return " | ".join(" > ".join(path) for path in heading_paths)


def _group_blocks_by_section(
    blocks: Sequence[SourceBlockSpan],
) -> list[list[SourceBlockSpan]]:
    """Group consecutive blocks along heading and heading_path boundaries."""
    groups: list[list[SourceBlockSpan]] = []
    for block in blocks:
        if not groups:
            groups.append([block])
            continue
        prev = groups[-1][-1]
        starts_new_section = (
            block.block_type == SourceBlockType.HEADING
            or tuple(block.heading_path) != tuple(prev.heading_path)
        )
        if starts_new_section:
            groups.append([block])
        else:
            groups[-1].append(block)
    return groups


def _deduplicate_strings(values: Sequence[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _candidate_span_text_key(
    candidate: ResolvedAssertionCandidate,
) -> tuple[tuple[tuple[str, int, int], ...], str]:
    span_coords = tuple(
        (span.block_id, span.start, span.end) for span in candidate.resolved_spans
    )
    canonical_text = " ".join(candidate.assertion.text.strip().split())
    return (span_coords, canonical_text)


def _deduplicate_resolved_candidates(
    section_results: Sequence[SectionExtractionResult],
) -> list[ResolvedAssertionCandidate]:
    """Flatten section candidates in order and deduplicate by assertion_id or span+text."""
    deduped: list[ResolvedAssertionCandidate] = []
    seen_assertion_ids: set[str] = set()
    seen_span_text_keys: set[tuple[tuple[tuple[str, int, int], ...], str]] = set()

    for section in section_results:
        for item in section.resolved_candidates:
            assertion_id = item.assertion.assertion_id
            span_text_key = _candidate_span_text_key(item)
            if assertion_id in seen_assertion_ids or span_text_key in seen_span_text_keys:
                continue
            seen_assertion_ids.add(assertion_id)
            seen_span_text_keys.add(span_text_key)
            deduped.append(item)
    return deduped


def plan_section_batches(
    blocks: Sequence[SourceBlockSpan],
    *,
    source_revision_id: str,
    workspace_id: str,
    context_window_tokens: int = 8_192,
    reserved_output_tokens: int = 1_500,
    document_title: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    tokenizer: PinnedLosslessTokenizer | None = None,
    response_model: type[BaseModel] | Mapping[str, Any] | None = StructuredExtraction,
) -> list[SectionExtractionBatch]:
    """Partition ``blocks`` into real-token-budgeted section batches.

    Returns 1 batch (evaluated with ``section_mode=False``) when the full
    document fits within ``context_window_tokens``. Otherwise partitions blocks
    along section boundaries (``heading`` / ``heading_path``) with
    ``section_mode=True``, raising :class:`PromptBudgetExceededError` if any
    single block exceeds the available budget on its own.
    """
    rev_id = _validate_identifier(source_revision_id, "source_revision_id")
    ws_id = _validate_identifier(workspace_id, "workspace_id")
    _validate_budget_params(
        context_window_tokens=context_window_tokens,
        reserved_output_tokens=reserved_output_tokens,
    )

    if not blocks:
        return []

    tok = tokenizer if tokenizer is not None else PinnedLosslessTokenizer()
    single_estimate = fits_structurer_batch(
        blocks,
        source_revision_id=rev_id,
        workspace_id=ws_id,
        context_window_tokens=context_window_tokens,
        reserved_output_tokens=reserved_output_tokens,
        document_title=document_title,
        metadata=metadata,
        batch_index=0,
        total_batches=1,
        section_mode=False,
        tokenizer=tok,
        response_model=response_model,
    )
    if single_estimate.fits_budget:
        return [
            SectionExtractionBatch(
                batch_index=0,
                section_title=_derive_section_title(blocks),
                blocks=list(blocks),
                block_ids=[block.block_id for block in blocks],
                heading_paths=_extract_block_heading_paths(blocks),
                budget_estimate=single_estimate,
            )
        ]

    if len(blocks) == 1:
        raise PromptBudgetExceededError(
            block_id=blocks[0].block_id,
            estimate=single_estimate,
        )

    section_groups = _group_blocks_by_section(blocks)
    conservative_total = max(2, len(blocks))
    raw_batches: list[list[SourceBlockSpan]] = []
    current_batch: list[SourceBlockSpan] = []

    def _probe_section_fit(
        candidate_blocks: Sequence[SourceBlockSpan],
        *,
        batch_index: int,
        total_batches: int,
    ) -> PromptBudgetEstimate:
        return fits_structurer_batch(
            candidate_blocks,
            source_revision_id=rev_id,
            workspace_id=ws_id,
            context_window_tokens=context_window_tokens,
            reserved_output_tokens=reserved_output_tokens,
            document_title=document_title,
            metadata=metadata,
            batch_index=batch_index,
            total_batches=total_batches,
            section_mode=True,
            tokenizer=tok,
            response_model=response_model,
        )

    for group in section_groups:
        if current_batch:
            combined = [*current_batch, *group]
            if _probe_section_fit(
                combined,
                batch_index=len(raw_batches),
                total_batches=conservative_total,
            ).fits_budget:
                current_batch = combined
                continue
            raw_batches.append(current_batch)
            current_batch = []

        if _probe_section_fit(
            group,
            batch_index=len(raw_batches),
            total_batches=conservative_total,
        ).fits_budget:
            current_batch = list(group)
            continue

        # Section group exceeds budget on its own: pack blocks greedily without
        # splitting individual blocks, rejecting any oversized single block.
        for block in group:
            if current_batch:
                combined_block = [*current_batch, block]
                if _probe_section_fit(
                    combined_block,
                    batch_index=len(raw_batches),
                    total_batches=conservative_total,
                ).fits_budget:
                    current_batch = combined_block
                    continue
                raw_batches.append(current_batch)
                current_batch = []

            single_block_estimate = _probe_section_fit(
                [block],
                batch_index=len(raw_batches),
                total_batches=conservative_total,
            )
            if not single_block_estimate.fits_budget:
                raise PromptBudgetExceededError(
                    block_id=block.block_id,
                    estimate=single_block_estimate,
                )
            current_batch = [block]

    if current_batch:
        raw_batches.append(current_batch)

    total_batches = len(raw_batches)
    planned: list[SectionExtractionBatch] = []
    for idx, batch_blocks in enumerate(raw_batches):
        final_estimate = _probe_section_fit(
            batch_blocks,
            batch_index=idx,
            total_batches=total_batches,
        )
        if not final_estimate.fits_budget:
            raise PromptBudgetExceededError(
                block_id=batch_blocks[-1].block_id,
                estimate=final_estimate,
            )
        planned.append(
            SectionExtractionBatch(
                batch_index=idx,
                section_title=_derive_section_title(batch_blocks),
                blocks=batch_blocks,
                block_ids=[block.block_id for block in batch_blocks],
                heading_paths=_extract_block_heading_paths(batch_blocks),
                budget_estimate=final_estimate,
            )
        )
    return planned


class V2KnowledgeStructurer:
    """Budget-aware v2 knowledge extractor with per-section span resolution."""

    def __init__(
        self,
        chat_model: ChatModel,
        *,
        model: str | None = None,
        context_window_tokens: int = 8_192,
        reserved_output_tokens: int = 1_500,
        tokenizer: PinnedLosslessTokenizer | None = None,
        on_section_completed: SectionCompletedHook | None = None,
    ) -> None:
        _validate_budget_params(
            context_window_tokens=context_window_tokens,
            reserved_output_tokens=reserved_output_tokens,
        )
        self._chat_model = chat_model
        self._model = model
        self._context_window_tokens = context_window_tokens
        self._reserved_output_tokens = reserved_output_tokens
        self._tokenizer = (
            tokenizer if tokenizer is not None else PinnedLosslessTokenizer()
        )
        self._on_section_completed = on_section_completed

    async def _run_batch(
        self,
        document: LosslessParsedDocument,
        batch: SectionExtractionBatch,
        *,
        total_batches: int,
        section_mode: bool,
        source_revision_id: str,
        workspace_id: str,
        manifest_fingerprint: str,
        document_title: str | None,
        metadata: Mapping[str, Any] | None,
        hook: SectionCompletedHook | None,
    ) -> SectionExtractionResult:
        messages = build_structurer_messages(
            batch.blocks,
            source_revision_id=source_revision_id,
            workspace_id=workspace_id,
            document_title=document_title,
            metadata=metadata,
            batch_index=batch.batch_index,
            total_batches=total_batches,
            section_mode=section_mode,
        )
        extraction = await self._chat_model.generate_structured(
            messages=messages,
            response_model=StructuredExtraction,
            model=self._model,
            temperature=0.0,
            max_tokens=self._reserved_output_tokens,
            json_schema_name="structured_extraction",
        )
        span_batch = resolve_assertion_candidates(
            document,
            extraction.assertions,
            source_revision_id=source_revision_id,
            manifest_fingerprint=manifest_fingerprint,
        )
        section_result = SectionExtractionResult(
            batch_index=batch.batch_index,
            section_title=batch.section_title or extraction.title,
            summary=extraction.summary,
            topics=_deduplicate_strings(extraction.topics),
            entities=_deduplicate_strings(extraction.entities),
            block_ids=list(batch.block_ids),
            resolved_candidates=list(span_batch.resolved),
            rejected_candidates=list(span_batch.rejected),
            raw_assertion_count=len(extraction.assertions),
        )
        if hook is not None:
            await hook(section_result)
        return section_result

    async def extract(
        self,
        document: LosslessParsedDocument,
        *,
        source_revision_id: str,
        workspace_id: str,
        manifest_fingerprint: str,
        document_title: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        cached_section_results: Mapping[int, SectionExtractionResult] | None = None,
        on_section_completed: SectionCompletedHook | None = None,
    ) -> V2StructurerResult:
        """Extract structured knowledge from ``document`` in single-source or section mode.

        When ``cached_section_results`` is supplied, batches whose ``batch_index``
        and ``block_ids`` match the checkpointed entry skip both model execution
        and the ``on_section_completed`` persistence callback.
        """
        rev_id = _validate_identifier(source_revision_id, "source_revision_id")
        ws_id = _validate_identifier(workspace_id, "workspace_id")
        fp = _validate_identifier(manifest_fingerprint, "manifest_fingerprint")

        raw_title = (
            document_title
            if isinstance(document_title, str) and document_title.strip()
            else document.document_title
        )
        effective_title = (
            raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else None
        )

        if not document.blocks:
            return V2StructurerResult(
                source_revision_id=rev_id,
                workspace_id=ws_id,
                manifest_fingerprint=fp,
                mode="empty",
                title=effective_title,
                section_results=[],
                resolved_candidates=[],
                rejected_candidates=[],
                topics=[],
                entities=[],
                summary_inputs_persisted_before_summary=False,
                draft_summary=None,
            )

        hook = on_section_completed if on_section_completed is not None else self._on_section_completed
        spans = document.to_source_block_spans()
        batches = plan_section_batches(
            spans,
            source_revision_id=rev_id,
            workspace_id=ws_id,
            context_window_tokens=self._context_window_tokens,
            reserved_output_tokens=self._reserved_output_tokens,
            document_title=effective_title,
            metadata=metadata,
            tokenizer=self._tokenizer,
            response_model=StructuredExtraction,
        )

        total_batches = len(batches)
        section_mode = total_batches > 1
        section_results: list[SectionExtractionResult] = []

        for batch in batches:
            cached = (
                cached_section_results.get(batch.batch_index)
                if cached_section_results is not None
                else None
            )
            if cached is not None:
                if cached.batch_index != batch.batch_index or list(cached.block_ids) != list(
                    batch.block_ids
                ):
                    raise ValueError(
                        f"Cached section result for batch {batch.batch_index} does not match "
                        f"planned block_ids {batch.block_ids!r}."
                    )
                section_results.append(cached)
                continue

            section_result = await self._run_batch(
                document,
                batch,
                total_batches=total_batches,
                section_mode=section_mode,
                source_revision_id=rev_id,
                workspace_id=ws_id,
                manifest_fingerprint=fp,
                document_title=effective_title,
                metadata=metadata,
                hook=hook,
            )
            section_results.append(section_result)

        # Aggregate document-level outputs ONLY after every section has been
        # span-resolved and persisted via ``on_section_completed``.
        summary_inputs_persisted = True
        resolved_candidates = _deduplicate_resolved_candidates(section_results)
        rejected_candidates = [
            rejected
            for section in section_results
            for rejected in section.rejected_candidates
        ]
        topics = _deduplicate_strings(
            [topic for section in section_results for topic in section.topics]
        )
        entities = _deduplicate_strings(
            [entity for section in section_results for entity in section.entities]
        )

        if not section_mode:
            only_section = section_results[0]
            draft_summary: str | None = only_section.summary
            result_title = effective_title or only_section.section_title
            mode: Literal["single_source", "section_batched"] = "single_source"
        else:
            summary_parts = [
                f"{section.section_title}: {section.summary}"
                if section.section_title
                else section.summary
                for section in section_results
                if section.summary.strip()
            ]
            draft_summary = "\n\n".join(summary_parts) if summary_parts else None
            first_section_title = next(
                (section.section_title for section in section_results if section.section_title),
                None,
            )
            result_title = effective_title or first_section_title
            mode = "section_batched"

        return V2StructurerResult(
            source_revision_id=rev_id,
            workspace_id=ws_id,
            manifest_fingerprint=fp,
            mode=mode,
            title=result_title,
            section_results=section_results,
            resolved_candidates=resolved_candidates,
            rejected_candidates=rejected_candidates,
            topics=topics,
            entities=entities,
            summary_inputs_persisted_before_summary=summary_inputs_persisted,
            draft_summary=draft_summary,
        )


__all__ = [
    "PromptBudgetExceededError",
    "SectionCompletedHook",
    "SectionExtractionBatch",
    "SectionExtractionResult",
    "V2KnowledgeStructurer",
    "V2StructurerResult",
    "plan_section_batches",
]
