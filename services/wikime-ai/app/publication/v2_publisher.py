"""Phase 6 Stage 6.2 lock-free publication coordinator and reconciliation.

Implements P06.S2.T1-T4:
- P06.S2.T1: Read workspace knowledge_revision and run expensive pre-lock
  conflict rechecks + V2BuildArtifactBuilder (embeddings, PG chunk staging,
  Qdrant BUILDING upserts & validation) strictly outside any advisory lock or
  long transaction.
- P06.S2.T2: Inside a short advisory-locked activation transaction, verify
  review revision, source revision, expected prior pointers, and workspace
  knowledge_revision via ``atomic_activate_version_and_build``. On any drift,
  roll back cleanly, mark the staged build FAILED outside the lock, and queue a
  bounded 3-attempt recheck job.
- P06.S2.T3: Atomically swap active item version, assertion decisions, and
  active build pointer, bumping tenant knowledge_revision so readers observe
  either the complete prior state or the complete new state.
- P06.S2.T4: Promote newly active Qdrant build points to ``INDEXED`` and clean
  up superseded item/build vectors post-commit, queuing a bounded 3-attempt
  ``REBUILD_VECTORS`` reconciliation job on any partial Qdrant failure, plus
  ``reconcile_orphaned_and_superseded`` recovery.
"""

from __future__ import annotations

import inspect
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field
from wikime_db.contracts import ProcessingManifest, StrictContractModel
from wikime_db.repositories._base import as_uuid, utc_now
from wikime_db.repositories.evidence import InvalidBuildTransitionError

from app.chunking.contextualizer import ManifestChunkArtifact
from app.publication.v2_builder import (
    BuildValidationError,
    V2BuildArtifactBuilder,
)

logger = logging.getLogger(__name__)


class V2PublicationRequest(StrictContractModel):
    """Immutable input contract for Stage 6.2 lock-free v2 memory publication."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ingest_id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    item_id: uuid.UUID
    item_version_id: uuid.UUID
    source_revision_id: uuid.UUID
    expected_review_revision: int
    expected_prior_version_id: uuid.UUID | None = None
    expected_prior_build_id: uuid.UUID | None = None
    manifest: ProcessingManifest
    chunks: list[ManifestChunkArtifact]
    summary_text: str | None = None
    title: str | None = None
    normalized_content_hash: str | None = None
    assertion_decisions: list[dict[str, Any]] = Field(default_factory=list)
    superseded_item_ids: list[uuid.UUID] = Field(default_factory=list)


class V2PublicationResult(StrictContractModel):
    """Structured outcome returned by V2PublicationCoordinator.publish."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["INDEXED", "RECHECK_QUEUED", "FAILED"]
    build_id: uuid.UUID | None = None
    item_id: uuid.UUID
    item_version_id: uuid.UUID
    knowledge_revision: int | None = None
    previous_version_id: uuid.UUID | None = None
    previous_build_id: uuid.UUID | None = None
    cleanup_job_id: uuid.UUID | None = None
    recheck_job_id: uuid.UUID | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    model_calls_inside_lock: Literal[0] = 0


