"""Unit and integration tests for Phase 4 Stage 4.2 task P04.S2.T4 (v2 checkpoints)."""

from __future__ import annotations

import json
import sys
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.chunking.tokenizer import PinnedLosslessTokenizer
from app.extraction.lossless_parser import LosslessParsedDocument, parse_lossless_blocks
from app.extraction.v2_checkpoints import (
    MAX_CHECKPOINT_FAILURES,
    CheckpointFailureRecord,
    ExtractionCheckpointState,
    ExtractionCheckpointStore,
    InMemoryExtractionCheckpointStore,
    PostgresJobCheckpointStore,
    SectionCheckpointEntry,
    reusable_cached_sections,
)
from app.extraction.v2_prompts import fits_structurer_batch
from app.extraction.v2_structurer import (
    SectionExtractionBatch,
    SectionExtractionResult,
    V2KnowledgeStructurer,
    plan_section_batches,
)
from wikime_db.contracts import (
    AssertionCandidate,
    AssertionKind,
    AssertionPolarity,
    ModelEvidenceRef,
    ProcessingManifest,
    StructuredExtraction,
    compute_config_checksum,
    compute_source_sha256,
)


class _RecordingChatModel:
    """Fake ChatModel recording generate_structured calls and delegating to handler."""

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


class _FakeAsyncpgConnection:
    """Lightweight fake asyncpg.Connection backed by in-memory knowledge_jobs rows."""

    def __init__(self) -> None:
        self.rows: dict[tuple[uuid.UUID, uuid.UUID, uuid.UUID], dict[str, Any]] = {}
        self.executed_queries: list[tuple[str, tuple[Any, ...]]] = []

    def seed_job(
        self,
        *,
        job_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        checkpoint_json: Any = "{}",
        source_revision_id: uuid.UUID | None = None,
        manifest_fingerprint: str | None = None,
    ) -> None:
        self.rows[(job_id, workspace_id, user_id)] = {
            "id": job_id,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "checkpoint_json": checkpoint_json,
            "source_revision_id": source_revision_id,
            "manifest_fingerprint": manifest_fingerprint,
            "updated_at": None,
        }

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        self.executed_queries.append((query, args))
        normalized = " ".join(query.split())
        if normalized.startswith("SELECT checkpoint_json, source_revision_id, manifest_fingerprint FROM knowledge_jobs"):
            key = (args[0], args[1], args[2])
            row = self.rows.get(key)
            if row is None:
                return None
            return {
                "checkpoint_json": row["checkpoint_json"],
                "source_revision_id": row["source_revision_id"],
                "manifest_fingerprint": row["manifest_fingerprint"],
            }
        if normalized.startswith("UPDATE knowledge_jobs SET"):
            key = (args[0], args[1], args[2])
            row = self.rows.get(key)
            if row is None:
                return None
            row["checkpoint_json"] = args[3]
            row["source_revision_id"] = args[4]
            row["manifest_fingerprint"] = args[5]
            row["updated_at"] = args[6]
            return {"id": row["id"]}
        raise AssertionError(f"Unexpected SQL query: {query}")


def _decode_user_envelope(user_content: str) -> dict[str, Any]:
    inner = user_content.removeprefix("<untrusted_source_data>\n").removesuffix(
        "\n</untrusted_source_data>"
    )
    return json.loads(inner)


def _build_manifest(
    *,
    source_revision_id: str,
    source_text: str,
    prompt_version: str = "2.0.0",
    tokenizer_version: str = "cl100k_base-v1",
) -> ProcessingManifest:
    return ProcessingManifest(
        schema_version="2.0.0",
        parser_version="2.0.0",
        tokenizer_version=tokenizer_version,
        chunker_version="2.0.0",
        prompt_versions={"structurer": prompt_version},
        model_versions={"structurer": "meta/llama-3.1-70b-instruct"},
        embedding_dimension=2048,
        source_revision_id=source_revision_id,
        source_sha256=compute_source_sha256(source_text),
        config_checksum=compute_config_checksum({"context_window_tokens": 512}),
    )


