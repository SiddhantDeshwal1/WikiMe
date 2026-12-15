"""Worker that converges Qdrant item payload tags toward canonical PostgreSQL revisions (V1_044 A1)."""

from __future__ import annotations

import inspect
import logging
import socket
import uuid
from typing import Any, Literal

from pydantic import ConfigDict, Field
from wikime_db import BuildAwareVectorIndex
from wikime_db.contracts import StrictContractModel
from wikime_db.repositories._base import as_uuid
from wikime_db.repositories.tag_sync import (
    DEFAULT_MAX_SYNC_ATTEMPTS,
    KnowledgeTagSyncRepository,
)

logger = logging.getLogger(__name__)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class TagSyncOutcome(StrictContractModel):
    """Result returned for each item processed by TagVectorSyncWorker."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    status: Literal["DONE", "REQUEUED", "RETRY", "FAILED", "LOST"]
    applied_revision: int | None = None
    active_build_id: uuid.UUID | None = None
    tags: list[str] = Field(default_factory=list)
    error: str | None = None


class TagVectorSyncWorker:
    """Claims durable tag sync jobs and patches Qdrant payloads from canonical PG state."""

    def __init__(
        self,
        *,
        repo: KnowledgeTagSyncRepository,
        vector_store: BuildAwareVectorIndex,
        worker_id: str | None = None,
        lease_seconds: float = 60.0,
        max_attempts: int = DEFAULT_MAX_SYNC_ATTEMPTS,
    ) -> None:
        self._repo = repo
        self._vector_store = vector_store
        self._worker_id = (
            worker_id.strip()
            if isinstance(worker_id, str) and worker_id.strip()
            else f"tag-sync-{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        )
        self._lease_seconds = max(1.0, float(lease_seconds))
        self._max_attempts = max(1, int(max_attempts))

    @property
    def worker_id(self) -> str:
        return self._worker_id

    async def sync_item(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        worker_id: str | None = None,
        target_revision: int | None = None,
        max_attempts: int | None = None,
    ) -> TagSyncOutcome:
        """Read current canonical tags from PG, patch Qdrant, and complete/fail the sync lease."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)
        wid = worker_id or self._worker_id
        bounded_attempts = (
            max(1, int(max_attempts)) if max_attempts is not None else self._max_attempts
        )

        try:
            state = await self._repo.get_item_sync_state(
                workspace_id=ws_id,
                user_id=uid,
                item_id=iid,
            )
            if state is None:
                # Item is missing or soft-deleted; nothing live to patch in Qdrant.
                applied_rev = max(0, int(target_revision or 0))
                outcome = await self._repo.complete_vector_sync_job(
                    item_id=iid,
                    worker_id=wid,
                    applied_revision=applied_rev,
                )
                return TagSyncOutcome(
                    item_id=iid,
                    workspace_id=ws_id,
                    user_id=uid,
                    status=outcome,  # type: ignore[arg-type]
                    applied_revision=applied_rev,
                )

            tags = list(state["tags"])
            tag_revision = int(state["tag_revision"])
            active_build_id = state.get("active_build_id")

            if active_build_id is not None:
                await _maybe_await(
                    self._vector_store.set_item_payload(
                        workspace_id=ws_id,
                        user_id=uid,
                        item_id=iid,
                        build_id=active_build_id,
                        payload={
                            "tags": tags,
                            "tag_revision": tag_revision,
                        },
                    )
                )

            outcome = await self._repo.complete_vector_sync_job(
                item_id=iid,
                worker_id=wid,
                applied_revision=tag_revision,
            )
            return TagSyncOutcome(
                item_id=iid,
                workspace_id=ws_id,
                user_id=uid,
                status=outcome,  # type: ignore[arg-type]
                applied_revision=tag_revision,
                active_build_id=as_uuid(active_build_id)
                if active_build_id is not None
                else None,
                tags=tags,
            )
        except Exception as exc:  # noqa: BLE001
            err_msg = str(exc) or type(exc).__name__
            logger.warning(
                "Tag vector sync failed for item %s (worker=%s): %s",
                iid,
                wid,
                err_msg,
            )
            fail_status = await self._repo.fail_vector_sync_job(
                item_id=iid,
                worker_id=wid,
                error=err_msg,
                max_attempts=bounded_attempts,
            )
            return TagSyncOutcome(
                item_id=iid,
                workspace_id=ws_id,
                user_id=uid,
                status=fail_status,  # type: ignore[arg-type]
                error=err_msg,
            )

    async def process_due_jobs(
        self,
        *,
        limit: int = 10,
        lease_seconds: float | None = None,
        max_attempts: int | None = None,
    ) -> list[TagSyncOutcome]:
        """Claim due vector tag sync jobs and converge each item toward canonical PG state."""
        effective_lease = (
            max(1.0, float(lease_seconds))
            if lease_seconds is not None
            else self._lease_seconds
        )
        effective_max_attempts = (
            max(1, int(max_attempts))
            if max_attempts is not None
            else self._max_attempts
        )
        jobs = await self._repo.claim_vector_sync_jobs(
            worker_id=self._worker_id,
            limit=limit,
            lease_seconds=effective_lease,
            max_attempts=effective_max_attempts,
        )
        outcomes: list[TagSyncOutcome] = []
        for job in jobs:
            outcome = await self.sync_item(
                workspace_id=job["workspace_id"],
                user_id=job["user_id"],
                item_id=job["item_id"],
                worker_id=self._worker_id,
                target_revision=int(job["target_revision"]),
                max_attempts=effective_max_attempts,
            )
            outcomes.append(outcome)
        return outcomes


__all__ = ["TagSyncOutcome", "TagVectorSyncWorker"]