class V2ReconciliationReport(StrictContractModel):
    """Summary of orphaned/superseded build reconciliation and Qdrant promotion."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    promoted_build_ids: list[uuid.UUID] = Field(default_factory=list)
    deleted_build_vector_ids: list[uuid.UUID] = Field(default_factory=list)
    deleted_item_vector_ids: list[uuid.UUID] = Field(default_factory=list)
    failed_orphan_build_ids: list[uuid.UUID] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _extract_revision_conflict(exc: BaseException) -> tuple[str, Any, Any] | None:
    """Return (field_name, expected, actual) for KnowledgeRevisionConflictError or duck-typed drift errors."""
    try:
        import wikime_db.repositories.evidence as evidence_repo_mod

        conflict_cls = getattr(evidence_repo_mod, "KnowledgeRevisionConflictError", None)
    except Exception:  # noqa: BLE001
        conflict_cls = None

    if conflict_cls is not None and isinstance(exc, conflict_cls):
        return (
            str(getattr(exc, "field_name", "knowledge_revision")),
            getattr(exc, "expected", None),
            getattr(exc, "actual", None),
        )

    if (
        hasattr(exc, "field_name")
        and hasattr(exc, "expected")
        and hasattr(exc, "actual")
    ):
        return (
            str(exc.field_name),
            exc.expected,
            exc.actual,
        )
    return None


def _json_safe(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return value


def _read_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _optional_uuid(value: Any) -> uuid.UUID | None:
    if value is None:
        return None
    return as_uuid(value)


def _filter_supported_kwargs(fn: Any, candidate_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Keep all kwargs when fn accepts **kwargs, otherwise filter to declared parameters."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return candidate_kwargs

    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return candidate_kwargs
    return {k: v for k, v in candidate_kwargs.items() if k in params}


class V2PublicationCoordinator:
    """Lock-free Stage 6.2 publication coordinator and vector reconciliation service."""

    def __init__(
        self,
        builder: V2BuildArtifactBuilder,
        evidence_repo: Any,
        vector_store: Any,
        job_repo: Any,
        lock_tx_factory: Callable[[], AbstractAsyncContextManager[Any]]
        | AbstractAsyncContextManager[Any],
        default_max_attempts: int = 3,
        recheck_job_type: str = "PROCESS_UPLOAD",
    ) -> None:
        if builder is None:
            raise ValueError("builder must not be None.")
        if evidence_repo is None:
            raise ValueError("evidence_repo must not be None.")
        if vector_store is None:
            raise ValueError("vector_store must not be None.")
        if job_repo is None:
            raise ValueError("job_repo must not be None.")
        if lock_tx_factory is None:
            raise ValueError("lock_tx_factory must not be None.")
        if isinstance(default_max_attempts, bool) or int(default_max_attempts) < 1:
            raise ValueError("default_max_attempts must be a positive integer.")
        if not recheck_job_type or not recheck_job_type.strip():
            raise ValueError("recheck_job_type must be non-empty.")

        self._builder = builder
        self._evidence_repo = evidence_repo
        self._vector_store = vector_store
        self._job_repo = job_repo
        self._lock_tx_factory = lock_tx_factory
        self._default_max_attempts = int(default_max_attempts)
        self._recheck_job_type = recheck_job_type.strip()

    @asynccontextmanager
    async def _open_lock_tx(self) -> AsyncIterator[Any]:
        ctx_or_awaitable = (
            self._lock_tx_factory()
            if callable(self._lock_tx_factory)
            else self._lock_tx_factory
        )
        ctx = await _maybe_await(ctx_or_awaitable)
        async with ctx as tx_conn:
            yield tx_conn

    async def _get_workspace_knowledge_revision(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> int:
        fn = self._evidence_repo.get_workspace_knowledge_revision
        kwargs = _filter_supported_kwargs(
            fn,
            {
                "workspace_id": workspace_id,
                "user_id": user_id,
            },
        )
        rev = await _maybe_await(fn(**kwargs))
        return int(rev)

    async def _mark_build_failed(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        failure_code: str,
        failure_message: str,
        now: datetime | None = None,
    ) -> None:
        truncated_msg = failure_message[:2000]
        if hasattr(self._evidence_repo, "mark_build_failed"):
            fn = self._evidence_repo.mark_build_failed
            kwargs = _filter_supported_kwargs(
                fn,
                {
                    "build_id": build_id,
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "failure_code": failure_code,
                    "failure_message": truncated_msg,
                    "now": utc_now(now),
                },
            )
            await _maybe_await(fn(**kwargs))
            return

        fn = self._evidence_repo.transition_build_state
        kwargs = _filter_supported_kwargs(
            fn,
            {
                "build_id": build_id,
                "workspace_id": workspace_id,
                "user_id": user_id,
                "to_state": "FAILED",
                "failure_code": failure_code,
                "failure_message": truncated_msg,
                "now": utc_now(now),
            },
        )
        await _maybe_await(fn(**kwargs))

    async def _mark_manifest_build_failed_safe(
        self,
        *,
        request: V2PublicationRequest,
        failure_code: str,
        failure_message: str,
        now: datetime | None = None,
    ) -> uuid.UUID | None:
        if not hasattr(self._evidence_repo, "find_index_build_by_manifest"):
            return None
        try:
            existing = await _maybe_await(
                self._evidence_repo.find_index_build_by_manifest(
                    item_id=request.item_id,
                    item_version_id=request.item_version_id,
                    workspace_id=request.workspace_id,
                    user_id=request.user_id,
                    manifest_fingerprint=request.manifest.manifest_fingerprint,
                    states=("PENDING", "BUILDING", "VALIDATED", "FAILED"),
                )
            )
        except Exception:  # noqa: BLE001
            return None

        if existing is None:
            return None

        bid = as_uuid(existing["id"])
        if str(existing.get("state")) in {"PENDING", "BUILDING", "VALIDATED"}:
            try:
                await self._mark_build_failed(
                    build_id=bid,
                    workspace_id=request.workspace_id,
                    user_id=request.user_id,
                    failure_code=failure_code,
                    failure_message=failure_message,
                    now=now,
                )
            except (InvalidBuildTransitionError, LookupError):
                pass
        return bid

    async def _enqueue_recheck_job(
        self,
        *,
        request: V2PublicationRequest,
        staged_build_id: uuid.UUID,
        expected_knowledge_revision: int,
        actual_knowledge_revision: int | None,
        conflict_field: str,
        conflict_expected: Any,
        conflict_actual: Any,
        now: datetime | None = None,
    ) -> uuid.UUID:
        job = await self._job_repo.enqueue_job(
            workspace_id=request.workspace_id,
            user_id=request.user_id,
            job_type=self._recheck_job_type,
            ingest_id=request.ingest_id,
            target_revision=request.expected_review_revision,
            max_attempts=self._default_max_attempts,
            payload={
                "reason": "KNOWLEDGE_REVISION_DRIFT",
                "conflict_field": conflict_field,
                "expected_value": _json_safe(conflict_expected),
                "actual_value": _json_safe(conflict_actual),
                "expected_knowledge_revision": expected_knowledge_revision,
                "actual_knowledge_revision": actual_knowledge_revision,
                "staged_build_id": str(staged_build_id),
                "item_id": str(request.item_id),
                "item_version_id": str(request.item_version_id),
            },
            now=now,
        )
        return as_uuid(job["id"])

    async def _promote_and_cleanup_qdrant(
        self,
        *,
        request: V2PublicationRequest,
        build_id: uuid.UUID,
        now: datetime | None = None,
    ) -> uuid.UUID | None:
        failed_steps: list[str] = []
        affected_item_ids: list[str] = [str(request.item_id)]

        try:
            await self._vector_store.set_build_points_status(
                workspace_id=request.workspace_id,
                user_id=request.user_id,
                build_id=build_id,
                status="INDEXED",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Post-activation Qdrant promotion failed for build %s (%s)",
                build_id,
                exc.__class__.__name__,
            )
            failed_steps.append("promote_build_points")

        try:
            await self._vector_store.delete_build_vectors(
                workspace_id=request.workspace_id,
                user_id=request.user_id,
                item_id=request.item_id,
                exclude_build_id=build_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Post-activation superseded build vector cleanup failed for item %s (%s)",
                request.item_id,
                exc.__class__.__name__,
            )
            failed_steps.append("cleanup_superseded_builds")

        seen_superseded: set[uuid.UUID] = set()
        for sup_id in request.superseded_item_ids:
            if sup_id == request.item_id or sup_id in seen_superseded:
                continue
            seen_superseded.add(sup_id)
            try:
                await self._vector_store.delete_item_vectors(
                    workspace_id=request.workspace_id,
                    user_id=request.user_id,
                    item_id=sup_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Post-activation superseded item vector cleanup failed for item %s (%s)",
                    sup_id,
                    exc.__class__.__name__,
                )
                failed_steps.append(f"cleanup_superseded_item:{sup_id}")
                sup_str = str(sup_id)
                if sup_str not in affected_item_ids:
                    affected_item_ids.append(sup_str)

        if not failed_steps:
            return None

        cleanup_job = await self._job_repo.enqueue_job(
            workspace_id=request.workspace_id,
            user_id=request.user_id,
            job_type="REBUILD_VECTORS",
            ingest_id=request.ingest_id,
            target_revision=request.expected_review_revision,
            max_attempts=self._default_max_attempts,
            payload={
                "item_ids": affected_item_ids,
                "promote_build_id": str(build_id),
                "cleanup_exclude_build_id": str(build_id),
                "superseded_item_ids": [str(sid) for sid in request.superseded_item_ids],
                "failed_steps": failed_steps,
            },
            now=now,
        )
        return as_uuid(cleanup_job["id"])

    async def publish(
        self,
        request: V2PublicationRequest,
        *,
        pre_lock_recheck: Callable[[int], Awaitable[Sequence[dict[str, Any]]]]
        | None = None,
        on_conflict_revert_draft: Callable[
            [Sequence[dict[str, Any]], int], Awaitable[None]
        ]
        | None = None,
        now: datetime | None = None,
    ) -> V2PublicationResult:
        """Execute Stage 6.2 lock-free build, short locked activation, and post-commit promotion."""
        # Step 1 (P06.S2.T1): Strictly outside any lock or long-lived transaction.
        examined_knowledge_revision = await self._get_workspace_knowledge_revision(
            workspace_id=request.workspace_id,
            user_id=request.user_id,
        )

        if pre_lock_recheck is not None:
            fresh_conflicts = list(
                await _maybe_await(pre_lock_recheck(examined_knowledge_revision))
            )
            if fresh_conflicts:
                if on_conflict_revert_draft is not None:
                    await _maybe_await(
                        on_conflict_revert_draft(
                            fresh_conflicts, examined_knowledge_revision
                        )
                    )
                return V2PublicationResult(
                    status="RECHECK_QUEUED",
                    build_id=None,
                    item_id=request.item_id,
                    item_version_id=request.item_version_id,
                    knowledge_revision=examined_knowledge_revision,
                    failure_code="FRESH_CONFLICTS_DETECTED",
                    failure_message=(
                        f"Pre-lock conflict recheck detected {len(fresh_conflicts)} "
                        "mandatory conflict(s)."
                    ),
                    model_calls_inside_lock=0,
                )

        try:
            build_stage = await self._builder.run_build(
                conn=None,
                item_id=request.item_id,
                item_version_id=request.item_version_id,
                workspace_id=request.workspace_id,
                user_id=request.user_id,
                manifest=request.manifest,
                chunks=request.chunks,
                summary_text=request.summary_text,
                source_revision_id=request.source_revision_id,
            )
        except BuildValidationError as exc:
            failed_bid = await self._mark_manifest_build_failed_safe(
                request=request,
                failure_code=exc.code,
                failure_message=str(exc),
                now=now,
            )
            return V2PublicationResult(
                status="FAILED",
                build_id=failed_bid,
                item_id=request.item_id,
                item_version_id=request.item_version_id,
                knowledge_revision=examined_knowledge_revision,
                failure_code=exc.code,
                failure_message=str(exc)[:2000],
                model_calls_inside_lock=0,
            )

        if build_stage.state not in {"VALIDATED", "ACTIVE"}:
            failure_msg = (
                "; ".join(build_stage.validation_errors)[:2000]
                or f"Build {build_stage.build_id} entered non-activatable state {build_stage.state}."
            )
            return V2PublicationResult(
                status="FAILED",
                build_id=build_stage.build_id,
                item_id=request.item_id,
                item_version_id=request.item_version_id,
                knowledge_revision=examined_knowledge_revision,
                failure_code="BUILD_VALIDATION_FAILED",
                failure_message=failure_msg,
                model_calls_inside_lock=0,
            )

        # Step 2 (P06.S2.T2 & T3): Short advisory-locked atomic activation only.
        activation_result: Any = None
        conflict_info: tuple[str, Any, Any] | None = None
        conflict_message = ""
        try:
            async with self._open_lock_tx() as tx_conn:
                activate_fn = self._evidence_repo.atomic_activate_version_and_build
                activate_kwargs = _filter_supported_kwargs(
                    activate_fn,
                    {
                        "workspace_id": request.workspace_id,
                        "user_id": request.user_id,
                        "ingest_id": request.ingest_id,
                        "item_id": request.item_id,
                        "item_version_id": request.item_version_id,
                        "build_id": build_stage.build_id,
                        "expected_knowledge_revision": examined_knowledge_revision,
                        "expected_review_revision": request.expected_review_revision,
                        "source_revision_id": request.source_revision_id,
                        "expected_prior_version_id": request.expected_prior_version_id,
                        "expected_prior_build_id": request.expected_prior_build_id,
                        "assertion_decisions": list(request.assertion_decisions),
                        "superseded_item_ids": list(request.superseded_item_ids),
                        "title": request.title,
                        "summary": request.summary_text,
                        "normalized_content_hash": request.normalized_content_hash,
                        "now": utc_now(now),
                        "conn": tx_conn,
                    },
                )
                activation_result = await _maybe_await(activate_fn(**activate_kwargs))
        except Exception as exc:
            conflict_info = _extract_revision_conflict(exc)
            if conflict_info is None:
                raise
            conflict_message = str(exc)

        if conflict_info is not None:
            conflict_field, conflict_expected, conflict_actual = conflict_info
            # Outside lock: mark staged build FAILED and enqueue bounded 3-attempt recheck.
            try:
                await self._mark_build_failed(
                    build_id=build_stage.build_id,
                    workspace_id=request.workspace_id,
                    user_id=request.user_id,
                    failure_code="KNOWLEDGE_REVISION_DRIFT",
                    failure_message=conflict_message or f"Drift on {conflict_field}",
                    now=now,
                )
            except (InvalidBuildTransitionError, LookupError):
                pass

            if conflict_field == "knowledge_revision" and isinstance(
                conflict_actual, int
            ):
                actual_kr: int | None = conflict_actual
            else:
                try:
                    actual_kr = await self._get_workspace_knowledge_revision(
                        workspace_id=request.workspace_id,
                        user_id=request.user_id,
                    )
                except Exception:  # noqa: BLE001
                    actual_kr = None

            recheck_job_id = await self._enqueue_recheck_job(
                request=request,
                staged_build_id=build_stage.build_id,
                expected_knowledge_revision=examined_knowledge_revision,
                actual_knowledge_revision=actual_kr,
                conflict_field=conflict_field,
                conflict_expected=conflict_expected,
                conflict_actual=conflict_actual,
                now=now,
            )
            return V2PublicationResult(
                status="RECHECK_QUEUED",
                build_id=build_stage.build_id,
                item_id=request.item_id,
                item_version_id=request.item_version_id,
                knowledge_revision=(
                    actual_kr if actual_kr is not None else examined_knowledge_revision
                ),
                recheck_job_id=recheck_job_id,
                failure_code="KNOWLEDGE_REVISION_DRIFT",
                failure_message=conflict_message[:2000] if conflict_message else None,
                model_calls_inside_lock=0,
            )

        # Step 3 (P06.S2.T4): Post-commit Qdrant promotion and superseded vector cleanup.
        raw_kr = _read_field(activation_result, "knowledge_revision")
        new_knowledge_revision = (
            int(raw_kr) if raw_kr is not None else examined_knowledge_revision + 1
        )
        previous_version_id = _optional_uuid(
            _read_field(
                activation_result,
                "previous_version_id",
                request.expected_prior_version_id,
            )
        )
        previous_build_id = _optional_uuid(
            _read_field(
                activation_result,
                "previous_build_id",
                request.expected_prior_build_id,
            )
        )

        cleanup_job_id = await self._promote_and_cleanup_qdrant(
            request=request,
            build_id=build_stage.build_id,
            now=now,
        )

        return V2PublicationResult(
            status="INDEXED",
            build_id=build_stage.build_id,
            item_id=request.item_id,
            item_version_id=request.item_version_id,
            knowledge_revision=new_knowledge_revision,
            previous_version_id=previous_version_id,
            previous_build_id=previous_build_id,
            cleanup_job_id=cleanup_job_id,
            recheck_job_id=None,
            failure_code=None,
            failure_message=None,
            model_calls_inside_lock=0,
        )

    async def reconcile_orphaned_and_superseded(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        stale_before: datetime | None = None,
        now: datetime | None = None,
    ) -> V2ReconciliationReport:
        """Reconcile orphaned/superseded builds and promote active builds in Qdrant."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        list_fn = self._evidence_repo.list_orphaned_or_superseded_builds
        list_kwargs = _filter_supported_kwargs(
            list_fn,
            {
                "workspace_id": ws_id,
                "user_id": uid,
                "stale_before": stale_before,
                "now": utc_now(now),
            },
        )
        inventory = await _maybe_await(list_fn(**list_kwargs))

        orphaned_inactive = list(_read_field(inventory, "orphaned_inactive", []) or [])
        superseded_builds = list(_read_field(inventory, "superseded_builds", []) or [])
        active_items = list(_read_field(inventory, "active_items", []) or [])
        superseded_items = list(_read_field(inventory, "superseded_items", []) or [])

        promoted_build_ids: list[uuid.UUID] = []
        deleted_build_vector_ids: list[uuid.UUID] = []
        deleted_item_vector_ids: list[uuid.UUID] = []
        failed_orphan_build_ids: list[uuid.UUID] = []
        errors: list[str] = []

        for entry in orphaned_inactive:
            raw_bid = _read_field(entry, "id") or _read_field(entry, "build_id")
            if raw_bid is None:
                continue
            bid = as_uuid(raw_bid)
            state = str(_read_field(entry, "state", ""))
            if state in {"PENDING", "BUILDING"}:
                try:
                    await self._mark_build_failed(
                        build_id=bid,
                        workspace_id=ws_id,
                        user_id=uid,
                        failure_code="ORPHANED_BUILD_RECONCILED",
                        failure_message=(
                            f"Orphaned {state} build reconciled to FAILED."
                        ),
                        now=now,
                    )
                    if bid not in failed_orphan_build_ids:
                        failed_orphan_build_ids.append(bid)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"mark_build_failed({bid}): {exc}")

            try:
                await self._vector_store.delete_build_vectors(
                    workspace_id=ws_id,
                    user_id=uid,
                    build_id=bid,
                )
                if bid not in deleted_build_vector_ids:
                    deleted_build_vector_ids.append(bid)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"delete_build_vectors(orphan={bid}): {exc}")

        for entry in superseded_builds:
            raw_bid = _read_field(entry, "id") or _read_field(entry, "build_id")
            if raw_bid is None:
                continue
            bid = as_uuid(raw_bid)
            try:
                await self._vector_store.delete_build_vectors(
                    workspace_id=ws_id,
                    user_id=uid,
                    build_id=bid,
                )
                if bid not in deleted_build_vector_ids:
                    deleted_build_vector_ids.append(bid)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"delete_build_vectors(superseded={bid}): {exc}")

        for entry in active_items:
            raw_iid = _read_field(entry, "id") or _read_field(entry, "item_id")
            raw_active_bid = (
                _read_field(entry, "active_knowledge_build_id")
                or _read_field(entry, "active_build_id")
                or _read_field(entry, "build_id")
            )
            if raw_iid is None or raw_active_bid is None:
                continue
            iid = as_uuid(raw_iid)
            active_bid = as_uuid(raw_active_bid)

            try:
                await self._vector_store.set_build_points_status(
                    workspace_id=ws_id,
                    user_id=uid,
                    build_id=active_bid,
                    status="INDEXED",
                )
                if active_bid not in promoted_build_ids:
                    promoted_build_ids.append(active_bid)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"set_build_points_status({active_bid}): {exc}")

            try:
                await self._vector_store.delete_build_vectors(
                    workspace_id=ws_id,
                    user_id=uid,
                    item_id=iid,
                    exclude_build_id=active_bid,
                )
                if iid not in deleted_item_vector_ids:
                    deleted_item_vector_ids.append(iid)
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    f"delete_build_vectors(item={iid}, exclude={active_bid}): {exc}"
                )

        for entry in superseded_items:
            raw_iid = _read_field(entry, "id") or _read_field(entry, "item_id")
            if raw_iid is None:
                continue
            sup_iid = as_uuid(raw_iid)
            try:
                await self._vector_store.delete_item_vectors(
                    workspace_id=ws_id,
                    user_id=uid,
                    item_id=sup_iid,
                )
                if sup_iid not in deleted_item_vector_ids:
                    deleted_item_vector_ids.append(sup_iid)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"delete_item_vectors(item={sup_iid}): {exc}")

        return V2ReconciliationReport(
            promoted_build_ids=promoted_build_ids,
            deleted_build_vector_ids=deleted_build_vector_ids,
            deleted_item_vector_ids=deleted_item_vector_ids,
            failed_orphan_build_ids=failed_orphan_build_ids,
            errors=errors,
        )


__all__ = [
    "V2PublicationCoordinator",
    "V2PublicationRequest",
    "V2PublicationResult",
    "V2ReconciliationReport",
]