def _build_multi_section_fixture(
    *,
    source_revision_id: str = "rev_001",
    workspace_id: str = "ws_1",
) -> tuple[LosslessParsedDocument, PinnedLosslessTokenizer, list[SectionExtractionBatch], int]:
    raw = (
        "# Alpha Storage\n\n"
        "Alpha nodes persist verified claims on encrypted NVMe clusters every 15 seconds.\n\n"
        "# Beta Indexing\n\n"
        "Beta workers compute 2048-dim embeddings with strict UTF-8 code-point offsets.\n\n"
        "# Gamma Failover\n\n"
        "Gamma replicas promote within 10 seconds when the primary lease expires.\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    spans = doc.to_source_block_spans()
    tok = PinnedLosslessTokenizer(allow_cached_tiktoken=False)

    single_section_max = max(
        fits_structurer_batch(
            [spans[i], spans[i + 1]],
            source_revision_id=source_revision_id,
            workspace_id=workspace_id,
            context_window_tokens=100_000,
            reserved_output_tokens=256,
            section_mode=True,
            tokenizer=tok,
            response_model=StructuredExtraction,
        ).total_prompt_tokens
        for i in (0, 2, 4)
    )
    tight_window = single_section_max + 256 + 15
    batches = plan_section_batches(
        spans,
        source_revision_id=source_revision_id,
        workspace_id=workspace_id,
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )
    assert len(batches) == 3
    return doc, tok, batches, tight_window


def _canned_section_extraction(
    doc: LosslessParsedDocument,
    block_ids: set[str],
) -> StructuredExtraction:
    alpha_para, beta_para, gamma_para = doc.blocks[1], doc.blocks[3], doc.blocks[5]
    if alpha_para.block_id in block_ids:
        return StructuredExtraction(
            title="Alpha Storage",
            summary="Alpha nodes persist verified claims on encrypted NVMe.",
            topics=["Storage"],
            entities=["NVMe"],
            assertions=[
                AssertionCandidate(
                    text="Alpha nodes persist verified claims on encrypted NVMe clusters.",
                    kind=AssertionKind.FACT,
                    polarity=AssertionPolarity.AFFIRMATIVE,
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=alpha_para.block_id,
                            quotation=alpha_para.text,
                        )
                    ],
                )
            ],
        )
    if beta_para.block_id in block_ids:
        return StructuredExtraction(
            title="Beta Indexing",
            summary="Beta workers compute 2048-dim embeddings with UTF-8 offsets.",
            topics=["Indexing"],
            entities=["UTF-8"],
            assertions=[
                AssertionCandidate(
                    text="Beta workers compute 2048-dim embeddings with strict UTF-8 offsets.",
                    kind=AssertionKind.FACT,
                    polarity=AssertionPolarity.AFFIRMATIVE,
                    evidence_refs=[
                        ModelEvidenceRef(
                            block_id=beta_para.block_id,
                            quotation=beta_para.text,
                        )
                    ],
                )
            ],
        )
    assert gamma_para.block_id in block_ids
    return StructuredExtraction(
        title="Gamma Failover",
        summary="Gamma replicas promote within 10 seconds on lease expiry.",
        topics=["Failover"],
        entities=["Gamma"],
        assertions=[
            AssertionCandidate(
                text="Gamma replicas promote within 10 seconds when the primary lease expires.",
                kind=AssertionKind.FACT,
                polarity=AssertionPolarity.AFFIRMATIVE,
                evidence_refs=[
                    ModelEvidenceRef(
                        block_id=gamma_para.block_id,
                        quotation=gamma_para.text,
                    )
                ],
            )
        ],
    )


