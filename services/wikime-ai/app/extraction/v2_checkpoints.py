"""Revision- and manifest-isolated section checkpointing for v2 knowledge extraction.

Implements Phase 4 Stage 4.2 task P04.S2.T4:
- Typed checkpoint DTOs (`CheckpointFailureRecord`, `SectionCheckpointEntry`,
  `ExtractionCheckpointState`) with strict schema validation and bounded
  failure history (`MAX_CHECKPOINT_FAILURES = 20`).
- `reusable_cached_sections` helper ensuring completed sections are ONLY reused
  when both `source_revision_id` and `manifest_fingerprint` (plus optional
  planned `block_ids`) match, preventing cross-revision or cross-manifest leaks.
- `ExtractionCheckpointStore` protocol with `InMemoryExtractionCheckpointStore`
  and `PostgresJobCheckpointStore` backed by `knowledge_jobs.checkpoint_json`,
  `knowledge_jobs.source_revision_id`, and `knowledge_jobs.manifest_fingerprint`
  scoped strictly by `(job_id, workspace_id, user_id)`.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

import asyncpg
from pydantic import ConfigDict, Field, model_validator
from wikime_db.contracts import (
    IdentifierStr,
    NonEmptyStr,
    StrictContractModel,
)
from wikime_db.repositories._base import as_uuid, decode_jsonb, utc_now

from app.extraction.v2_structurer import SectionExtractionBatch, SectionExtractionResult

MAX_CHECKPOINT_FAILURES: int = 20

CheckpointStatus = Literal["in_progress", "completed", "failed"]


def _validate_identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise ValueError(f"{field_name} must be non-empty and contain no whitespace.")
    return value


def _scope_key(
    job_id: uuid.UUID | str,
    workspace_id: uuid.UUID | str,
    user_id: uuid.UUID | str,
) -> tuple[str, str, str]:
    return (
        _validate_identifier(str(job_id), "job_id"),
        _validate_identifier(str(workspace_id), "workspace_id"),
        _validate_identifier(str(user_id), "user_id"),
    )


class CheckpointFailureRecord(StrictContractModel):
    """Typed, bounded failure entry captured when an extraction step fails."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage: NonEmptyStr
    batch_index: int | None = Field(default=None, ge=0)
    error_code: NonEmptyStr
    message: str
    retryable: bool = True
    occurred_at: datetime


class SectionCheckpointEntry(StrictContractModel):
    """Checkpointed section batch result keyed by batch index and exact block IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    batch_index: int = Field(ge=0)
    block_ids: list[IdentifierStr] = Field(min_length=1)
    section_result: SectionExtractionResult
    completed_at: datetime

    @model_validator(mode="after")
    def _validate_section_alignment(self) -> SectionCheckpointEntry:
        if self.section_result.batch_index != self.batch_index:
            raise ValueError(
                f"section_result.batch_index ({self.section_result.batch_index}) "
                f"must match batch_index ({self.batch_index})."
            )
        if list(self.section_result.block_ids) != list(self.block_ids):
            raise ValueError(
                "section_result.block_ids must match checkpoint entry block_ids."
            )
        return self


class ExtractionCheckpointState(StrictContractModel):
    """Durable checkpoint state bound to a single source revision and manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_revision_id: IdentifierStr
    manifest_fingerprint: IdentifierStr
    total_batches: int = Field(ge=0)
    completed_batches: dict[int, SectionCheckpointEntry] = Field(default_factory=dict)
    failures: list[CheckpointFailureRecord] = Field(
        default_factory=list,
        max_length=MAX_CHECKPOINT_FAILURES,
    )
    status: CheckpointStatus = "in_progress"
    updated_at: datetime

    @model_validator(mode="after")
    def _validate_completed_batches(self) -> ExtractionCheckpointState:
        for key, entry in self.completed_batches.items():
            if key < 0:
                raise ValueError(f"completed_batches key {key} must be >= 0.")
            if key != entry.batch_index:
                raise ValueError(
                    f"completed_batches key {key} must match entry.batch_index "
                    f"({entry.batch_index})."
                )
            if key >= self.total_batches:
                raise ValueError(
                    f"completed_batches key {key} must be < total_batches ({self.total_batches})."
                )
        return self


def _entry_matches_revision(
    entry: SectionCheckpointEntry,
    *,
    source_revision_id: str,
) -> bool:
    """Defense-in-depth check ensuring cached spans match the requested revision."""
    for candidate in entry.section_result.resolved_candidates:
        for span in candidate.resolved_spans:
            if span.source_revision_id != source_revision_id:
                return False
    return True


