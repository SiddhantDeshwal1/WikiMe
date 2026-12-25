"""Staged Qdrant + PostgreSQL index publisher with fail-loud parity gates.

Stages points with ``status="BUILDING"``, verifies strict PG parity, Qdrant
parity, and optional sample-search sanity before promoting Qdrant points to
``status="INDEXED"`` and atomically activating the PostgreSQL build. Any
mismatch marks the build ``FAILED``, raises :class:`ParityCheckError`, and
never activates partial or drifted state.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal


class ParityCheckError(RuntimeError):
    """Raised when staged index publication fails any PG, Qdrant, or search parity gate."""

    def __init__(
        self,
        code: str = "PARITY_CHECK_FAILED",
        message: str = "Staged index parity check failed.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class IndexBuildSpec:
    """Expected counts and identifiers for one staged knowledge index build."""

    build_id: str
    workspace_id: str
    item_id: str
    item_version_id: str
    source_revision_id: str
    expected_section_count: int
    expected_chunk_count: int
    expected_unit_count: int = 0
    expected_identifier_count: int = 0
    expected_point_ids: tuple[str, ...] = ()
    expected_embedding_fingerprint: str | None = None
    require_sample_search: bool = True
    sample_query: str | None = None
    collection_name: str | None = None


@dataclass(frozen=True, slots=True)
class ParityReport:
    """Structured outcome across PG parity, Qdrant parity, and sample-search checks."""

    passed: bool
    mismatches: tuple[str, ...]
    pg_counts: dict[str, int]
    qdrant_counts: dict[str, int]
    sample_search_ok: bool
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PublishResult:
    """Result returned strictly after all parity gates pass and activation completes."""

    build_id: str
    status: Literal["INDEXED"]
    parity: ParityReport
    promoted_point_count: int
    activated: bool


async def _invoke(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _prepare_building_points(points: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    staged: list[dict[str, Any]] = []
    for raw in points:
        point = dict(raw)
        payload = dict(point.get("payload") or {})
        payload["status"] = "BUILDING"
        point["payload"] = payload
        staged.append(point)
    return staged


def _evaluate_pg_parity(
    spec: IndexBuildSpec,
    pg_result: Mapping[str, Any],
) -> tuple[dict[str, int], list[str]]:
    mismatches: list[str] = []
    counts: dict[str, int] = {}

    checks = (
        ("section_count", spec.expected_section_count),
        ("chunk_count", spec.expected_chunk_count),
        ("unit_count", spec.expected_unit_count),
        ("identifier_count", spec.expected_identifier_count),
    )
    for key, expected in checks:
        if key not in pg_result:
            mismatches.append(f"pg.missing_metric:{key}")
            continue
        actual = int(pg_result[key])
        counts[key] = actual
        if actual != expected:
            mismatches.append(f"pg.{key}:expected={expected},actual={actual}")

    for list_key in ("missing_sections", "missing_chunks", "missing_units", "missing_identifiers", "mismatches"):
        extras = pg_result.get(list_key)
        if extras:
            mismatches.append(f"pg.{list_key}:{len(extras)}")

    if spec.expected_embedding_fingerprint:
        if "embedding_fingerprint" not in pg_result or pg_result["embedding_fingerprint"] is None:
            mismatches.append("pg.missing_metric:embedding_fingerprint")
        else:
            actual_fp = str(pg_result["embedding_fingerprint"]).strip()
            if actual_fp != spec.expected_embedding_fingerprint:
                mismatches.append(
                    f"pg.embedding_fingerprint:expected={spec.expected_embedding_fingerprint},actual={actual_fp}"
                )

    return counts, mismatches


def _evaluate_qdrant_parity(
    spec: IndexBuildSpec,
    qdrant_result: Mapping[str, Any],
) -> tuple[dict[str, int], list[str]]:
    mismatches: list[str] = []
    counts: dict[str, int] = {}

    expected_point_ids = set(spec.expected_point_ids)
    expected_point_count = (
        len(expected_point_ids) if expected_point_ids else spec.expected_chunk_count
    )

    if "point_count" not in qdrant_result:
        mismatches.append("qdrant.missing_metric:point_count")
    else:
        actual_count = int(qdrant_result["point_count"])
        counts["point_count"] = actual_count
        if actual_count != expected_point_count:
            mismatches.append(
                f"qdrant.point_count:expected={expected_point_count},actual={actual_count}"
            )

    if "point_ids" in qdrant_result and expected_point_ids:
        actual_ids = {str(pid) for pid in qdrant_result["point_ids"]}
        missing = sorted(expected_point_ids - actual_ids)
        extra = sorted(actual_ids - expected_point_ids)
        if missing:
            mismatches.append(f"qdrant.missing_point_ids:{len(missing)}")
        if extra:
            mismatches.append(f"qdrant.extra_point_ids:{len(extra)}")

    explicit_missing = qdrant_result.get("missing_point_ids")
    if explicit_missing:
        mismatches.append(f"qdrant.missing_point_ids:{len(explicit_missing)}")

    status_value = qdrant_result.get("status")
    if status_value is not None and str(status_value).upper() != "BUILDING":
        mismatches.append(f"qdrant.unexpected_status:{status_value}")

    if qdrant_result.get("mismatches"):
        mismatches.append(f"qdrant.mismatches:{len(qdrant_result['mismatches'])}")

    if spec.expected_embedding_fingerprint and expected_point_count > 0:
        fp_mismatches = qdrant_result.get("embedding_fingerprint_mismatches")
        if fp_mismatches:
            mismatches.append(f"qdrant.embedding_fingerprint_mismatches:{len(fp_mismatches)}")
        elif "embedding_fingerprint" not in qdrant_result or qdrant_result["embedding_fingerprint"] is None:
            mismatches.append("qdrant.missing_metric:embedding_fingerprint")
        else:
            actual_fp = str(qdrant_result["embedding_fingerprint"]).strip()
            if actual_fp != spec.expected_embedding_fingerprint:
                mismatches.append(
                    f"qdrant.embedding_fingerprint:expected={spec.expected_embedding_fingerprint},actual={actual_fp}"
                )

    return counts, mismatches


class StagedIndexPublisher:
    """Two-phase staged publisher guaranteeing parity before activation."""

    def __init__(
        self,
        *,
        stage_points: Callable[[IndexBuildSpec, list[dict[str, Any]]], Any],
        check_pg_parity: Callable[[IndexBuildSpec], Any],
        check_qdrant_parity: Callable[[IndexBuildSpec], Any],
        promote_points: Callable[[IndexBuildSpec], Any],
        activate_build: Callable[[IndexBuildSpec], Any],
        mark_build_failed: Callable[[IndexBuildSpec, str, dict[str, Any]], Any],
        sample_search: Callable[[IndexBuildSpec], Any] | None = None,
    ) -> None:
        self._stage_points = stage_points
        self._check_pg_parity = check_pg_parity
        self._check_qdrant_parity = check_qdrant_parity
        self._promote_points = promote_points
        self._activate_build = activate_build
        self._mark_build_failed = mark_build_failed
        self._sample_search = sample_search

    async def _fail_build(
        self,
        spec: IndexBuildSpec,
        reason: str,
        details: dict[str, Any],
    ) -> None:
        try:
            await _invoke(self._mark_build_failed, spec, reason, details)
        except Exception as exc:  # noqa: BLE001 - secondary failure must not mask primary parity error
            details["mark_failed_error"] = f"{type(exc).__name__}: {exc}"

    async def publish(
        self,
        spec: IndexBuildSpec,
        points: Sequence[Mapping[str, Any]],
    ) -> PublishResult:
        """Stage, verify PG/Qdrant/search parity, and only then promote and activate."""
        if not spec.build_id or not spec.workspace_id or not spec.item_id:
            raise ValueError("IndexBuildSpec requires non-empty build_id, workspace_id, and item_id.")

        staged_points = _prepare_building_points(points)
        try:
            await _invoke(self._stage_points, spec, staged_points)
            pg_raw = await _invoke(self._check_pg_parity, spec)
            qdrant_raw = await _invoke(self._check_qdrant_parity, spec)
        except ParityCheckError:
            await self._fail_build(spec, "PARITY_CHECK_FAILED", {"build_id": spec.build_id})
            raise
        except Exception as exc:
            details = {
                "build_id": spec.build_id,
                "stage_or_check_error": f"{type(exc).__name__}: {exc}",
            }
            await self._fail_build(spec, "PARITY_CHECK_FAILED", details)
            raise ParityCheckError(
                "PARITY_CHECK_FAILED",
                f"Staged index build {spec.build_id} failed during staging or parity check: {exc}",
                details=details,
            ) from exc

        pg_counts, pg_mismatches = _evaluate_pg_parity(spec, pg_raw or {})
        qdrant_counts, qdrant_mismatches = _evaluate_qdrant_parity(spec, qdrant_raw or {})
        mismatches = pg_mismatches + qdrant_mismatches

        sample_search_ok = True
        sample_details: dict[str, Any] = {}
        sample_mismatches: list[str] = []
        if self._sample_search is None:
            if spec.require_sample_search and spec.expected_chunk_count > 0:
                sample_search_ok = False
                sample_details = {"error": "sample_search callback required"}
                sample_mismatches.append("sample_search.missing")
        else:
            try:
                sample_raw = await _invoke(self._sample_search, spec)
                if isinstance(sample_raw, bool):
                    sample_search_ok = sample_raw
                elif isinstance(sample_raw, Mapping):
                    sample_details = dict(sample_raw)
                    if "ok" in sample_raw:
                        sample_search_ok = bool(sample_raw["ok"])
                    elif "hit_count" in sample_raw and spec.expected_chunk_count > 0:
                        sample_search_ok = int(sample_raw["hit_count"]) > 0
                    if (
                        "matched_build_id" in sample_raw
                        and sample_raw["matched_build_id"] is not None
                        and str(sample_raw["matched_build_id"]) != spec.build_id
                    ):
                        sample_search_ok = False
                        sample_mismatches.append("sample_search.build_id_mismatch")
                    if (
                        "matched_item_id" in sample_raw
                        and sample_raw["matched_item_id"] is not None
                        and str(sample_raw["matched_item_id"]) != spec.item_id
                    ):
                        sample_search_ok = False
                        sample_mismatches.append("sample_search.item_id_mismatch")
                    if (
                        "matched_item_version_id" in sample_raw
                        and sample_raw["matched_item_version_id"] is not None
                        and str(sample_raw["matched_item_version_id"]) != spec.item_version_id
                    ):
                        sample_search_ok = False
                        sample_mismatches.append("sample_search.item_version_id_mismatch")
                    if (
                        "matched_source_revision_id" in sample_raw
                        and sample_raw["matched_source_revision_id"] is not None
                        and str(sample_raw["matched_source_revision_id"]) != spec.source_revision_id
                    ):
                        sample_search_ok = False
                        sample_mismatches.append("sample_search.source_revision_id_mismatch")
                    if (
                        "matched_point_id" in sample_raw
                        and sample_raw["matched_point_id"] is not None
                        and spec.expected_point_ids
                        and str(sample_raw["matched_point_id"]) not in set(spec.expected_point_ids)
                    ):
                        sample_search_ok = False
                        sample_mismatches.append("sample_search.point_id_mismatch")
                    if sample_raw.get("fingerprint_matched") is False:
                        sample_search_ok = False
                        sample_mismatches.append("sample_search.fingerprint_mismatch")
                else:
                    sample_search_ok = bool(sample_raw)
            except Exception as exc:  # noqa: BLE001 - sample search failure fails the parity gate loudly
                sample_search_ok = False
                sample_details = {"error": f"{type(exc).__name__}: {exc}"}
        if not sample_search_ok:
            mismatches.append("sample_search.failed")
            mismatches.extend(sample_mismatches)

        report = ParityReport(
            passed=(len(mismatches) == 0),
            mismatches=tuple(mismatches),
            pg_counts=pg_counts,
            qdrant_counts=qdrant_counts,
            sample_search_ok=sample_search_ok,
            details={"sample_search": sample_details} if sample_details else {},
        )

        if not report.passed:
            details = {
                "build_id": spec.build_id,
                "mismatches": list(report.mismatches),
                "pg_counts": report.pg_counts,
                "qdrant_counts": report.qdrant_counts,
                "sample_search_ok": report.sample_search_ok,
            }
            await self._fail_build(spec, "PARITY_CHECK_FAILED", details)
            raise ParityCheckError(
                "PARITY_CHECK_FAILED",
                f"Build {spec.build_id} failed parity verification: {', '.join(report.mismatches)}",
                details=details,
            )

        # Promote Qdrant BUILDING -> INDEXED and atomically activate PG only after ALL gates pass.
        try:
            await _invoke(self._promote_points, spec)
            await _invoke(self._activate_build, spec)
        except Exception as exc:
            details = {
                "build_id": spec.build_id,
                "activation_error": f"{type(exc).__name__}: {exc}",
            }
            await self._fail_build(spec, "ACTIVATION_FAILED", details)
            raise

        return PublishResult(
            build_id=spec.build_id,
            status="INDEXED",
            parity=report,
            promoted_point_count=len(staged_points),
            activated=True,
        )


__all__ = [
    "IndexBuildSpec",
    "ParityCheckError",
    "ParityReport",
    "PublishResult",
    "StagedIndexPublisher",
]