@pytest.mark.asyncio
async def test_crash_on_section_2_and_retry_reuses_sections_0_and_1_without_llm_or_duplicates() -> None:
    doc, tok, batches, tight_window = _build_multi_section_fixture()
    manifest = _build_manifest(source_revision_id="rev_001", source_text=doc.source_text)
    store: ExtractionCheckpointStore = InMemoryExtractionCheckpointStore()
    assert isinstance(store, ExtractionCheckpointStore)

    job_id = "job_1"
    workspace_id = "ws_1"
    user_id = "user_1"
    t0 = datetime(2026, 12, 14, 13, 0, 0, tzinfo=UTC)

    # Attempt 1: sections 0 & 1 succeed; section 2 raises transient error.
    def _failing_handler(call: dict[str, Any]) -> StructuredExtraction:
        env = _decode_user_envelope(call["messages"][1]["content"])
        if env["batch_index"] == 2:
            raise RuntimeError("Upstream 503 service unavailable on section 2")
        return _canned_section_extraction(doc, {b["block_id"] for b in env["blocks"]})

    model_attempt_1 = _RecordingChatModel(_failing_handler)
    persisted_attempt_1: list[int] = []

    async def _save_hook(section: SectionExtractionResult) -> None:
        persisted_attempt_1.append(section.batch_index)
        await store.save_completed_section(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_revision_id="rev_001",
            manifest_fingerprint=manifest.manifest_fingerprint,
            total_batches=len(batches),
            section_result=section,
            completed_at=t0 + timedelta(seconds=section.batch_index),
        )

    structurer_1 = V2KnowledgeStructurer(
        model_attempt_1,
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
        on_section_completed=_save_hook,
    )

    with pytest.raises(RuntimeError, match="Upstream 503"):
        await structurer_1.extract(
            doc,
            source_revision_id="rev_001",
            workspace_id=workspace_id,
            manifest_fingerprint=manifest.manifest_fingerprint,
        )

    assert len(model_attempt_1.calls) == 3
    assert persisted_attempt_1 == [0, 1]

    failed_state = await store.record_failure(
        job_id=job_id,
        workspace_id=workspace_id,
        user_id=user_id,
        source_revision_id="rev_001",
        manifest_fingerprint=manifest.manifest_fingerprint,
        total_batches=len(batches),
        failure=CheckpointFailureRecord(
            stage="extract_section",
            batch_index=2,
            error_code="NIM_UPSTREAM_503",
            message="Upstream 503 service unavailable on section 2",
            retryable=True,
            occurred_at=t0 + timedelta(seconds=5),
        ),
    )
    assert failed_state.status == "failed"
    assert sorted(failed_state.completed_batches) == [0, 1]
    assert len(failed_state.failures) == 1

    # Attempt 2 (retry): reuse sections 0 & 1 cleanly with zero LLM calls for them.
    reusable = await store.load_reusable_sections(
        job_id=job_id,
        workspace_id=workspace_id,
        user_id=user_id,
        source_revision_id="rev_001",
        manifest_fingerprint=manifest.manifest_fingerprint,
        planned_batches=batches,
    )
    assert sorted(reusable) == [0, 1]

    def _recovery_handler(call: dict[str, Any]) -> StructuredExtraction:
        env = _decode_user_envelope(call["messages"][1]["content"])
        assert env["batch_index"] == 2
        return _canned_section_extraction(doc, {b["block_id"] for b in env["blocks"]})

    model_attempt_2 = _RecordingChatModel(_recovery_handler)
    persisted_attempt_2: list[int] = []

    async def _save_hook_retry(section: SectionExtractionResult) -> None:
        persisted_attempt_2.append(section.batch_index)
        await store.save_completed_section(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_revision_id="rev_001",
            manifest_fingerprint=manifest.manifest_fingerprint,
            total_batches=len(batches),
            section_result=section,
            completed_at=t0 + timedelta(seconds=10),
        )

    structurer_2 = V2KnowledgeStructurer(
        model_attempt_2,
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
        on_section_completed=_save_hook_retry,
    )
    result = await structurer_2.extract(
        doc,
        source_revision_id="rev_001",
        workspace_id=workspace_id,
        manifest_fingerprint=manifest.manifest_fingerprint,
        cached_section_results=reusable,
    )

    assert len(model_attempt_2.calls) == 1
    assert persisted_attempt_2 == [2]
    assert len(result.section_results) == 3
    assert len(result.resolved_candidates) == 3
    assertion_ids = [c.assertion.assertion_id for c in result.resolved_candidates]
    assert len(set(assertion_ids)) == 3

    completed_state = await store.load_state(
        job_id=job_id,
        workspace_id=workspace_id,
        user_id=user_id,
    )
    assert completed_state is not None
    assert completed_state.status == "completed"
    assert sorted(completed_state.completed_batches) == [0, 1, 2]
    assert len(completed_state.failures) == 1