def reusable_cached_sections(
    state: ExtractionCheckpointState | None,
    *,
    source_revision_id: str,
    manifest_fingerprint: str,
    planned_batches: Sequence[SectionExtractionBatch] | None = None,
) -> dict[int, SectionExtractionResult]:
    """Return reusable section results ONLY when revision, manifest, and blocks match.

    Any checkpoint belonging to a different ``source_revision_id`` or
    ``manifest_fingerprint`` is completely ignored (returns ``{}``) so retries
    never mix revisions or manifests.
    """
    rev_id = _validate_identifier(source_revision_id, "source_revision_id")
    fp = _validate_identifier(manifest_fingerprint, "manifest_fingerprint")

    if state is None:
        return {}
    if state.source_revision_id != rev_id or state.manifest_fingerprint != fp:
        return {}

    if planned_batches is None:
        return {
            idx: entry.section_result
            for idx, entry in sorted(state.completed_batches.items())
            if _entry_matches_revision(entry, source_revision_id=rev_id)
        }

    reusable: dict[int, SectionExtractionResult] = {}
    for batch in planned_batches:
        entry = state.completed_batches.get(batch.batch_index)
        if entry is None:
            continue
        if list(entry.block_ids) != list(batch.block_ids):
            continue
        if not _entry_matches_revision(entry, source_revision_id=rev_id):
            continue
        reusable[batch.batch_index] = entry.section_result
    return reusable


def _apply_completed_section(
    existing: ExtractionCheckpointState | None,
    *,
    source_revision_id: str,
    manifest_fingerprint: str,
    total_batches: int,
    section_result: SectionExtractionResult,
    completed_at: datetime,
) -> ExtractionCheckpointState:
    """Idempotently upsert one completed section batch for matching revision/manifest."""
    rev_id = _validate_identifier(source_revision_id, "source_revision_id")
    fp = _validate_identifier(manifest_fingerprint, "manifest_fingerprint")
    if total_batches < 1:
        raise ValueError("total_batches must be >= 1 when saving a completed section.")
    if section_result.batch_index < 0 or section_result.batch_index >= total_batches:
        raise ValueError(
            f"section_result.batch_index ({section_result.batch_index}) must be in "
            f"[0, {total_batches})."
        )
    if not section_result.block_ids:
        raise ValueError("section_result.block_ids must be non-empty.")

    ts = utc_now(completed_at)
    same_provenance = (
        existing is not None
        and existing.source_revision_id == rev_id
        and existing.manifest_fingerprint == fp
    )
    completed_batches = dict(existing.completed_batches) if same_provenance else {}
    failures = list(existing.failures) if same_provenance else []

    # Drop any out-of-range cached entries if total_batches shrank unexpectedly.
    completed_batches = {
        idx: entry for idx, entry in completed_batches.items() if idx < total_batches
    }
    completed_batches[section_result.batch_index] = SectionCheckpointEntry(
        batch_index=section_result.batch_index,
        block_ids=list(section_result.block_ids),
        section_result=section_result,
        completed_at=ts,
    )
    status: CheckpointStatus = (
        "completed" if len(completed_batches) == total_batches else "in_progress"
    )
    return ExtractionCheckpointState(
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        total_batches=total_batches,
        completed_batches=completed_batches,
        failures=failures,
        status=status,
        updated_at=ts,
    )


def _apply_failure(
    existing: ExtractionCheckpointState | None,
    *,
    source_revision_id: str,
    manifest_fingerprint: str,
    failure: CheckpointFailureRecord,
    total_batches: int,
    status: Literal["in_progress", "failed"],
    max_failures: int,
) -> ExtractionCheckpointState:
    """Append a bounded failure record while preserving completed sections."""
    rev_id = _validate_identifier(source_revision_id, "source_revision_id")
    fp = _validate_identifier(manifest_fingerprint, "manifest_fingerprint")
    if max_failures < 1 or max_failures > MAX_CHECKPOINT_FAILURES:
        raise ValueError(
            f"max_failures must be between 1 and {MAX_CHECKPOINT_FAILURES}."
        )
    if total_batches < 0:
        raise ValueError("total_batches must be >= 0.")

    same_provenance = (
        existing is not None
        and existing.source_revision_id == rev_id
        and existing.manifest_fingerprint == fp
    )
    completed_batches = dict(existing.completed_batches) if same_provenance else {}
    effective_total = (
        max(existing.total_batches, total_batches) if same_provenance else total_batches
    )
    prior_failures = list(existing.failures) if same_provenance else []
    bounded_failures = [*prior_failures, failure][-max_failures:]

    return ExtractionCheckpointState(
        source_revision_id=rev_id,
        manifest_fingerprint=fp,
        total_batches=effective_total,
        completed_batches=completed_batches,
        failures=bounded_failures,
        status=status,
        updated_at=utc_now(failure.occurred_at),
    )


