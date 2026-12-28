"""Facade repository for v2 source revisions, blocks, assertions, evidence, and index builds.

Internal implementations live in focused collaborator modules under
``wikime_db.repositories._evidence``. All public signatures, return shapes,
exception types, and legacy re-exports are preserved for compatibility.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, NoReturn

import asyncpg

from wikime_db.repositories._base import in_tx as _in_tx
from wikime_db.repositories._evidence.activation import BuildActivationRepository
from wikime_db.repositories._evidence.assertions import AssertionsEvidenceRepository
from wikime_db.repositories._evidence.backfill import LegacyBackfillRepository
from wikime_db.repositories._evidence.builds import IndexBuildsRepository
from wikime_db.repositories._evidence.errors import (
    BUILD_STATE_TRANSITIONS,
    ImmutableSourceRevisionError,
    InvalidBuildTransitionError,
    KnowledgeRevisionConflictError,
    UnsafeBuildRollbackError,
)
from wikime_db.repositories._evidence.retention import SourceRetentionRepository
from wikime_db.repositories._evidence.retrieval import EvidenceRetrievalRepository
from wikime_db.repositories._evidence.sources import SourceRevisionsRepository
from wikime_db.repositories._evidence.sql import (
    _LEGACY_BACKFILL_UUID_NAMESPACE,
    _build_relaxed_or_query_text,
)
from wikime_db.repositories._evidence.verification import EvidenceVerificationRepository

__all__ = [
    "BUILD_STATE_TRANSITIONS",
    "_LEGACY_BACKFILL_UUID_NAMESPACE",
    "ImmutableSourceRevisionError",
    "InvalidBuildTransitionError",
    "KnowledgeEvidenceRepository",
    "KnowledgeRevisionConflictError",
    "UnsafeBuildRollbackError",
    "_build_relaxed_or_query_text",
    "_in_tx",
]


class KnowledgeEvidenceRepository:
    """Authoritative tenant-scoped facade for v2 source evidence and index builds."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool
        self._sources = SourceRevisionsRepository(pool)
        self._assertions = AssertionsEvidenceRepository(pool)
        self._builds = IndexBuildsRepository(pool)
        self._activation = BuildActivationRepository(pool, assertions=self._assertions)
        self._retention = SourceRetentionRepository(pool, sources=self._sources)
        self._retrieval = EvidenceRetrievalRepository(pool)
        self._verification = EvidenceVerificationRepository(pool)
        self._backfill = LegacyBackfillRepository(pool)

    async def create_source_revision(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, source_kind: str, exact_text: str, exact_sha256: str, approx_fingerprint: str | None=None, ingest_id: uuid.UUID | str | None=None, predecessor_revision_id: uuid.UUID | str | None=None, provenance_quality: str='exact_original', metadata: Mapping[str, Any] | None=None, ingested_at: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Insert a new immutable knowledge_source_revisions row."""
        return await self._sources.create_source_revision(workspace_id=workspace_id, user_id=user_id, source_kind=source_kind, exact_text=exact_text, exact_sha256=exact_sha256, approx_fingerprint=approx_fingerprint, ingest_id=ingest_id, predecessor_revision_id=predecessor_revision_id, provenance_quality=provenance_quality, metadata=metadata, ingested_at=ingested_at, conn=conn)

    async def create_user_correction_revision(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, ingest_id: uuid.UUID | str | None=None, correction_text: str, predecessor_revision_id: uuid.UUID | str | None=None, supersedes_assertion_ids: Sequence[uuid.UUID | str]=(), metadata: Mapping[str, Any] | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Insert an immutable user-correction revision and an initial plain knowledge block."""
        return await self._sources.create_user_correction_revision(workspace_id=workspace_id, user_id=user_id, ingest_id=ingest_id, correction_text=correction_text, predecessor_revision_id=predecessor_revision_id, supersedes_assertion_ids=supersedes_assertion_ids, metadata=metadata, now=now, conn=conn)

    async def update_source_revision_payload(self, *args: Any, **kwargs: Any) -> NoReturn:
        """Strictly reject any attempt to mutate an existing source revision payload."""
        return await self._sources.update_source_revision_payload(*args, **kwargs)

    async def mark_source_revision_deleted(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, deleted_at: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Soft-delete a source revision scoped to (workspace_id, user_id) and bump knowledge_revision."""
        return await self._sources.mark_source_revision_deleted(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, deleted_at=deleted_at, conn=conn)

    async def get_source_revision(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, include_deleted: bool=False, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Fetch a source revision strictly scoped to (workspace_id, user_id)."""
        return await self._sources.get_source_revision(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, include_deleted=include_deleted, conn=conn)

    async def get_source_snippet(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, char_start: int, char_end: int, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Return an exact snippet slice and metadata after ownership and deletion checks."""
        return await self._sources.get_source_snippet(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, char_start=char_start, char_end=char_end, conn=conn)

    async def insert_blocks(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, blocks: Sequence[Mapping[str, Any]], now: datetime | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Insert structural knowledge_blocks for an active tenant-owned source revision."""
        return await self._assertions.insert_blocks(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, blocks=blocks, now=now, conn=conn)

    async def list_blocks(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """List blocks for a non-deleted source revision strictly scoped to tenant."""
        return await self._assertions.list_blocks(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def create_assertion(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, assertion_kind: str, assertion_text: str, manifest_fingerprint: str, subject: str | None=None, relation: str | None=None, value: str | None=None, polarity: str='affirmative', conditions: Sequence[Any]=(), quantities_and_units: Sequence[Any]=(), attribution: str | None=None, explicit_time: str | None=None, verification_status: str='PENDING', verification_issues: Sequence[Any]=(), manifest_json: Mapping[str, Any] | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Create a structured assertion backed by an active source revision."""
        return await self._assertions.create_assertion(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, assertion_kind=assertion_kind, assertion_text=assertion_text, manifest_fingerprint=manifest_fingerprint, subject=subject, relation=relation, value=value, polarity=polarity, conditions=conditions, quantities_and_units=quantities_and_units, attribution=attribution, explicit_time=explicit_time, verification_status=verification_status, verification_issues=verification_issues, manifest_json=manifest_json, now=now, conn=conn)

    async def add_assertion_evidence(self, *, assertion_id: uuid.UUID | str, source_revision_id: uuid.UUID | str, block_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, char_start: int, char_end: int, quotation: str, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Attach an exact character span in a block & source revision to an assertion."""
        return await self._assertions.add_assertion_evidence(assertion_id=assertion_id, source_revision_id=source_revision_id, block_id=block_id, workspace_id=workspace_id, user_id=user_id, char_start=char_start, char_end=char_end, quotation=quotation, now=now, conn=conn)

    async def get_assertion(self, *, assertion_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, include_deleted: bool=False, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Fetch an assertion strictly scoped to (workspace_id, user_id)."""
        return await self._assertions.get_assertion(assertion_id=assertion_id, workspace_id=workspace_id, user_id=user_id, include_deleted=include_deleted, conn=conn)

    async def get_assertions_by_ids(self, *, assertion_ids: Sequence[uuid.UUID | str], workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, include_deleted: bool=False, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Fetch assertions by IDs strictly scoped to (workspace_id, user_id), preserving order."""
        return await self._assertions.get_assertions_by_ids(assertion_ids=assertion_ids, workspace_id=workspace_id, user_id=user_id, include_deleted=include_deleted, conn=conn)

    async def list_assertions_for_source_revision(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, limit: int=20, offset: int=0, verification_statuses: Sequence[str] | None=None, include_deleted: bool=False, conn: asyncpg.Connection | None=None) -> tuple[list[dict[str, Any]], int]:
        """List paginated assertions for a source revision with attached evidence excerpts."""
        return await self._assertions.list_assertions_for_source_revision(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, limit=limit, offset=offset, verification_statuses=verification_statuses, include_deleted=include_deleted, conn=conn)

    async def verify_supersedes_targets(self, *, assertion_ids: Sequence[uuid.UUID | str], workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, allowed_source_revision_ids: Sequence[uuid.UUID | str] | None=None, allowed_item_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Verify target assertions exist, are non-deleted, and belong to tenant and resource scope."""
        return await self._assertions.verify_supersedes_targets(assertion_ids=assertion_ids, workspace_id=workspace_id, user_id=user_id, allowed_source_revision_ids=allowed_source_revision_ids, allowed_item_id=allowed_item_id, conn=conn)

    async def list_evidence_for_assertion(self, *, assertion_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, include_deleted: bool=False, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """List evidence spans for an assertion strictly scoped to (workspace_id, user_id)."""
        return await self._assertions.list_evidence_for_assertion(assertion_id=assertion_id, workspace_id=workspace_id, user_id=user_id, include_deleted=include_deleted, conn=conn)

    async def create_assertion_relationship(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, incoming_assertion_id: uuid.UUID | str, existing_assertion_id: uuid.UUID | str, relationship_type: str, evidence_assertion_ids: Sequence[uuid.UUID | str]=(), explanation: str='', requires_resolution: bool=False, resolution_status: str='PENDING', resolution_action: str | None=None, decision_actor_id: uuid.UUID | str | None=None, decision_at: datetime | None=None, decision_revision: int | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Record an assertion-level conflict, overlap, or supersession relationship."""
        return await self._assertions.create_assertion_relationship(workspace_id=workspace_id, user_id=user_id, incoming_assertion_id=incoming_assertion_id, existing_assertion_id=existing_assertion_id, relationship_type=relationship_type, evidence_assertion_ids=evidence_assertion_ids, explanation=explanation, requires_resolution=requires_resolution, resolution_status=resolution_status, resolution_action=resolution_action, decision_actor_id=decision_actor_id, decision_at=decision_at, decision_revision=decision_revision, now=now, conn=conn)

    async def record_memory_version_sources(self, *, item_version_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, sources: Sequence[Mapping[str, Any]], now: datetime | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Link an item_version to one or more tenant-scoped knowledge_source_revisions."""
        return await self._assertions.record_memory_version_sources(item_version_id=item_version_id, workspace_id=workspace_id, user_id=user_id, sources=sources, now=now, conn=conn)

    async def record_memory_version_assertions(self, *, item_version_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, assertions: Sequence[Mapping[str, Any]], now: datetime | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Record INCLUDED/SUPERSEDED/EXCLUDED assertion membership on an item_version."""
        return await self._assertions.record_memory_version_assertions(item_version_id=item_version_id, workspace_id=workspace_id, user_id=user_id, assertions=assertions, now=now, conn=conn)

    async def list_memory_version_assertions(self, *, item_version_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """List assertion membership rows for an item_version scoped to tenant."""
        return await self._assertions.list_memory_version_assertions(item_version_id=item_version_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def replace_single_assertion(self, *, previous_item_version_id: uuid.UUID | str, new_item_version_id: uuid.UUID | str, replaced_assertion_id: uuid.UUID | str, replacement_assertion_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, relationship_id: uuid.UUID | str | None=None, explanation: str='', decision_actor_id: uuid.UUID | str | None=None, decision_at: datetime | None=None, decision_revision: int | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Supersede one assertion on a new version while preserving all unrelated assertions."""
        return await self._assertions.replace_single_assertion(previous_item_version_id=previous_item_version_id, new_item_version_id=new_item_version_id, replaced_assertion_id=replaced_assertion_id, replacement_assertion_id=replacement_assertion_id, workspace_id=workspace_id, user_id=user_id, relationship_id=relationship_id, explanation=explanation, decision_actor_id=decision_actor_id, decision_at=decision_at, decision_revision=decision_revision, now=now, conn=conn)

    async def create_index_build(self, *, item_id: uuid.UUID | str, item_version_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, manifest_fingerprint: str, manifest_json: Mapping[str, Any] | None=None, expected_summary_count: int=0, expected_chunk_count: int=0, expected_identifier_count: int=0, embedding_fingerprint: str | None=None, generation_label: str | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Create a new knowledge_index_builds record starting in PENDING state."""
        return await self._builds.create_index_build(item_id=item_id, item_version_id=item_version_id, workspace_id=workspace_id, user_id=user_id, manifest_fingerprint=manifest_fingerprint, manifest_json=manifest_json, expected_summary_count=expected_summary_count, expected_chunk_count=expected_chunk_count, expected_identifier_count=expected_identifier_count, embedding_fingerprint=embedding_fingerprint, generation_label=generation_label, now=now, conn=conn)

    async def list_active_build_embedding_fingerprints(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Group the ACTIVE builds queryable by (workspace_id, user_id) by embedding fingerprint."""
        return await self._builds.list_active_build_embedding_fingerprints(workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def find_index_build_by_manifest(self, *, item_id: uuid.UUID | str, item_version_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, manifest_fingerprint: str, states: Sequence[str]=('PENDING', 'BUILDING', 'VALIDATED', 'ACTIVE'), conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Return the newest tenant-scoped build for a version + manifest fingerprint."""
        return await self._builds.find_index_build_by_manifest(item_id=item_id, item_version_id=item_version_id, workspace_id=workspace_id, user_id=user_id, manifest_fingerprint=manifest_fingerprint, states=states, conn=conn)

    async def get_active_index_build(self, *, item_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Return the ACTIVE build an item currently points to (tenant-scoped)."""
        return await self._builds.get_active_index_build(item_id=item_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def list_build_chunks(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Return every chunk row of a build ordered by chunk_index (tenant-scoped)."""
        return await self._builds.list_build_chunks(build_id=build_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def list_chunk_identifiers(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Return every identifier row of a build (tenant-scoped)."""
        return await self._builds.list_chunk_identifiers(build_id=build_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def get_item_version_summary(self, *, item_version_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> str:
        """Return the stored summary text of an item version (empty string if none)."""
        return await self._builds.get_item_version_summary(item_version_id=item_version_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def merge_build_manifest_section(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, section: str, patch: Mapping[str, Any], conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Shallow-merge ``patch`` into ``manifest_json[section]`` of a PENDING/BUILDING build."""
        return await self._builds.merge_build_manifest_section(build_id=build_id, workspace_id=workspace_id, user_id=user_id, section=section, patch=patch, conn=conn)

    async def get_index_build(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Fetch a single index build scoped to (workspace_id, user_id)."""
        return await self._builds.get_index_build(build_id=build_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def transition_build_state(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, to_state: str, failure_code: str | None=None, failure_message: str | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Transition a build along BUILD_STATE_TRANSITIONS strictly within tenant scope."""
        return await self._builds.transition_build_state(build_id=build_id, workspace_id=workspace_id, user_id=user_id, to_state=to_state, failure_code=failure_code, failure_message=failure_message, now=now, conn=conn)

    async def insert_build_chunks(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, chunks: Sequence[Mapping[str, Any]], now: datetime | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Insert build-scoped knowledge_chunks for a PENDING or BUILDING build."""
        return await self._builds.insert_build_chunks(build_id=build_id, workspace_id=workspace_id, user_id=user_id, chunks=chunks, now=now, conn=conn)

    async def insert_chunk_identifiers(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, identifiers: Sequence[Mapping[str, Any]], now: datetime | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Insert exact and case-folded identifiers for chunks of a PENDING/BUILDING build."""
        return await self._builds.insert_chunk_identifiers(build_id=build_id, workspace_id=workspace_id, user_id=user_id, identifiers=identifiers, now=now, conn=conn)

    async def list_active_chunks(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """List chunks belonging strictly to active builds of non-deleted items and sources."""
        return await self._builds.list_active_chunks(workspace_id=workspace_id, user_id=user_id, item_id=item_id, conn=conn)

    async def activate_build(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Atomically activate a VALIDATED build after verifying item/version/source integrity."""
        return await self._activation.activate_build(build_id=build_id, workspace_id=workspace_id, user_id=user_id, now=now, conn=conn)

    async def rollback_to_build(self, *, target_build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Safely roll back an item's active build pointer to an inactive VALIDATED build."""
        return await self._activation.rollback_to_build(target_build_id=target_build_id, workspace_id=workspace_id, user_id=user_id, now=now, conn=conn)

    async def _swap_active_build_pointer(self, *, db: asyncpg.Connection, target_build_id: uuid.UUID, item_id: uuid.UUID, workspace_id: uuid.UUID, user_id: uuid.UUID, ts: datetime) -> dict[str, Any]:
        """Demote any prior ACTIVE build for item_id, promote target build, and bump revisions."""
        return await self._activation._swap_active_build_pointer(db=db, target_build_id=target_build_id, item_id=item_id, workspace_id=workspace_id, user_id=user_id, ts=ts)

    async def get_workspace_knowledge_revision(self, *, workspace_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> int:
        """Return the current authoritative workspaces.knowledge_revision."""
        return await self._activation.get_workspace_knowledge_revision(workspace_id=workspace_id, conn=conn)

    async def atomic_activate_version_and_build(self, *, ingest_id: uuid.UUID | str, build_id: uuid.UUID | str, item_id: uuid.UUID | str, item_version_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, source_revision_id: uuid.UUID | str | None=None, expected_review_revision: int, expected_knowledge_revision: int, expected_prior_version_id: uuid.UUID | str | None=None, expected_prior_build_id: uuid.UUID | str | None=None, assertion_decisions: Sequence[Mapping[str, Any]]=(), superseded_item_ids: Sequence[uuid.UUID | str]=(), title: str | None=None, summary: str | None=None, normalized_content_hash: str | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Atomically verify revisions, swap active version/build pointers, and publish draft."""
        return await self._activation.atomic_activate_version_and_build(ingest_id=ingest_id, build_id=build_id, item_id=item_id, item_version_id=item_version_id, workspace_id=workspace_id, user_id=user_id, source_revision_id=source_revision_id, expected_review_revision=expected_review_revision, expected_knowledge_revision=expected_knowledge_revision, expected_prior_version_id=expected_prior_version_id, expected_prior_build_id=expected_prior_build_id, assertion_decisions=assertion_decisions, superseded_item_ids=superseded_item_ids, title=title, summary=summary, normalized_content_hash=normalized_content_hash, now=now, conn=conn)

    async def list_orphaned_or_superseded_builds(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, stale_before: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, list[dict[str, Any]]]:
        """List orphaned inactive builds, superseded builds, and active items for reconciliation."""
        return await self._builds.list_orphaned_or_superseded_builds(workspace_id=workspace_id, user_id=user_id, stale_before=stale_before, conn=conn)

    async def mark_build_failed(self, *, build_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, failure_code: str, failure_message: str, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Idempotently transition PENDING/BUILDING/VALIDATED build to FAILED."""
        return await self._builds.mark_build_failed(build_id=build_id, workspace_id=workspace_id, user_id=user_id, failure_code=failure_code, failure_message=failure_message, now=now, conn=conn)

    async def list_source_revision_references(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """List non-deleted memories and active drafts referencing a source revision."""
        return await self._retention.list_source_revision_references(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, conn=conn)

    async def delete_source_revision_everywhere(self, *, source_revision_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, deleted_at: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Atomically soft-delete a source revision and cascade revocations across memories, builds, and drafts."""
        return await self._retention.delete_source_revision_everywhere(source_revision_id=source_revision_id, workspace_id=workspace_id, user_id=user_id, deleted_at=deleted_at, conn=conn)

    async def revoke_memory_and_prune_unreferenced_sources(self, *, item_id: uuid.UUID | str, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, deleted_at: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Revoke an item and prune any source revisions no longer referenced by active items or drafts."""
        return await self._retention.revoke_memory_and_prune_unreferenced_sources(item_id=item_id, workspace_id=workspace_id, user_id=user_id, deleted_at=deleted_at, conn=conn)

    async def search_active_chunks_fts(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, query_text: str, limit: int=40, required_tags: Sequence[str] | None=None, generation_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Execute dual simple+english FTS (strict AND + relaxed OR) on active v2 chunks."""
        return await self._retrieval.search_active_chunks_fts(workspace_id=workspace_id, user_id=user_id, query_text=query_text, limit=limit, required_tags=required_tags, generation_id=generation_id, conn=conn)

    async def list_active_section_headings(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, limit: int=500, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Return distinct active section heading paths and source revisions for a tenant."""
        return await self._retrieval.list_active_section_headings(workspace_id=workspace_id, user_id=user_id, limit=limit, conn=conn)

    async def search_active_sections_by_heading(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, query_terms: Sequence[str], limit: int=30, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Search active v2 chunks whose heading path or contextual prefix matches query terms."""
        return await self._retrieval.search_active_sections_by_heading(workspace_id=workspace_id, user_id=user_id, query_terms=query_terms, limit=limit, conn=conn)

    async def fetch_section_blocks_and_chunks(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, build_id: uuid.UUID | str, source_revision_id: uuid.UUID | str, heading_path_prefix: Sequence[str]=(), conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Fetch ALL ordered blocks and chunks under a verified active section prefix."""
        return await self._retrieval.fetch_section_blocks_and_chunks(workspace_id=workspace_id, user_id=user_id, build_id=build_id, source_revision_id=source_revision_id, heading_path_prefix=heading_path_prefix, conn=conn)

    async def fetch_active_source_revision_text(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, source_revision_id: uuid.UUID | str, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Fetch immutable exact_text and active build metadata for a tenant-owned source revision."""
        return await self._retrieval.fetch_active_source_revision_text(workspace_id=workspace_id, user_id=user_id, source_revision_id=source_revision_id, conn=conn)

    async def search_exact_identifiers(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, terms: Sequence[str], limit: int=20, required_tags: Sequence[str] | None=None, generation_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Search exact and case-folded identifiers on active v2 chunks, preferring exact matches."""
        return await self._retrieval.search_exact_identifiers(workspace_id=workspace_id, user_id=user_id, terms=terms, limit=limit, required_tags=required_tags, generation_id=generation_id, conn=conn)

    async def fetch_chunks_by_ids(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, chunk_ids: Sequence[uuid.UUID | str], generation_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Batch-fetch tenant-scoped active chunks by ID (optionally scoped to a generation manifest)."""
        return await self._retrieval.fetch_chunks_by_ids(workspace_id=workspace_id, user_id=user_id, chunk_ids=chunk_ids, generation_id=generation_id, conn=conn)

    async def search_child_chunks_for_versions(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_version_ids: Sequence[uuid.UUID | str], query_text: str='', per_document_limit: int=8, build_ids: Sequence[uuid.UUID | str]=(), required_tags: Sequence[str] | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Fetch up to per_document_limit child chunks per nominated active document ranked by lexical signal."""
        return await self._retrieval.search_child_chunks_for_versions(workspace_id=workspace_id, user_id=user_id, item_version_ids=item_version_ids, query_text=query_text, per_document_limit=per_document_limit, build_ids=build_ids, required_tags=required_tags, conn=conn)

    async def verify_v2_chunks(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, chunk_ids: Sequence[uuid.UUID | str]=(), chunk_keys: Sequence[tuple[uuid.UUID | str, uuid.UUID | str, int]]=(), required_tags: Sequence[str] | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Authoritatively verify candidate chunks against active builds, current versions, and tenant scope."""
        return await self._retrieval.verify_v2_chunks(workspace_id=workspace_id, user_id=user_id, chunk_ids=chunk_ids, chunk_keys=chunk_keys, required_tags=required_tags, conn=conn)

    async def search_historical_assertions(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, query_text: str, terms: Sequence[str]=(), limit: int=20, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Explicitly query active, superseded, and historical assertions while excluding deleted sources/items."""
        return await self._retrieval.search_historical_assertions(workspace_id=workspace_id, user_id=user_id, query_text=query_text, terms=terms, limit=limit, conn=conn)

    async def fetch_neighbor_chunks(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, build_id: uuid.UUID | str, source_revision_id: uuid.UUID | str, target_indices: Sequence[int], conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Fetch same-build, same-revision neighbor chunks for active indexed items."""
        return await self._retrieval.fetch_neighbor_chunks(workspace_id=workspace_id, user_id=user_id, build_id=build_id, source_revision_id=source_revision_id, target_indices=target_indices, conn=conn)

    async def fetch_parent_blocks_for_chunks(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, source_revision_id: uuid.UUID | str, block_ids: Sequence[uuid.UUID | str], conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Fetch same-revision parent blocks and their ancestor header blocks for non-deleted sources."""
        return await self._retrieval.fetch_parent_blocks_for_chunks(workspace_id=workspace_id, user_id=user_id, source_revision_id=source_revision_id, block_ids=block_ids, conn=conn)

    async def fetch_chunk_assertions_and_conflicts(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_version_ids: Sequence[uuid.UUID | str], source_revision_ids: Sequence[uuid.UUID | str], conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """Fetch non-deleted assertions, span evidence, and KEEP_BOTH/contrary conflict metadata."""
        return await self._retrieval.fetch_chunk_assertions_and_conflicts(workspace_id=workspace_id, user_id=user_id, item_version_ids=item_version_ids, source_revision_ids=source_revision_ids, conn=conn)

    async def list_scoped_items_or_assertions_page(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, cursor: str | None=None, limit: int=50, conn: asyncpg.Connection | None=None) -> tuple[list[dict[str, Any]], str | None]:
        """Keyset-paginated enumeration over active indexed saved-knowledge assertions."""
        return await self._retrieval.list_scoped_items_or_assertions_page(workspace_id=workspace_id, user_id=user_id, cursor=cursor, limit=limit, conn=conn)

    async def recheck_evidence_revisions(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, evidence_refs: Sequence[Mapping[str, Any]], expected_knowledge_revision: int | None=None, generation_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Lock-free read-only pre-release check verifying evidence revisions against PostgreSQL."""
        return await self._verification.recheck_evidence_revisions(workspace_id=workspace_id, user_id=user_id, evidence_refs=evidence_refs, expected_knowledge_revision=expected_knowledge_revision, generation_id=generation_id, conn=conn)

    @staticmethod
    def _extract_span_intervals(source_spans: Sequence[Any]) -> list[tuple[int, int]]:
        return EvidenceVerificationRepository._extract_span_intervals(source_spans)

    async def get_evidence_inspection(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_id: uuid.UUID | str, evidence_id: uuid.UUID | str, version_id: uuid.UUID | str | None=None, source_revision_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Fetch tenant-scoped evidence details for a v2 knowledge chunk or legacy memory chunk."""
        return await self._verification.get_evidence_inspection(workspace_id=workspace_id, user_id=user_id, item_id=item_id, evidence_id=evidence_id, version_id=version_id, source_revision_id=source_revision_id, conn=conn)

    async def list_legacy_items_for_backfill(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, limit: int=500, after_item_id: uuid.UUID | str | None=None, conn: asyncpg.Connection | None=None) -> list[dict[str, Any]]:
        """List legacy INDEXED items without an active v2 build for backfill classification."""
        return await self._backfill.list_legacy_items_for_backfill(workspace_id=workspace_id, user_id=user_id, limit=limit, after_item_id=after_item_id, conn=conn)

    async def create_backfill_source_revision(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_id: uuid.UUID | str, item_version_id: uuid.UUID | str, ingest_id: uuid.UUID | str | None=None, source_kind: str, exact_text: str, exact_sha256: str, approx_fingerprint: str | None=None, provenance_quality: str='exact_original', metadata: Mapping[str, Any] | None=None, source_revision_id: uuid.UUID | str | None=None, ingested_at: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Insert or reuse an immutable backfill source revision without mutating title/summary."""
        return await self._backfill.create_backfill_source_revision(workspace_id=workspace_id, user_id=user_id, item_id=item_id, item_version_id=item_version_id, ingest_id=ingest_id, source_kind=source_kind, exact_text=exact_text, exact_sha256=exact_sha256, approx_fingerprint=approx_fingerprint, provenance_quality=provenance_quality, metadata=metadata, source_revision_id=source_revision_id, ingested_at=ingested_at, conn=conn)

    async def get_backfill_checkpoint(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_version_id: uuid.UUID | str, manifest_fingerprint: str, conn: asyncpg.Connection | None=None) -> dict[str, Any] | None:
        """Read backfill checkpoint state from item_versions.model_metadata."""
        return await self._backfill.get_backfill_checkpoint(workspace_id=workspace_id, user_id=user_id, item_version_id=item_version_id, manifest_fingerprint=manifest_fingerprint, conn=conn)

    async def save_backfill_checkpoint(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, item_id: uuid.UUID | str, item_version_id: uuid.UUID | str, manifest_fingerprint: str, source_revision_id: uuid.UUID | str | None, build_id: uuid.UUID | str | None, status: str, provenance_quality: str, action: str, details: Mapping[str, Any] | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Atomically persist backfill checkpoint in item_versions.model_metadata via jsonb_set."""
        return await self._backfill.save_backfill_checkpoint(workspace_id=workspace_id, user_id=user_id, item_id=item_id, item_version_id=item_version_id, manifest_fingerprint=manifest_fingerprint, source_revision_id=source_revision_id, build_id=build_id, status=status, provenance_quality=provenance_quality, action=action, details=details, now=now, conn=conn)

    async def rollback_build_safely(self, *, workspace_id: uuid.UUID | str, user_id: uuid.UUID | str, target_build_id: uuid.UUID | str, expected_manifest_fingerprint: str | None=None, now: datetime | None=None, conn: asyncpg.Connection | None=None) -> dict[str, Any]:
        """Verify manifest, deletion tombstones, and revision/correction safety before rolling back."""
        return await self._activation.rollback_build_safely(workspace_id=workspace_id, user_id=user_id, target_build_id=target_build_id, expected_manifest_fingerprint=expected_manifest_fingerprint, now=now, conn=conn)