@pytest.mark.asyncio
async def test_idempotent_repeat_save_does_not_duplicate_entries_or_assertions() -> None:
    doc, tok, batches, tight_window = _build_multi_section_fixture()
    manifest = _build_manifest(source_revision_id="rev_001", source_text=doc.source_text)
    store = InMemoryExtractionCheckpointStore()
    t0 = datetime(2026, 12, 14, 13, 10, 0, tzinfo=UTC)

    model = _RecordingChatModel(
        lambda call: _canned_section_extraction(
            doc,
            {b["block_id"] for b in _decode_user_envelope(call["messages"][1]["content"])["blocks"]},
        )
    )
    structurer = V2KnowledgeStructurer(
        model,
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )
    full_result = await structurer.extract(
        doc,
        source_revision_id="rev_001",
        workspace_id="ws_1",
        manifest_fingerprint=manifest.manifest_fingerprint,
    )
    section_0 = full_result.section_results[0]

    first = await store.save_completed_section(
        job_id="job_idem",
        workspace_id="ws_1",
        user_id="user_1",
        source_revision_id="rev_001",
        manifest_fingerprint=manifest.manifest_fingerprint,
        total_batches=len(batches),
        section_result=section_0,
        completed_at=t0,
    )
    second = await store.save_completed_section(
        job_id="job_idem",
        workspace_id="ws_1",
        user_id="user_1",
        source_revision_id="rev_001",
        manifest_fingerprint=manifest.manifest_fingerprint,
        total_batches=len(batches),
        section_result=section_0,
        completed_at=t0 + timedelta(seconds=3),
    )

    assert len(first.completed_batches) == 1
    assert len(second.completed_batches) == 1
    assert second.status == "in_progress"
    assert len(second.completed_batches[0].section_result.resolved_candidates) == 1
    assert second.completed_batches[0].completed_at == t0 + timedelta(seconds=3)

    # JSON round-trip preserves integer keys in completed_batches cleanly.
    round_tripped = ExtractionCheckpointState.model_validate_json(second.model_dump_json())
    assert list(round_tripped.completed_batches.keys()) == [0]
    assert isinstance(next(iter(round_tripped.completed_batches.keys())), int)


@pytest.mark.asyncio
async def test_revision_manifest_block_and_tenant_isolation() -> None:
    doc, tok, batches, tight_window = _build_multi_section_fixture()
    manifest_v1 = _build_manifest(
        source_revision_id="rev_001",
        source_text=doc.source_text,
        prompt_version="2.0.0",
    )
    manifest_v2_prompt = _build_manifest(
        source_revision_id="rev_001",
        source_text=doc.source_text,
        prompt_version="2.0.1",
    )
    manifest_rev2 = _build_manifest(
        source_revision_id="rev_002",
        source_text=doc.source_text,
        prompt_version="2.0.0",
    )
    assert manifest_v1.manifest_fingerprint != manifest_v2_prompt.manifest_fingerprint

    model = _RecordingChatModel(
        lambda call: _canned_section_extraction(
            doc,
            {b["block_id"] for b in _decode_user_envelope(call["messages"][1]["content"])["blocks"]},
        )
    )
    structurer = V2KnowledgeStructurer(
        model,
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )
    extracted = await structurer.extract(
        doc,
        source_revision_id="rev_001",
        workspace_id="ws_1",
        manifest_fingerprint=manifest_v1.manifest_fingerprint,
    )

    store = InMemoryExtractionCheckpointStore()
    for section in extracted.section_results[:2]:
        await store.save_completed_section(
            job_id="job_iso",
            workspace_id="ws_1",
            user_id="user_1",
            source_revision_id="rev_001",
            manifest_fingerprint=manifest_v1.manifest_fingerprint,
            total_batches=len(batches),
            section_result=section,
        )

    # Matching revision + manifest + planned batches reuses 0 & 1.
    matched = await store.load_reusable_sections(
        job_id="job_iso",
        workspace_id="ws_1",
        user_id="user_1",
        source_revision_id="rev_001",
        manifest_fingerprint=manifest_v1.manifest_fingerprint,
        planned_batches=batches,
    )
    assert sorted(matched) == [0, 1]

    # Revision bump completely ignores old checkpoints.
    assert (
        await store.load_reusable_sections(
            job_id="job_iso",
            workspace_id="ws_1",
            user_id="user_1",
            source_revision_id="rev_002",
            manifest_fingerprint=manifest_rev2.manifest_fingerprint,
            planned_batches=batches,
        )
        == {}
    )

    # Manifest bump (new prompt version) completely ignores old checkpoints.
    assert (
        await store.load_reusable_sections(
            job_id="job_iso",
            workspace_id="ws_1",
            user_id="user_1",
            source_revision_id="rev_001",
            manifest_fingerprint=manifest_v2_prompt.manifest_fingerprint,
            planned_batches=batches,
        )
        == {}
    )

    # Different workspace or user cannot access another tenant's checkpoint.
    assert (
        await store.load_reusable_sections(
            job_id="job_iso",
            workspace_id="ws_other",
            user_id="user_1",
            source_revision_id="rev_001",
            manifest_fingerprint=manifest_v1.manifest_fingerprint,
        )
        == {}
    )
    assert (
        await store.load_reusable_sections(
            job_id="job_iso",
            workspace_id="ws_1",
            user_id="user_other",
            source_revision_id="rev_001",
            manifest_fingerprint=manifest_v1.manifest_fingerprint,
        )
        == {}
    )

    # Planned batch block_ids mismatch excludes only the mismatched batch.
    state = await store.load_state(
        job_id="job_iso",
        workspace_id="ws_1",
        user_id="user_1",
    )
    altered_batch_0 = batches[0].model_copy(update={"block_ids": ["altered_block_id"]})
    partial_reusable = reusable_cached_sections(
        state,
        source_revision_id="rev_001",
        manifest_fingerprint=manifest_v1.manifest_fingerprint,
        planned_batches=[altered_batch_0, batches[1], batches[2]],
    )
    assert list(partial_reusable.keys()) == [1]

    # Saving under a bumped revision resets stale batches rather than mixing revisions.
    rev2_section_2 = extracted.section_results[2].model_copy(
        update={"resolved_candidates": [], "rejected_candidates": [], "raw_assertion_count": 0}
    )
    rolled_state = await store.save_completed_section(
        job_id="job_iso",
        workspace_id="ws_1",
        user_id="user_1",
        source_revision_id="rev_002",
        manifest_fingerprint=manifest_rev2.manifest_fingerprint,
        total_batches=len(batches),
        section_result=rev2_section_2,
    )
    assert list(rolled_state.completed_batches.keys()) == [2]
    assert rolled_state.source_revision_id == "rev_002"


