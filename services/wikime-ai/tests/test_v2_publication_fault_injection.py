"""Comprehensive Stage 6.2 fault-injection & lock-free publication tests (P06.S2.T1-T4, P06.S2.GATE)."""

from __future__ import annotations

import math
import sys
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import ValidationError

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _p in (_SERVICE_ROOT, _TESTS_DIR, _WIKIME_DB_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.chunking.contextualizer import ArtifactSourceSpan, ManifestChunkArtifact
from app.publication import (
    BuildValidationError,
    V2BuildArtifactBuilder,
    V2PublicationCoordinator,
    V2PublicationRequest,
    V2PublicationResult,
    V2ReconciliationReport,
)
from conftest import cosine_similarity
from wikime_db.contracts import ProcessingManifest, compute_source_sha256
from wikime_db.repositories.evidence import (
    BUILD_STATE_TRANSITIONS,
    InvalidBuildTransitionError,
)
from wikime_db.vector_store import (
    WIKIME_POINT_NAMESPACE,
    VectorPoint,
    VectorSearchHit,
)

TEST_DIM = 8


class FakeRevisionConflictError(RuntimeError):
    """Duck-typed KnowledgeRevisionConflictError matching .field_name/.expected/.actual."""

    def __init__(
        self,
        message: str,
        *,
        field_name: str,
        expected: Any,
        actual: Any,
    ) -> None:
        super().__init__(message)
        self.field_name = field_name
        self.expected = expected
        self.actual = actual


class LockAwareEmbeddingModel:
    """Deterministic embedding model recording lock_held state on every embed_texts call."""

    def __init__(self, lock_tracker: LockTracker, *, dimension: int = TEST_DIM) -> None:
        self._lock_tracker = lock_tracker
        self.dimension = dimension
        self.calls: list[dict[str, Any]] = []
        self.lock_held_during_calls: list[bool] = []
        self.fail_with: Exception | None = None

    def _vector_for_text(self, text: str) -> list[float]:
        vec = [0.0] * self.dimension
        digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
        for i in range(self.dimension):
            vec[i] = ((digest[i % len(digest)] % 200) + 1) / 200.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        self.lock_held_during_calls.append(self._lock_tracker.lock_held)
        self.calls.append(
            {
                "texts": list(texts),
                "input_type": input_type,
                "model": model,
            }
        )
        if self.fail_with is not None:
            exc = self.fail_with
            self.fail_with = None
            raise exc
        return [self._vector_for_text(t) for t in texts]


class LockTracker:
    """Tracks advisory-lock acquisition, active lock state, commits, and rollbacks."""

    def __init__(self) -> None:
        self.lock_held: bool = False
        self.acquisitions: int = 0
        self.commits: int = 0
        self.rollbacks: int = 0
        self.fail_before_activation: Exception | None = None

    @asynccontextmanager
    async def tx(self) -> AsyncIterator[str]:
        if self.lock_held:
            raise AssertionError("Nested advisory lock acquisition is forbidden.")
        self.lock_held = True
        self.acquisitions += 1
        try:
            if self.fail_before_activation is not None:
                exc = self.fail_before_activation
                self.fail_before_activation = None
                raise exc
            yield "tx-conn"
            self.commits += 1
        except Exception:
            self.rollbacks += 1
            raise
        finally:
            self.lock_held = False


class InMemoryStage62EvidenceRepo:
    """In-memory Stage 6.2 evidence & build repository supporting atomic activation & drift checks."""

    def __init__(self, lock_tracker: LockTracker) -> None:
        self._lock_tracker = lock_tracker
        self.workspace_knowledge_revision: dict[uuid.UUID, int] = {}
        self.items: dict[uuid.UUID, dict[str, Any]] = {}
        self.versions: dict[uuid.UUID, dict[str, Any]] = {}
        self.builds: dict[uuid.UUID, dict[str, Any]] = {}
        self.chunks: dict[uuid.UUID, dict[str, Any]] = {}
        self.identifiers: list[dict[str, Any]] = []
        self.assertion_decisions_applied: list[dict[str, Any]] = []
        self.fail_on_insert_identifiers: Exception | None = None
        self.fail_on_atomic_activate: Exception | None = None
        self.drift_knowledge_revision_on_activate: int | None = None
        self.drift_prior_pointer_on_activate: tuple[uuid.UUID | None, uuid.UUID | None] | None = None
        self.mark_failed_lock_states: list[bool] = []

    def seed_active_item(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        item_id: uuid.UUID,
        version_id: uuid.UUID,
        build_id: uuid.UUID,
        source_revision_id: uuid.UUID,
        knowledge_revision: int = 1,
        review_revision: int = 1,
        title: str = "Prior Active Title",
        summary: str = "Prior Active Summary",
    ) -> None:
        now = datetime.now(UTC)
        self.workspace_knowledge_revision[workspace_id] = knowledge_revision
        self.items[item_id] = {
            "id": item_id,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "current_version_id": version_id,
            "active_knowledge_build_id": build_id,
            "lifecycle_status": "INDEXED",
            "title": title,
            "summary": summary,
            "knowledge_revision": knowledge_revision,
            "review_revision": review_revision,
            "deleted_at": None,
        }
        self.versions[version_id] = {
            "id": version_id,
            "item_id": item_id,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "source_revision_id": source_revision_id,
            "status": "INDEXED",
            "title": title,
            "summary": summary,
        }
        self.builds[build_id] = {
            "id": build_id,
            "item_id": item_id,
            "item_version_id": version_id,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "manifest_fingerprint": "0" * 64,
            "manifest_json": {},
            "expected_summary_count": 1,
            "expected_chunk_count": 1,
            "expected_identifier_count": 0,
            "state": "ACTIVE",
            "failure_code": None,
            "failure_message": None,
            "created_at": now,
            "validated_at": now,
            "activated_at": now,
            "failed_at": None,
            "updated_at": now,
        }
        cid = uuid.uuid4()
        self.chunks[cid] = {
            "id": cid,
            "build_id": build_id,
            "item_id": item_id,
            "item_version_id": version_id,
            "source_revision_id": source_revision_id,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "chunk_index": 0,
            "exact_text": "Prior active chunk text",
            "retrieval_text": "Prior active chunk text",
            "section_heading_path": [],
            "source_spans": [],
            "qdrant_point_id": uuid.uuid4(),
        }

    async def get_workspace_knowledge_revision(self, *, workspace_id: uuid.UUID | str) -> int:
        return int(self.workspace_knowledge_revision.get(uuid.UUID(str(workspace_id)), 0))

    async def find_index_build_by_manifest(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest_fingerprint: str,
        states: Sequence[str],
        conn: Any | None = None,
    ) -> dict[str, Any] | None:
        del conn
        iid = uuid.UUID(str(item_id))
        ver_id = uuid.UUID(str(item_version_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        state_set = set(states)
        matches = [
            b
            for b in self.builds.values()
            if b["item_id"] == iid
            and b["item_version_id"] == ver_id
            and b["workspace_id"] == ws_id
            and b["user_id"] == uid
            and b["manifest_fingerprint"] == manifest_fingerprint
            and b["state"] in state_set
        ]
        matches.sort(key=lambda b: b["created_at"], reverse=True)
        return dict(matches[0]) if matches else None

    async def create_index_build(
        self,
        *,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        manifest_fingerprint: str,
        manifest_json: Mapping[str, Any] | None = None,
        expected_summary_count: int = 0,
        expected_chunk_count: int = 0,
        expected_identifier_count: int = 0,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        del conn
        bid = uuid.uuid4()
        now = datetime.now(UTC)
        row = {
            "id": bid,
            "item_id": uuid.UUID(str(item_id)),
            "item_version_id": uuid.UUID(str(item_version_id)),
            "workspace_id": uuid.UUID(str(workspace_id)),
            "user_id": uuid.UUID(str(user_id)),
            "manifest_fingerprint": manifest_fingerprint,
            "manifest_json": dict(manifest_json or {}),
            "expected_summary_count": int(expected_summary_count),
            "expected_chunk_count": int(expected_chunk_count),
            "expected_identifier_count": int(expected_identifier_count),
            "state": "PENDING",
            "failure_code": None,
            "failure_message": None,
            "created_at": now,
            "validated_at": None,
            "activated_at": None,
            "failed_at": None,
            "updated_at": now,
        }
        self.builds[bid] = row
        return dict(row)

    async def get_index_build(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: Any | None = None,
    ) -> dict[str, Any] | None:
        del conn
        row = self.builds.get(uuid.UUID(str(build_id)))
        if row is None:
            return None
        if row["workspace_id"] != uuid.UUID(str(workspace_id)) or row["user_id"] != uuid.UUID(str(user_id)):
            return None
        return dict(row)

    async def transition_build_state(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        to_state: str,
        failure_code: str | None = None,
        failure_message: str | None = None,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        del conn
        bid = uuid.UUID(str(build_id))
        row = self.builds.get(bid)
        if row is None or row["workspace_id"] != uuid.UUID(str(workspace_id)) or row["user_id"] != uuid.UUID(str(user_id)):
            raise LookupError(f"Build {bid} not found")
        allowed = BUILD_STATE_TRANSITIONS.get(row["state"], frozenset())
        if to_state not in allowed:
            raise InvalidBuildTransitionError(
                f"Cannot transition build {bid} from {row['state']} to {to_state}."
            )
        now = datetime.now(UTC)
        row["state"] = to_state
        row["updated_at"] = now
        if to_state == "VALIDATED" and row["validated_at"] is None:
            row["validated_at"] = now
        elif to_state == "FAILED":
            row["failed_at"] = now
            row["failure_code"] = failure_code
            row["failure_message"] = failure_message
        return dict(row)

    async def mark_build_failed(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        failure_code: str,
        failure_message: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        del now
        self.mark_failed_lock_states.append(self._lock_tracker.lock_held)
        return await self.transition_build_state(
            build_id=build_id,
            workspace_id=workspace_id,
            user_id=user_id,
            to_state="FAILED",
            failure_code=failure_code,
            failure_message=failure_message,
        )

    async def list_build_chunks(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        bid = uuid.UUID(str(build_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        rows = [
            dict(c)
            for c in self.chunks.values()
            if c["build_id"] == bid and c["workspace_id"] == ws_id and c["user_id"] == uid
        ]
        rows.sort(key=lambda c: c["chunk_index"])
        return rows

    async def insert_build_chunks(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunks: Sequence[Mapping[str, Any]],
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        bid = uuid.UUID(str(build_id))
        build = self.builds[bid]
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        existing_keys = {
            (c["build_id"], c["source_revision_id"], c["chunk_index"])
            for c in self.chunks.values()
        }
        inserted: list[dict[str, Any]] = []
        for chunk in chunks:
            rev_id = uuid.UUID(str(chunk["source_revision_id"]))
            c_idx = int(chunk["chunk_index"])
            ukey = (bid, rev_id, c_idx)
            if ukey in existing_keys:
                raise RuntimeError(f"Duplicate chunk {ukey}")
            existing_keys.add(ukey)
            cid = uuid.uuid4()
            row = {
                "id": cid,
                "build_id": bid,
                "item_id": build["item_id"],
                "item_version_id": build["item_version_id"],
                "source_revision_id": rev_id,
                "workspace_id": ws_id,
                "user_id": uid,
                "parent_block_id": chunk.get("parent_block_id"),
                "section_heading_path": list(chunk.get("section_heading_path", [])),
                "chunk_index": c_idx,
                "exact_text": chunk["exact_text"],
                "contextual_prefix": chunk.get("contextual_prefix", ""),
                "retrieval_text": chunk["retrieval_text"],
                "exact_token_count": int(chunk.get("exact_token_count", 0)),
                "retrieval_token_count": int(chunk.get("retrieval_token_count", 0)),
                "source_spans": list(chunk.get("source_spans", [])),
                "qdrant_point_id": chunk.get("qdrant_point_id"),
                "created_at": datetime.now(UTC),
            }
            self.chunks[cid] = row
            inserted.append(dict(row))
        return inserted

    async def list_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        bid = uuid.UUID(str(build_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        return [
            dict(entry)
            for entry in self.identifiers
            if entry["build_id"] == bid
            and entry["workspace_id"] == ws_id
            and entry["user_id"] == uid
        ]

    async def insert_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        identifiers: Sequence[Mapping[str, Any]],
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        del conn
        if self.fail_on_insert_identifiers is not None:
            exc = self.fail_on_insert_identifiers
            self.fail_on_insert_identifiers = None
            raise exc
        bid = uuid.UUID(str(build_id))
        ws_id = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        inserted: list[dict[str, Any]] = []
        for entry in identifiers:
            row = {
                "id": uuid.uuid4(),
                "build_id": bid,
                "chunk_id": uuid.UUID(str(entry["chunk_id"])),
                "source_revision_id": uuid.UUID(str(entry["source_revision_id"])),
                "workspace_id": ws_id,
                "user_id": uid,
                "exact_identifier": str(entry["exact_identifier"]),
                "folded_identifier": str(entry["folded_identifier"]),
                "char_start": int(entry["char_start"]),
                "char_end": int(entry["char_end"]),
                "created_at": datetime.now(UTC),
            }
            self.identifiers.append(row)
            inserted.append(dict(row))
        return inserted

    async def atomic_activate_version_and_build(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        ingest_id: uuid.UUID,
        item_id: uuid.UUID,
        item_version_id: uuid.UUID,
        build_id: uuid.UUID,
        expected_knowledge_revision: int,
        expected_review_revision: int,
        source_revision_id: uuid.UUID,
        expected_prior_version_id: uuid.UUID | None,
        expected_prior_build_id: uuid.UUID | None,
        assertion_decisions: list[dict[str, Any]],
        superseded_item_ids: list[uuid.UUID],
        title: str | None,
        summary: str | None,
        normalized_content_hash: str | None,
        now: datetime | None = None,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        del ingest_id, source_revision_id, normalized_content_hash, now
        assert self._lock_tracker.lock_held is True
        assert conn == "tx-conn"

        if self.fail_on_atomic_activate is not None:
            exc = self.fail_on_atomic_activate
            self.fail_on_atomic_activate = None
            raise exc

        if self.drift_knowledge_revision_on_activate is not None:
            self.workspace_knowledge_revision[workspace_id] = (
                self.drift_knowledge_revision_on_activate
            )
            self.drift_knowledge_revision_on_activate = None

        if self.drift_prior_pointer_on_activate is not None:
            new_prior_ver, new_prior_build = self.drift_prior_pointer_on_activate
            self.drift_prior_pointer_on_activate = None
            item = self.items[item_id]
            item["current_version_id"] = new_prior_ver
            item["active_knowledge_build_id"] = new_prior_build

        actual_kr = self.workspace_knowledge_revision.get(workspace_id, 0)
        if actual_kr != expected_knowledge_revision:
            raise FakeRevisionConflictError(
                f"Workspace knowledge_revision drifted from {expected_knowledge_revision} to {actual_kr}.",
                field_name="knowledge_revision",
                expected=expected_knowledge_revision,
                actual=actual_kr,
            )

        item = self.items.get(item_id)
        if item is not None:
            if item["review_revision"] != expected_review_revision:
                raise FakeRevisionConflictError(
                    "Draft review revision mismatch.",
                    field_name="review_revision",
                    expected=expected_review_revision,
                    actual=item["review_revision"],
                )
            if item["current_version_id"] != expected_prior_version_id:
                raise FakeRevisionConflictError(
                    "Prior item version drifted.",
                    field_name="prior_version_id",
                    expected=expected_prior_version_id,
                    actual=item["current_version_id"],
                )
            if item["active_knowledge_build_id"] != expected_prior_build_id:
                raise FakeRevisionConflictError(
                    "Prior active build drifted.",
                    field_name="prior_build_id",
                    expected=expected_prior_build_id,
                    actual=item["active_knowledge_build_id"],
                )

        build = self.builds[build_id]
        if build["state"] != "VALIDATED":
            raise InvalidBuildTransitionError(
                f"Build {build_id} must be VALIDATED, got {build['state']}."
            )

        previous_version_id = item["current_version_id"] if item is not None else None
        previous_build_id = item["active_knowledge_build_id"] if item is not None else None

        if previous_build_id is not None and previous_build_id in self.builds:
            self.builds[previous_build_id]["state"] = "VALIDATED"

        build["state"] = "ACTIVE"
        build["activated_at"] = datetime.now(UTC)

        if previous_version_id is not None and previous_version_id in self.versions:
            self.versions[previous_version_id]["status"] = "SUPERSEDED"

        self.versions[item_version_id] = {
            "id": item_version_id,
            "item_id": item_id,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "status": "INDEXED",
            "title": title,
            "summary": summary,
        }

        new_kr = actual_kr + 1
        self.workspace_knowledge_revision[workspace_id] = new_kr
        if item is None:
            self.items[item_id] = {
                "id": item_id,
                "workspace_id": workspace_id,
                "user_id": user_id,
                "current_version_id": item_version_id,
                "active_knowledge_build_id": build_id,
                "lifecycle_status": "INDEXED",
                "title": title,
                "summary": summary,
                "knowledge_revision": new_kr,
                "review_revision": expected_review_revision,
                "deleted_at": None,
            }
        else:
            item["current_version_id"] = item_version_id
            item["active_knowledge_build_id"] = build_id
            item["lifecycle_status"] = "INDEXED"
            item["title"] = title
            item["summary"] = summary
            item["knowledge_revision"] = new_kr

        for sup_id in superseded_item_ids:
            if sup_id in self.items:
                self.items[sup_id]["lifecycle_status"] = "SUPERSEDED"
                sup_bid = self.items[sup_id].get("active_knowledge_build_id")
                if sup_bid is not None and sup_bid in self.builds:
                    self.builds[sup_bid]["state"] = "VALIDATED"
                self.items[sup_id]["active_knowledge_build_id"] = None

        self.assertion_decisions_applied.extend(assertion_decisions)
        return {
            "item_id": item_id,
            "item_version_id": item_version_id,
            "build_id": build_id,
            "knowledge_revision": new_kr,
            "previous_version_id": previous_version_id,
            "previous_build_id": previous_build_id,
        }

    async def list_orphaned_or_superseded_builds(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        stale_before: datetime | None = None,
        now: datetime | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        del stale_before, now
        active_build_ids = {
            item["active_knowledge_build_id"]
            for item in self.items.values()
            if item["workspace_id"] == workspace_id
            and item["user_id"] == user_id
            and item.get("lifecycle_status") == "INDEXED"
            and item.get("active_knowledge_build_id") is not None
        }
        orphaned_inactive: list[dict[str, Any]] = []
        superseded_builds: list[dict[str, Any]] = []
        for b in self.builds.values():
            if b["workspace_id"] != workspace_id or b["user_id"] != user_id:
                continue
            if b["state"] in {"PENDING", "BUILDING", "FAILED"}:
                orphaned_inactive.append(dict(b))
            elif b["state"] == "VALIDATED" and b["id"] not in active_build_ids:
                superseded_builds.append(dict(b))

        active_items = [
            dict(item)
            for item in self.items.values()
            if item["workspace_id"] == workspace_id
            and item["user_id"] == user_id
            and item.get("lifecycle_status") == "INDEXED"
            and item.get("active_knowledge_build_id") is not None
        ]
        superseded_items = [
            dict(item)
            for item in self.items.values()
            if item["workspace_id"] == workspace_id
            and item["user_id"] == user_id
            and item.get("lifecycle_status") == "SUPERSEDED"
        ]
        return {
            "orphaned_inactive": orphaned_inactive,
            "superseded_builds": superseded_builds,
            "active_items": active_items,
            "superseded_items": superseded_items,
        }


class InMemoryStage62VectorStore:
    """In-memory Qdrant double supporting BUILDING/INDEXED status promotion & fault injection."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self._dimension = dimension
        self.points: dict[str, dict[str, Any]] = {}
        self.partial_upsert_fail_after: int | None = None
        self.fail_on_promote: Exception | None = None
        self.fail_on_delete_build_ids: dict[uuid.UUID, Exception] = {}
        self.fail_on_delete_build_vectors: Exception | None = None
        self.fail_on_delete_item_vectors: Exception | None = None

    @property
    def collection_name(self) -> str:
        return "wikime_memories_stage62_test"

    @property
    def dimension(self) -> int:
        return self._dimension

    def seed_indexed_point(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        item_id: uuid.UUID,
        item_version_id: uuid.UUID,
        build_id: uuid.UUID,
        source_revision_id: uuid.UUID,
        vector: Sequence[float] | None = None,
        status: str = "INDEXED",
    ) -> uuid.UUID:
        pid = uuid.uuid4()
        vec = [float(v) for v in (vector or [1.0 / math.sqrt(self._dimension)] * self._dimension)]
        self.points[str(pid)] = {
            "id": str(pid),
            "vector": vec,
            "payload": {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "item_id": str(item_id),
                "item_version_id": str(item_version_id),
                "build_id": str(build_id),
                "source_revision_id": str(source_revision_id),
                "vector_role": "chunk",
                "chunk_index": 0,
                "status": status,
            },
        }
        return pid

    async def upsert_version_points(self, *, points: Sequence[VectorPoint]) -> list[uuid.UUID]:
        ids: list[uuid.UUID] = []
        for idx, point in enumerate(points):
            if (
                self.partial_upsert_fail_after is not None
                and idx >= self.partial_upsert_fail_after
            ):
                self.partial_upsert_fail_after = None
                raise RuntimeError("Simulated partial Qdrant upsert failure")
            pid = point.resolved_point_id()
            ids.append(pid)
            self.points[str(pid)] = {
                "id": str(pid),
                "vector": [float(v) for v in point.vector],
                "payload": point.to_payload(),
            }
        return ids

    async def count_build_points(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str = "BUILDING",
    ) -> int:
        ws = str(workspace_id)
        uid = str(user_id)
        bid = str(build_id)
        return sum(
            1
            for rec in self.points.values()
            if rec["payload"].get("workspace_id") == ws
            and rec["payload"].get("user_id") == uid
            and rec["payload"].get("build_id") == bid
            and rec["payload"].get("status") == status
        )

    async def retrieve_points_by_ids(
        self,
        *,
        point_ids: Sequence[uuid.UUID | str],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> list[dict[str, Any]]:
        ws = str(workspace_id)
        uid = str(user_id)
        out: list[dict[str, Any]] = []
        for pid in point_ids:
            rec = self.points.get(str(pid))
            if rec is None:
                continue
            payload = rec["payload"]
            if payload.get("workspace_id") == ws and payload.get("user_id") == uid:
                out.append({"id": rec["id"], "payload": dict(payload)})
        return out

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        build_id: uuid.UUID | str | None = None,
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
    ) -> list[VectorSearchHit]:
        ws = str(workspace_id)
        uid = str(user_id)
        bid = str(build_id) if build_id is not None else None
        roles = set(vector_roles) if vector_roles else None
        excl = {str(x) for x in (exclude_item_ids or ())}
        hits: list[VectorSearchHit] = []
        for rec in self.points.values():
            p = rec["payload"]
            if p.get("workspace_id") != ws or p.get("user_id") != uid:
                continue
            if p.get("status") != status:
                continue
            if bid is not None and p.get("build_id") != bid:
                continue
            if roles is not None and p.get("vector_role") not in roles:
                continue
            if p.get("item_id") in excl:
                continue
            score = cosine_similarity(query_vector, rec["vector"])
            if score_threshold is not None and score < score_threshold:
                continue
            hits.append(VectorSearchHit(point_id=rec["id"], score=score, payload=dict(p)))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]

    async def set_build_points_status(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str,
    ) -> None:
        if self.fail_on_promote is not None:
            exc = self.fail_on_promote
            self.fail_on_promote = None
            raise exc
        ws = str(workspace_id)
        uid = str(user_id)
        bid = str(build_id)
        for rec in self.points.values():
            p = rec["payload"]
            if p.get("workspace_id") == ws and p.get("user_id") == uid and p.get("build_id") == bid:
                p["status"] = status

    async def delete_build_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str | None = None,
        build_id: uuid.UUID | str | None = None,
        exclude_build_id: uuid.UUID | str | None = None,
    ) -> None:
        if build_id is not None:
            bid_uuid = uuid.UUID(str(build_id))
            if bid_uuid in self.fail_on_delete_build_ids:
                raise self.fail_on_delete_build_ids.pop(bid_uuid)
        if self.fail_on_delete_build_vectors is not None:
            exc = self.fail_on_delete_build_vectors
            self.fail_on_delete_build_vectors = None
            raise exc
        ws = str(workspace_id)
        uid = str(user_id)
        iid = str(item_id) if item_id is not None else None
        bid = str(build_id) if build_id is not None else None
        excl_bid = str(exclude_build_id) if exclude_build_id is not None else None
        to_delete = [
            pid
            for pid, rec in self.points.items()
            if rec["payload"].get("workspace_id") == ws
            and rec["payload"].get("user_id") == uid
            and (iid is None or rec["payload"].get("item_id") == iid)
            and (bid is None or rec["payload"].get("build_id") == bid)
            and (excl_bid is None or rec["payload"].get("build_id") != excl_bid)
        ]
        for pid in to_delete:
            del self.points[pid]

    async def delete_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str | None = None,
    ) -> None:
        if self.fail_on_delete_item_vectors is not None:
            exc = self.fail_on_delete_item_vectors
            self.fail_on_delete_item_vectors = None
            raise exc
        ws = str(workspace_id)
        uid = str(user_id)
        iid = str(item_id)
        ver = str(item_version_id) if item_version_id is not None else None
        to_delete = [
            pid
            for pid, rec in self.points.items()
            if rec["payload"].get("workspace_id") == ws
            and rec["payload"].get("user_id") == uid
            and rec["payload"].get("item_id") == iid
            and (ver is None or rec["payload"].get("item_version_id") == ver)
        ]
        for pid in to_delete:
            del self.points[pid]


class InMemoryJobRepo:
    """In-memory knowledge_jobs test double tracking lock state and bounded retry params."""

    def __init__(self, lock_tracker: LockTracker) -> None:
        self._lock_tracker = lock_tracker
        self.jobs: list[dict[str, Any]] = []
        self.lock_held_during_enqueue: list[bool] = []

    async def enqueue_job(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        job_type: str,
        ingest_id: uuid.UUID | str | None = None,
        target_revision: int = 1,
        max_attempts: int = 5,
        payload: Mapping[str, Any] | None = None,
        next_attempt_at: datetime | None = None,
        now: datetime | None = None,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        del next_attempt_at, now, conn
        self.lock_held_during_enqueue.append(self._lock_tracker.lock_held)
        job = {
            "id": uuid.uuid4(),
            "ingest_id": uuid.UUID(str(ingest_id)) if ingest_id is not None else None,
            "workspace_id": uuid.UUID(str(workspace_id)),
            "user_id": uuid.UUID(str(user_id)),
            "job_type": job_type,
            "status": "queued",
            "target_revision": int(target_revision),
            "attempt_count": 0,
            "max_attempts": int(max_attempts),
            "payload": dict(payload or {}),
        }
        self.jobs.append(job)
        return dict(job)


def _make_manifest(
    *,
    source_revision_id: uuid.UUID,
    source_text: str,
    embedding_dimension: int = TEST_DIM,
) -> ProcessingManifest:
    return ProcessingManifest(
        schema_version="1.0.0",
        parser_version="lossless_v1",
        tokenizer_version="tiktoken-0.14.0:cl100k_base",
        chunker_version="v2_chunker_400_600_50",
        prompt_versions={"contextualizer": "v1"},
        model_versions={"embedding": "nemotron-3.5-embed-1b"},
        embedding_dimension=embedding_dimension,
        source_revision_id=str(source_revision_id),
        source_sha256=compute_source_sha256(source_text),
        config_checksum="b" * 64,
    )


def _make_chunk(
    *,
    manifest: ProcessingManifest,
    source_revision_id: uuid.UUID,
    chunk_index: int,
    exact_text: str,
) -> ManifestChunkArtifact:
    prefix = "Architecture > Storage"
    retrieval_text = f"{prefix}\n{exact_text}"
    return ManifestChunkArtifact(
        chunk_id=f"chunk-{chunk_index}",
        manifest_fingerprint=manifest.manifest_fingerprint,
        source_revision_id=str(source_revision_id),
        chunk_index=chunk_index,
        exact_text=exact_text,
        deterministic_prefix=prefix,
        contextual_prefix=prefix,
        retrieval_text=retrieval_text,
        exact_token_count=max(1, len(exact_text.split())),
        retrieval_token_count=max(1, len(retrieval_text.split())),
        heading_path=["Architecture", "Storage"],
        parent_block_id=str(uuid.uuid4()),
        source_spans=[
            ArtifactSourceSpan(
                block_id=f"blk-{chunk_index}",
                block_type="paragraph",
                heading_path=["Architecture", "Storage"],
                start=0,
                end=max(1, len(exact_text)),
            )
        ],
        contextualizer_status="deterministic_only",
    )


def _make_harness(*, seed_prior: bool = True) -> dict[str, Any]:
    lock_tracker = LockTracker()
    repo = InMemoryStage62EvidenceRepo(lock_tracker)
    emb = LockAwareEmbeddingModel(lock_tracker, dimension=TEST_DIM)
    qdrant = InMemoryStage62VectorStore(dimension=TEST_DIM)
    job_repo = InMemoryJobRepo(lock_tracker)
    builder = V2BuildArtifactBuilder(repo, emb, qdrant, expected_dimension=TEST_DIM)
    coordinator = V2PublicationCoordinator(
        builder=builder,
        evidence_repo=repo,
        vector_store=qdrant,
        job_repo=job_repo,
        lock_tx_factory=lock_tracker.tx,
        default_max_attempts=3,
    )

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    prior_ver_id = uuid.uuid4() if seed_prior else None
    prior_build_id = uuid.uuid4() if seed_prior else None
    prior_src_rev_id = uuid.uuid4()

    if seed_prior:
        assert prior_ver_id is not None and prior_build_id is not None
        repo.seed_active_item(
            workspace_id=ws_id,
            user_id=uid,
            item_id=item_id,
            version_id=prior_ver_id,
            build_id=prior_build_id,
            source_revision_id=prior_src_rev_id,
            knowledge_revision=4,
            review_revision=2,
        )
        qdrant.seed_indexed_point(
            workspace_id=ws_id,
            user_id=uid,
            item_id=item_id,
            item_version_id=prior_ver_id,
            build_id=prior_build_id,
            source_revision_id=prior_src_rev_id,
            status="INDEXED",
        )
    else:
        repo.workspace_knowledge_revision[ws_id] = 4

    new_ver_id = uuid.uuid4()
    new_src_rev_id = uuid.uuid4()
    text_0 = "Service handles ERR_LOCK_FREE_201 on https://api.wikime.dev/v2/publish."
    text_1 = "Advisory locks only protect final pointer swaps in Release v2.4.0."
    full_text = f"{text_0}\n{text_1}"
    manifest = _make_manifest(source_revision_id=new_src_rev_id, source_text=full_text)
    chunks = [
        _make_chunk(
            manifest=manifest,
            source_revision_id=new_src_rev_id,
            chunk_index=0,
            exact_text=text_0,
        ),
        _make_chunk(
            manifest=manifest,
            source_revision_id=new_src_rev_id,
            chunk_index=1,
            exact_text=text_1,
        ),
    ]
    request = V2PublicationRequest(
        ingest_id=uuid.uuid4(),
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        item_version_id=new_ver_id,
        source_revision_id=new_src_rev_id,
        expected_review_revision=2,
        expected_prior_version_id=prior_ver_id,
        expected_prior_build_id=prior_build_id,
        manifest=manifest,
        chunks=chunks,
        summary_text="Lock-free v2 publication architecture summary.",
        title="Lock-Free Publication Architecture",
        normalized_content_hash="c" * 64,
        assertion_decisions=[{"assertion_id": str(uuid.uuid4()), "decision": "INCLUDED"}],
    )

    return {
        "lock_tracker": lock_tracker,
        "repo": repo,
        "emb": emb,
        "qdrant": qdrant,
        "job_repo": job_repo,
        "builder": builder,
        "coordinator": coordinator,
        "request": request,
        "ws_id": ws_id,
        "uid": uid,
        "item_id": item_id,
        "prior_ver_id": prior_ver_id,
        "prior_build_id": prior_build_id,
        "new_ver_id": new_ver_id,
    }


def test_stage62_contracts_are_strict_and_frozen() -> None:
    src_rev = uuid.uuid4()
    manifest = _make_manifest(source_revision_id=src_rev, source_text="hello")
    chunk = _make_chunk(manifest=manifest, source_revision_id=src_rev, chunk_index=0, exact_text="hello")
    with pytest.raises(ValidationError):
        V2PublicationRequest(
            ingest_id=uuid.uuid4(),
            workspace_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            item_id=uuid.uuid4(),
            item_version_id=uuid.uuid4(),
            source_revision_id=src_rev,
            expected_review_revision=1,
            manifest=manifest,
            chunks=[chunk],
            extra_field="forbidden",  # type: ignore[call-arg]
        )

    res = V2PublicationResult(
        status="INDEXED",
        item_id=uuid.uuid4(),
        item_version_id=uuid.uuid4(),
    )
    assert res.model_calls_inside_lock == 0
    with pytest.raises(ValidationError):
        res.status = "FAILED"  # type: ignore[misc]

    report = V2ReconciliationReport()
    assert report.errors == []


@pytest.mark.asyncio
async def test_fault_pre_upsert_embedding_failure_leaves_active_state_untouched_and_zero_locks() -> None:
    h = _make_harness(seed_prior=True)
    emb: LockAwareEmbeddingModel = h["emb"]
    repo: InMemoryStage62EvidenceRepo = h["repo"]
    qdrant: InMemoryStage62VectorStore = h["qdrant"]
    lock_tracker: LockTracker = h["lock_tracker"]
    job_repo: InMemoryJobRepo = h["job_repo"]
    coordinator: V2PublicationCoordinator = h["coordinator"]
    req: V2PublicationRequest = h["request"]

    emb.fail_with = BuildValidationError(
        "Embedding dimension mismatch from provider",
        code="VECTOR_DIMENSION_MISMATCH",
    )

    result = await coordinator.publish(req)

    assert result.status == "FAILED"
    assert result.failure_code == "VECTOR_DIMENSION_MISMATCH"
    assert result.build_id is not None
    assert result.model_calls_inside_lock == 0
    assert lock_tracker.acquisitions == 0
    assert job_repo.jobs == []
    assert repo.builds[result.build_id]["state"] == "FAILED"
    assert repo.items[h["item_id"]]["current_version_id"] == h["prior_ver_id"]
    assert repo.items[h["item_id"]]["active_knowledge_build_id"] == h["prior_build_id"]
    assert repo.workspace_knowledge_revision[h["ws_id"]] == 4
    indexed_hits = await qdrant.search(
        query_vector=[1.0] * TEST_DIM,
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        status="INDEXED",
    )
    assert len(indexed_hits) == 1
    assert indexed_hits[0].payload["build_id"] == str(h["prior_build_id"])


@pytest.mark.asyncio
async def test_fault_partial_upsert_leaves_old_evidence_usable_and_retry_recovers_cleanly() -> None:
    h = _make_harness(seed_prior=True)
    repo: InMemoryStage62EvidenceRepo = h["repo"]
    qdrant: InMemoryStage62VectorStore = h["qdrant"]
    lock_tracker: LockTracker = h["lock_tracker"]
    coordinator: V2PublicationCoordinator = h["coordinator"]
    req: V2PublicationRequest = h["request"]

    # Crash 1: after chunk rows inserted, before identifiers finish
    repo.fail_on_insert_identifiers = RuntimeError("Crash during identifier insert")
    with pytest.raises(RuntimeError, match="Crash during identifier insert"):
        await coordinator.publish(req)

    assert lock_tracker.acquisitions == 0
    assert repo.items[h["item_id"]]["active_knowledge_build_id"] == h["prior_build_id"]

    # Crash 2: identifiers succeed, Qdrant crashes after 1 of 3 points
    qdrant.partial_upsert_fail_after = 1
    with pytest.raises(RuntimeError, match="Simulated partial Qdrant upsert failure"):
        await coordinator.publish(req)

    assert lock_tracker.acquisitions == 0
    # Old evidence stays usable and new BUILDING points do NOT leak into INDEXED search
    indexed_hits = await qdrant.search(
        query_vector=[1.0] * TEST_DIM,
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        status="INDEXED",
    )
    assert len(indexed_hits) == 1
    assert indexed_hits[0].payload["build_id"] == str(h["prior_build_id"])

    building_builds = [b for b in repo.builds.values() if b["state"] == "BUILDING"]
    assert len(building_builds) == 1
    staged_build_id = building_builds[0]["id"]

    # Retry 3: resumes same staged build_id idempotently and activates cleanly
    result = await coordinator.publish(req)
    assert result.status == "INDEXED"
    assert result.build_id == staged_build_id
    assert result.knowledge_revision == 5
    assert result.previous_build_id == h["prior_build_id"]
    assert result.previous_version_id == h["prior_ver_id"]
    assert repo.builds[staged_build_id]["state"] == "ACTIVE"
    assert repo.items[h["item_id"]]["active_knowledge_build_id"] == staged_build_id

    indexed_after = await qdrant.search(
        query_vector=[1.0] * TEST_DIM,
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        status="INDEXED",
    )
    assert len(indexed_after) == 3
    assert {hit.payload["build_id"] for hit in indexed_after} == {str(staged_build_id)}


@pytest.mark.asyncio
async def test_fault_post_validation_crash_before_activation_recovers_idempotently() -> None:
    h = _make_harness(seed_prior=True)
    repo: InMemoryStage62EvidenceRepo = h["repo"]
    qdrant: InMemoryStage62VectorStore = h["qdrant"]
    lock_tracker: LockTracker = h["lock_tracker"]
    coordinator: V2PublicationCoordinator = h["coordinator"]
    req: V2PublicationRequest = h["request"]

    lock_tracker.fail_before_activation = ConnectionError("PG connection lost entering lock")
    with pytest.raises(ConnectionError, match="PG connection lost"):
        await coordinator.publish(req)

    assert lock_tracker.rollbacks == 1
    assert lock_tracker.commits == 0
    assert repo.items[h["item_id"]]["current_version_id"] == h["prior_ver_id"]
    assert repo.items[h["item_id"]]["active_knowledge_build_id"] == h["prior_build_id"]

    validated_builds = [b for b in repo.builds.values() if b["state"] == "VALIDATED"]
    assert len(validated_builds) == 1
    staged_build_id = validated_builds[0]["id"]

    # New build points are still BUILDING, old build remains INDEXED
    assert await qdrant.count_build_points(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        build_id=staged_build_id,
        status="BUILDING",
    ) == 3
    indexed_before = await qdrant.search(
        query_vector=[1.0] * TEST_DIM,
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        status="INDEXED",
    )
    assert [hit.payload["build_id"] for hit in indexed_before] == [str(h["prior_build_id"])]

    embed_calls_before_retry = len(h["emb"].calls)

    # Retry activates the already-VALIDATED build idempotently without re-embedding
    result = await coordinator.publish(req)
    assert result.status == "INDEXED"
    assert result.build_id == staged_build_id
    assert len(h["emb"].calls) == embed_calls_before_retry
    assert lock_tracker.commits == 1
    assert repo.builds[staged_build_id]["state"] == "ACTIVE"


@pytest.mark.asyncio
async def test_fault_pre_activation_zero_model_calls_in_lock_and_pre_lock_conflict_reverts() -> None:
    h = _make_harness(seed_prior=True)
    emb: LockAwareEmbeddingModel = h["emb"]
    lock_tracker: LockTracker = h["lock_tracker"]
    coordinator: V2PublicationCoordinator = h["coordinator"]
    req: V2PublicationRequest = h["request"]

    recheck_lock_states: list[bool] = []
    recheck_revisions: list[int] = []

    async def _clean_recheck(examined_kr: int) -> list[dict[str, Any]]:
        recheck_lock_states.append(lock_tracker.lock_held)
        recheck_revisions.append(examined_kr)
        return []

    result = await coordinator.publish(req, pre_lock_recheck=_clean_recheck)
    assert result.status == "INDEXED"
    assert result.model_calls_inside_lock == 0
    assert recheck_revisions == [4]
    assert recheck_lock_states == [False]
    assert emb.lock_held_during_calls == [False, False]
    assert all(held is False for held in emb.lock_held_during_calls)

    # Now test fresh conflicts discovered during pre_lock_recheck
    h2 = _make_harness(seed_prior=True)
    reverted: list[tuple[list[dict[str, Any]], int]] = []

    async def _conflict_recheck(examined_kr: int) -> list[dict[str, Any]]:
        assert h2["lock_tracker"].lock_held is False
        return [{"conflict_id": "c-1", "examined_revision": examined_kr}]

    async def _on_revert(conflicts: Sequence[dict[str, Any]], kr: int) -> None:
        reverted.append((list(conflicts), kr))

    res2 = await h2["coordinator"].publish(
        h2["request"],
        pre_lock_recheck=_conflict_recheck,
        on_conflict_revert_draft=_on_revert,
    )
    assert res2.status == "RECHECK_QUEUED"
    assert h2["lock_tracker"].acquisitions == 0
    assert len(h2["emb"].calls) == 0
    assert len(reverted) == 1
    assert reverted[0][1] == 4


@pytest.mark.asyncio
async def test_fault_pre_activation_concurrent_knowledge_revision_and_pointer_drift() -> None:
    # Case A: concurrent workspace knowledge_revision increment right before activation lock
    h = _make_harness(seed_prior=True)
    repo: InMemoryStage62EvidenceRepo = h["repo"]
    lock_tracker: LockTracker = h["lock_tracker"]
    job_repo: InMemoryJobRepo = h["job_repo"]
    coordinator: V2PublicationCoordinator = h["coordinator"]
    req: V2PublicationRequest = h["request"]

    repo.drift_knowledge_revision_on_activate = 9

    result = await coordinator.publish(req)

    assert result.status == "RECHECK_QUEUED"
    assert result.build_id is not None
    assert result.recheck_job_id is not None
    assert result.knowledge_revision == 9
    assert result.model_calls_inside_lock == 0
    assert lock_tracker.rollbacks == 1
    assert lock_tracker.commits == 0
    # Staged build marked FAILED outside lock; prior active item/build untouched
    assert repo.builds[result.build_id]["state"] == "FAILED"
    assert repo.mark_failed_lock_states == [False]
    assert job_repo.lock_held_during_enqueue == [False]
    assert repo.items[h["item_id"]]["current_version_id"] == h["prior_ver_id"]
    assert repo.items[h["item_id"]]["active_knowledge_build_id"] == h["prior_build_id"]

    assert len(job_repo.jobs) == 1
    recheck_job = job_repo.jobs[0]
    assert recheck_job["id"] == result.recheck_job_id
    assert recheck_job["max_attempts"] == 3
    assert recheck_job["target_revision"] == req.expected_review_revision
    assert recheck_job["payload"]["reason"] == "KNOWLEDGE_REVISION_DRIFT"
    assert recheck_job["payload"]["expected_knowledge_revision"] == 4
    assert recheck_job["payload"]["actual_knowledge_revision"] == 9
    assert recheck_job["payload"]["staged_build_id"] == str(result.build_id)

    # Case B: concurrent prior pointer drift (item updated by another worker)
    h2 = _make_harness(seed_prior=True)
    competing_ver = uuid.uuid4()
    competing_build = uuid.uuid4()
    h2["repo"].drift_prior_pointer_on_activate = (competing_ver, competing_build)

    res2 = await h2["coordinator"].publish(h2["request"])
    assert res2.status == "RECHECK_QUEUED"
    assert res2.recheck_job_id is not None
    assert res2.build_id is not None
    assert h2["repo"].builds[res2.build_id]["state"] == "FAILED"
    assert h2["repo"].items[h2["item_id"]]["current_version_id"] == competing_ver
    assert h2["repo"].items[h2["item_id"]]["active_knowledge_build_id"] == competing_build
    assert h2["job_repo"].jobs[0]["max_attempts"] == 3
    assert h2["job_repo"].jobs[0]["payload"]["conflict_field"] == "prior_version_id"


@pytest.mark.asyncio
async def test_fault_post_activation_qdrant_promotion_failure_queues_rebuild_and_reconciles() -> None:
    h = _make_harness(seed_prior=True)
    repo: InMemoryStage62EvidenceRepo = h["repo"]
    qdrant: InMemoryStage62VectorStore = h["qdrant"]
    job_repo: InMemoryJobRepo = h["job_repo"]
    coordinator: V2PublicationCoordinator = h["coordinator"]
    req: V2PublicationRequest = h["request"]

    qdrant.fail_on_promote = RuntimeError("Qdrant timeout during set_payload")

    result = await coordinator.publish(req)

    assert result.status == "INDEXED"
    assert result.build_id is not None
    assert result.knowledge_revision == 5
    assert result.cleanup_job_id is not None
    assert repo.items[h["item_id"]]["active_knowledge_build_id"] == result.build_id
    assert repo.builds[result.build_id]["state"] == "ACTIVE"

    assert len(job_repo.jobs) == 1
    cleanup_job = job_repo.jobs[0]
    assert cleanup_job["id"] == result.cleanup_job_id
    assert cleanup_job["job_type"] == "REBUILD_VECTORS"
    assert cleanup_job["max_attempts"] == 3
    assert cleanup_job["payload"]["promote_build_id"] == str(result.build_id)
    assert cleanup_job["payload"]["cleanup_exclude_build_id"] == str(result.build_id)
    assert str(h["item_id"]) in cleanup_job["payload"]["item_ids"]

    # Before reconciliation, new points are still BUILDING in Qdrant
    assert await qdrant.count_build_points(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        build_id=result.build_id,
        status="BUILDING",
    ) == 3

    # Background reconciliation promotes active build points to INDEXED and deletes old build vectors
    report = await coordinator.reconcile_orphaned_and_superseded(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
    )
    assert result.build_id in report.promoted_build_ids
    assert h["prior_build_id"] in report.deleted_build_vector_ids
    assert report.errors == []

    indexed_hits = await qdrant.search(
        query_vector=[1.0] * TEST_DIM,
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        status="INDEXED",
    )
    assert len(indexed_hits) == 3
    assert {hit.payload["build_id"] for hit in indexed_hits} == {str(result.build_id)}


@pytest.mark.asyncio
async def test_fault_cleanup_failure_schedules_3_attempt_job_and_reconcile_clears_orphans() -> None:
    h = _make_harness(seed_prior=True)
    repo: InMemoryStage62EvidenceRepo = h["repo"]
    qdrant: InMemoryStage62VectorStore = h["qdrant"]
    job_repo: InMemoryJobRepo = h["job_repo"]
    coordinator: V2PublicationCoordinator = h["coordinator"]
    req: V2PublicationRequest = h["request"]

    # Also create a superseded item and a stale BUILDING orphan build
    superseded_item_id = uuid.uuid4()
    superseded_ver_id = uuid.uuid4()
    superseded_build_id = uuid.uuid4()
    superseded_src_rev = uuid.uuid4()
    repo.seed_active_item(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        item_id=superseded_item_id,
        version_id=superseded_ver_id,
        build_id=superseded_build_id,
        source_revision_id=superseded_src_rev,
        knowledge_revision=4,
    )
    qdrant.seed_indexed_point(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        item_id=superseded_item_id,
        item_version_id=superseded_ver_id,
        build_id=superseded_build_id,
        source_revision_id=superseded_src_rev,
        status="INDEXED",
    )

    orphan_build = await repo.create_index_build(
        item_id=h["item_id"],
        item_version_id=uuid.uuid4(),
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        manifest_fingerprint="e" * 64,
        expected_chunk_count=1,
    )
    await repo.transition_build_state(
        build_id=orphan_build["id"],
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        to_state="BUILDING",
    )
    qdrant.seed_indexed_point(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        item_id=h["item_id"],
        item_version_id=orphan_build["item_version_id"],
        build_id=orphan_build["id"],
        source_revision_id=uuid.uuid4(),
        status="BUILDING",
    )

    req_with_sup = req.model_copy(update={"superseded_item_ids": [superseded_item_id]})
    qdrant.fail_on_delete_build_vectors = RuntimeError("Qdrant delete_build_vectors failed")
    qdrant.fail_on_delete_item_vectors = RuntimeError("Qdrant delete_item_vectors failed")

    result = await coordinator.publish(req_with_sup)

    assert result.status == "INDEXED"
    assert result.build_id is not None
    assert result.cleanup_job_id is not None
    assert len(job_repo.jobs) == 1
    cleanup_job = job_repo.jobs[0]
    assert cleanup_job["job_type"] == "REBUILD_VECTORS"
    assert cleanup_job["max_attempts"] == 3
    assert str(h["item_id"]) in cleanup_job["payload"]["item_ids"]
    assert str(superseded_item_id) in cleanup_job["payload"]["item_ids"]

    # Active new build points are INDEXED and isolated by build_id
    new_build_hits = await qdrant.search(
        query_vector=[1.0] * TEST_DIM,
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        status="INDEXED",
        build_id=result.build_id,
    )
    assert len(new_build_hits) == 3

    # Inject a partial Qdrant error on one orphan build while reconciling the rest
    failing_orphan = await repo.create_index_build(
        item_id=h["item_id"],
        item_version_id=uuid.uuid4(),
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        manifest_fingerprint="f" * 64,
        expected_chunk_count=1,
    )
    qdrant.fail_on_delete_build_ids[failing_orphan["id"]] = RuntimeError("Partial Qdrant delete error")

    partial_report = await coordinator.reconcile_orphaned_and_superseded(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
    )
    assert orphan_build["id"] in partial_report.failed_orphan_build_ids
    assert failing_orphan["id"] in partial_report.failed_orphan_build_ids
    assert repo.builds[orphan_build["id"]]["state"] == "FAILED"
    assert repo.builds[failing_orphan["id"]]["state"] == "FAILED"
    assert orphan_build["id"] in partial_report.deleted_build_vector_ids
    assert h["prior_build_id"] in partial_report.deleted_build_vector_ids
    assert result.build_id in partial_report.promoted_build_ids
    assert superseded_item_id in partial_report.deleted_item_vector_ids
    assert len(partial_report.errors) == 1
    assert str(failing_orphan["id"]) in partial_report.errors[0]

    # Subsequent reconciliation run clears remaining vectors with zero errors
    final_report = await coordinator.reconcile_orphaned_and_superseded(
        workspace_id=h["ws_id"],
        user_id=h["uid"],
    )
    assert final_report.errors == []
    assert failing_orphan["id"] in final_report.deleted_build_vector_ids

    remaining_indexed = await qdrant.search(
        query_vector=[1.0] * TEST_DIM,
        workspace_id=h["ws_id"],
        user_id=h["uid"],
        status="INDEXED",
    )
    assert len(remaining_indexed) == 3
    assert {hit.payload["build_id"] for hit in remaining_indexed} == {str(result.build_id)}