@runtime_checkable
class ExtractionCheckpointStore(Protocol):
    """Persistence contract for section-level extraction checkpoints."""

    async def load_state(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> ExtractionCheckpointState | None: ...

    async def load_reusable_sections(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        planned_batches: Sequence[SectionExtractionBatch] | None = None,
    ) -> dict[int, SectionExtractionResult]: ...

    async def save_completed_section(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        total_batches: int,
        section_result: SectionExtractionResult,
        completed_at: datetime | None = None,
    ) -> ExtractionCheckpointState: ...

    async def record_failure(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        failure: CheckpointFailureRecord,
        total_batches: int = 0,
        status: Literal["in_progress", "failed"] = "failed",
        max_failures: int = MAX_CHECKPOINT_FAILURES,
    ) -> ExtractionCheckpointState: ...


class InMemoryExtractionCheckpointStore:
    """In-memory tenant/job-scoped checkpoint store for tests and local runs."""

    def __init__(self) -> None:
        self._states: dict[tuple[str, str, str], ExtractionCheckpointState] = {}

    async def load_state(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> ExtractionCheckpointState | None:
        key = _scope_key(job_id, workspace_id, user_id)
        return self._states.get(key)

    async def load_reusable_sections(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        planned_batches: Sequence[SectionExtractionBatch] | None = None,
    ) -> dict[int, SectionExtractionResult]:
        state = await self.load_state(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        return reusable_cached_sections(
            state,
            source_revision_id=source_revision_id,
            manifest_fingerprint=manifest_fingerprint,
            planned_batches=planned_batches,
        )

    async def save_completed_section(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        total_batches: int,
        section_result: SectionExtractionResult,
        completed_at: datetime | None = None,
    ) -> ExtractionCheckpointState:
        key = _scope_key(job_id, workspace_id, user_id)
        next_state = _apply_completed_section(
            self._states.get(key),
            source_revision_id=source_revision_id,
            manifest_fingerprint=manifest_fingerprint,
            total_batches=total_batches,
            section_result=section_result,
            completed_at=utc_now(completed_at),
        )
        self._states[key] = next_state
        return next_state

    async def record_failure(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        failure: CheckpointFailureRecord,
        total_batches: int = 0,
        status: Literal["in_progress", "failed"] = "failed",
        max_failures: int = MAX_CHECKPOINT_FAILURES,
    ) -> ExtractionCheckpointState:
        key = _scope_key(job_id, workspace_id, user_id)
        next_state = _apply_failure(
            self._states.get(key),
            source_revision_id=source_revision_id,
            manifest_fingerprint=manifest_fingerprint,
            failure=failure,
            total_batches=total_batches,
            status=status,
            max_failures=max_failures,
        )
        self._states[key] = next_state
        return next_state


def _decode_row_checkpoint(row: Any) -> ExtractionCheckpointState | None:
    row_map = dict(row)
    payload = decode_jsonb(row_map.get("checkpoint_json"), default={})
    if not payload:
        return None
    state = ExtractionCheckpointState.model_validate(payload)
    col_rev = row_map.get("source_revision_id")
    col_fp = row_map.get("manifest_fingerprint")
    if col_rev is not None and str(col_rev) != state.source_revision_id:
        return None
    if col_fp is not None and str(col_fp) != state.manifest_fingerprint:
        return None
    return state


class PostgresJobCheckpointStore:
    """PostgreSQL checkpoint store persisting state into ``knowledge_jobs``.

    Safely scopes all reads and writes by ``(id = job_id, workspace_id, user_id)``
    and keeps ``checkpoint_json``, ``source_revision_id``, and
    ``manifest_fingerprint`` synchronized in one row update.
    """

    def __init__(
        self,
        pool: asyncpg.Pool | None = None,
        *,
        conn: asyncpg.Connection | None = None,
    ) -> None:
        self._pool = pool
        self._conn = conn

    @asynccontextmanager
    async def _borrow(
        self,
        conn: asyncpg.Connection | None,
        *,
        for_write: bool,
    ) -> AsyncIterator[asyncpg.Connection]:
        explicit = conn if conn is not None else self._conn
        if explicit is not None:
            yield explicit
            return
        if self._pool is None:
            raise ValueError("Either pool or conn must be provided.")
        async with self._pool.acquire() as acquired:
            if for_write:
                async with acquired.transaction():
                    yield acquired
            else:
                yield acquired

    async def load_state(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> ExtractionCheckpointState | None:
        job_uuid = as_uuid(job_id)
        ws_uuid = as_uuid(workspace_id)
        usr_uuid = as_uuid(user_id)
        async with self._borrow(conn, for_write=False) as db:
            row = await db.fetchrow(
                """
                SELECT checkpoint_json, source_revision_id, manifest_fingerprint
                FROM knowledge_jobs
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                job_uuid,
                ws_uuid,
                usr_uuid,
            )
            if row is None:
                return None
            return _decode_row_checkpoint(row)

    async def load_reusable_sections(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        planned_batches: Sequence[SectionExtractionBatch] | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[int, SectionExtractionResult]:
        rev_str = str(as_uuid(source_revision_id))
        state = await self.load_state(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=user_id,
            conn=conn,
        )
        return reusable_cached_sections(
            state,
            source_revision_id=rev_str,
            manifest_fingerprint=manifest_fingerprint,
            planned_batches=planned_batches,
        )

    async def _persist_transition(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        conn: asyncpg.Connection | None,
        transition: Any,
    ) -> ExtractionCheckpointState:
        job_uuid = as_uuid(job_id)
        ws_uuid = as_uuid(workspace_id)
        usr_uuid = as_uuid(user_id)
        rev_uuid = as_uuid(source_revision_id)
        rev_str = str(rev_uuid)
        fp = _validate_identifier(manifest_fingerprint, "manifest_fingerprint")

        async with self._borrow(conn, for_write=True) as db:
            row = await db.fetchrow(
                """
                SELECT checkpoint_json, source_revision_id, manifest_fingerprint
                FROM knowledge_jobs
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                job_uuid,
                ws_uuid,
                usr_uuid,
            )
            if row is None:
                raise LookupError(
                    f"knowledge_jobs row not found for job_id={job_uuid}, "
                    f"workspace_id={ws_uuid}, user_id={usr_uuid}."
                )

            existing = _decode_row_checkpoint(row)
            next_state = transition(existing, rev_str, fp)
            updated = await db.fetchrow(
                """
                UPDATE knowledge_jobs
                SET checkpoint_json = $4::jsonb,
                    source_revision_id = $5,
                    manifest_fingerprint = $6,
                    updated_at = $7
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                RETURNING id;
                """,
                job_uuid,
                ws_uuid,
                usr_uuid,
                next_state.model_dump_json(),
                rev_uuid,
                fp,
                next_state.updated_at,
            )
            if updated is None:
                raise LookupError(
                    f"knowledge_jobs update failed for job_id={job_uuid}, "
                    f"workspace_id={ws_uuid}, user_id={usr_uuid}."
                )
            return next_state

    async def save_completed_section(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        total_batches: int,
        section_result: SectionExtractionResult,
        completed_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> ExtractionCheckpointState:
        ts = utc_now(completed_at)
        return await self._persist_transition(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_revision_id=source_revision_id,
            manifest_fingerprint=manifest_fingerprint,
            conn=conn,
            transition=lambda existing, rev_str, fp: _apply_completed_section(
                existing,
                source_revision_id=rev_str,
                manifest_fingerprint=fp,
                total_batches=total_batches,
                section_result=section_result,
                completed_at=ts,
            ),
        )

    async def record_failure(
        self,
        *,
        job_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: str,
        manifest_fingerprint: str,
        failure: CheckpointFailureRecord,
        total_batches: int = 0,
        status: Literal["in_progress", "failed"] = "failed",
        max_failures: int = MAX_CHECKPOINT_FAILURES,
        conn: asyncpg.Connection | None = None,
    ) -> ExtractionCheckpointState:
        return await self._persist_transition(
            job_id=job_id,
            workspace_id=workspace_id,
            user_id=user_id,
            source_revision_id=source_revision_id,
            manifest_fingerprint=manifest_fingerprint,
            conn=conn,
            transition=lambda existing, rev_str, fp: _apply_failure(
                existing,
                source_revision_id=rev_str,
                manifest_fingerprint=fp,
                failure=failure,
                total_batches=total_batches,
                status=status,
                max_failures=max_failures,
            ),
        )


__all__ = [
    "MAX_CHECKPOINT_FAILURES",
    "CheckpointFailureRecord",
    "CheckpointStatus",
    "ExtractionCheckpointState",
    "ExtractionCheckpointStore",
    "InMemoryExtractionCheckpointStore",
    "PostgresJobCheckpointStore",
    "SectionCheckpointEntry",
    "reusable_cached_sections",
]