@pytest.mark.asyncio
async def test_failure_log_is_bounded_and_preserves_completed_sections() -> None:
    store = InMemoryExtractionCheckpointStore()
    t0 = datetime(2026, 12, 14, 13, 20, 0, tzinfo=UTC)
    fp = "c" * 64

    section_0 = SectionExtractionResult(
        batch_index=0,
        section_title="Intro",
        summary="Intro summary",
        block_ids=["blk_0"],
        resolved_candidates=[],
        rejected_candidates=[],
        raw_assertion_count=0,
    )
    await store.save_completed_section(
        job_id="job_fail",
        workspace_id="ws_1",
        user_id="user_1",
        source_revision_id="rev_001",
        manifest_fingerprint=fp,
        total_batches=3,
        section_result=section_0,
        completed_at=t0,
    )

    state: ExtractionCheckpointState | None = None
    for idx in range(25):
        state = await store.record_failure(
            job_id="job_fail",
            workspace_id="ws_1",
            user_id="user_1",
            source_revision_id="rev_001",
            manifest_fingerprint=fp,
            failure=CheckpointFailureRecord(
                stage="extract_section",
                batch_index=1,
                error_code=f"TRANSIENT_{idx:02d}",
                message=f"Transient failure #{idx}",
                retryable=True,
                occurred_at=t0 + timedelta(seconds=idx + 1),
            ),
            status="in_progress",
        )

    assert state is not None
    assert len(state.failures) == MAX_CHECKPOINT_FAILURES == 20
    assert [f.error_code for f in state.failures] == [
        f"TRANSIENT_{idx:02d}" for idx in range(5, 25)
    ]
    assert list(state.completed_batches.keys()) == [0]
    assert state.status == "in_progress"

    # Model rejects unbounded failure history (> MAX_CHECKPOINT_FAILURES) directly.
    with pytest.raises(ValidationError):
        ExtractionCheckpointState(
            source_revision_id="rev_001",
            manifest_fingerprint=fp,
            total_batches=1,
            completed_batches={},
            failures=[
                CheckpointFailureRecord(
                    stage="extract_section",
                    batch_index=0,
                    error_code=f"ERR_{i}",
                    message="fail",
                    occurred_at=t0,
                )
                for i in range(MAX_CHECKPOINT_FAILURES + 1)
            ],
            status="failed",
            updated_at=t0,
        )

    # Model rejects mismatched batch_index / key or out-of-range batch key.
    entry = SectionCheckpointEntry(
        batch_index=0,
        block_ids=["blk_0"],
        section_result=section_0,
        completed_at=t0,
    )
    with pytest.raises(ValidationError):
        ExtractionCheckpointState(
            source_revision_id="rev_001",
            manifest_fingerprint=fp,
            total_batches=2,
            completed_batches={1: entry},
            failures=[],
            status="in_progress",
            updated_at=t0,
        )


@pytest.mark.asyncio
async def test_postgres_job_checkpoint_store_sql_scoping_and_round_trip() -> None:
    conn = _FakeAsyncpgConnection()
    store = PostgresJobCheckpointStore(conn=conn)

    job_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    rev_1 = uuid.uuid4()
    rev_2 = uuid.uuid4()

    conn.seed_job(job_id=job_id, workspace_id=workspace_id, user_id=user_id)

    doc, tok, batches, tight_window = _build_multi_section_fixture(
        source_revision_id=str(rev_1),
        workspace_id=str(workspace_id),
    )
    manifest_1 = _build_manifest(
        source_revision_id=str(rev_1),
        source_text=doc.source_text,
        prompt_version="2.0.0",
    )
    manifest_2 = _build_manifest(
        source_revision_id=str(rev_2),
        source_text=doc.source_text,
        prompt_version="2.0.0",
    )

    model = _RecordingChatModel(
        lambda call: _canned_section_extraction(
            doc,
            {b["block_id"] for b in _decode_user_envelope(call["messages"][1]["content"])["blocks"]},
        )
    )
    structurer = V2KnowledgeStructurer(
        model,
        context_window_tokens=tight_window,
        reserved_output_tokens=256,
        tokenizer=tok,
    )
    extracted = await structurer.extract(
        doc,
        source_revision_id=str(rev_1),
        workspace_id=str(workspace_id),
        manifest_fingerprint=manifest_1.manifest_fingerprint,
    )

    t0 = datetime(2026, 12, 14, 13, 25, 0, tzinfo=UTC)
    saved_0 = await store.save_completed_section(
        job_id=job_id,
        workspace_id=workspace_id,
        user_id=user_id,
        source_revision_id=str(rev_1),
        manifest_fingerprint=manifest_1.manifest_fingerprint,
        total_batches=len(batches),
        section_result=extracted.section_results[0],
        completed_at=t0,
    )
    assert saved_0.status == "in_progress"

    update_queries = [
        (sql, args)
        for sql, args in conn.executed_queries
        if "UPDATE knowledge_jobs" in sql
    ]
    assert len(update_queries) == 1
    sql, args = update_queries[0]
    assert "SET checkpoint_json = $4::jsonb" in sql
    assert "source_revision_id = $5" in sql
    assert "manifest_fingerprint = $6" in sql
    assert "WHERE id = $1 AND workspace_id = $2 AND user_id = $3" in sql
    assert args[0] == job_id
    assert args[1] == workspace_id
    assert args[2] == user_id
    assert json.loads(args[3])["completed_batches"]["0"]["batch_index"] == 0
    assert args[4] == rev_1
    assert args[5] == manifest_1.manifest_fingerprint
    assert args[6] == t0

    # Record failure on batch 1 while keeping batch 0 intact.
    failed = await store.record_failure(
        job_id=job_id,
        workspace_id=workspace_id,
        user_id=user_id,
        source_revision_id=str(rev_1),
        manifest_fingerprint=manifest_1.manifest_fingerprint,
        failure=CheckpointFailureRecord(
            stage="extract_section",
            batch_index=1,
            error_code="TIMEOUT",
            message="Timed out",
            retryable=True,
            occurred_at=t0 + timedelta(seconds=2),
        ),
    )
    assert failed.status == "failed"
    assert list(failed.completed_batches.keys()) == [0]

    # SELECT round-trip reuses batch 0 for matching revision & manifest.
    reusable = await store.load_reusable_sections(
        job_id=job_id,
        workspace_id=workspace_id,
        user_id=user_id,
        source_revision_id=str(rev_1),
        manifest_fingerprint=manifest_1.manifest_fingerprint,
        planned_batches=batches,
    )
    assert list(reusable.keys()) == [0]
    assert reusable[0].resolved_candidates[0].assertion.assertion_id == (
        extracted.section_results[0].resolved_candidates[0].assertion.assertion_id
    )

    # Stale revision returns empty reusable sections.
    assert (
        await store.load_reusable_sections(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_revision_id=str(rev_2),
            manifest_fingerprint=manifest_2.manifest_fingerprint,
            planned_batches=batches,
        )
        == {}
    )

    # Wrong user/tenant cannot load or mutate another user's job checkpoint.
    assert (
        await store.load_state(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=other_user_id,
        )
        is None
    )
    with pytest.raises(LookupError, match="knowledge_jobs row not found"):
        await store.save_completed_section(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=other_user_id,
            source_revision_id=str(rev_1),
            manifest_fingerprint=manifest_1.manifest_fingerprint,
            total_batches=len(batches),
            section_result=extracted.section_results[1],
            completed_at=t0,
        )
